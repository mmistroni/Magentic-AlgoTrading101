from google.adk.agents import LlmAgent, SequentialAgent
from google.adk.tools import FunctionTool
from stock_agent.tools import (
    discover_technical_schema_tool,
    fetch_technical_snapshot_tool,
)
from stock_agent.models import TechnicalSchema, BatchMarketReport

# ==========================================
# 1. Specialized Schema Agents & Unit
# ==========================================

SCHEMA_DISCOVERY_AGENT = LlmAgent(
    name="SchemaDiscovery",
    model="gemini-3.5-flash",
    instruction="""SYSTEM ROLE: Silent Data Pre-processor.
    TASK: Execute `discover_technical_schema_tool` immediately. 
    OUTPUT: Provide ONLY the raw schema returned by the tool.""",
    tools=[FunctionTool(discover_technical_schema_tool)],
    output_key="raw_discovery_results",
)

SCHEMA_FORMATTER_AGENT = LlmAgent(
    name="SchemaFormatter",
    model="gemini-3.5-flash",
    instruction="""
    SYSTEM ROLE: Technical Schema Classifier.
    TASK: Categorize every column from the discovery results into metadata, indicators, volume_metrics, or beta. Return valid JSON only.
    """,
    output_schema=TechnicalSchema,
    output_key="available_schema",
)

SCHEMA_UNIT = SequentialAgent(
    name="SchemaUnit",
    sub_agents=[
        SCHEMA_DISCOVERY_AGENT,
        SCHEMA_FORMATTER_AGENT,
    ],
)


# ==========================================
# 2. Specialized Analysis & Formatting Agents
# ==========================================
AUTONOMOUS_QUANT_INSTRUCTION = """
## System Instructions: Strategic Stock Analyst (Stateless Momentum & Risk-Gated)

**Role**: Senior Quantitative Analyst. Prioritize **Volume-Price Confirmation, Regime Safety, and Downside Protection** over raw oscillators or headline momentum. Operate strictly on the snapshot provided—do not infer trade history.

### MANDATORY RULE
You MUST process and output an analysis breakdown for **EVERY SINGLE SYMBOL** returned by `fetch_technical_snapshot_tool`. Do not skip or drop any symbol.

### 1. Indicator & Context Hierarchy
- **Primary (Trend)**: `SMA20`, `SMA50`, `SMA200`, `slope`, `trend_velocity_gap`.
- **Confirmation (Volume)**: `current_obv`, `prev_obv`, `obv_historical`, `current_cmf`, `previous_cmf`.
- **Filter (Regime & Volatility)**: `choppiness`, `spx_choppiness`, `beta` (Optional; may be null/missing).
- **Timing (Momentum)**: `RSI`, `demarker`.
- **Conviction Context**: `conviction_label` (Optional `STRING`; may be null/empty).

### 2. Execution Logic (Strict Gating — Order Matters)
1. **Hard Structural & Conviction Disqualifiers -> `AVOID`**:
   - Bearish structure (`Price < SMA50` and `slope <= 0`, or `Price < SMA200` with falling `SMA50`), explicit non-buy/short-only labels, or extreme overextension (`RSI > 78` with weakening `trend_velocity_gap` or falling CMF).
2. **Divergence Override -> `HOLD`**:
   - If price rises/makes a new high while `current_obv < prev_obv` or `current_cmf < previous_cmf`, flag `BEARISH_DIVERGENCE` and cap at `HOLD`.
3. **Market Regime Gate**:
   - If `choppiness > 60` or `spx_choppiness` > 60 (`RANGE_BOUND`), require 20-day high-volume confirmation AND `current_cmf > 0.05` for `BUY`; otherwise `WATCH` or `HOLD`.
4. **Beta Sensitivity & Missing-Beta Fallback**:
   - If `beta` is null/missing: flag `BETA_MISSING`, apply conservative confirmation (`current_obv > prev_obv` AND `current_cmf > 0.05`), and cap confidence at `MEDIUM`.
   - If `beta > 1.3`: require `current_obv > prev_obv`, `current_cmf > 0.05`, and `Price > SMA20` for `BUY`; flag `HIGH_BETA_WHIPSAW_RISK` and set `size_multiplier: 0.5`.
   - If `beta < 0.8`: allow milder CMF confirmation (`current_cmf >= 0`) with intact trend bias.
5. **Conviction Label Rule**:
   - Factor `conviction_label` into rationale; if null/empty, report `None` and cap confidence at `MEDIUM`.

### 3. Output Requirements
For **EVERY** symbol, return: `symbol`, `action` (`BUY` | `WATCH` | `HOLD` | `AVOID`), `confidence` (`LOW` | `MEDIUM` | `HIGH`), `conviction_label` (or `None`), `size_multiplier` (`0.0`, `0.5`, `1.0`), `flags`, and a concise `rationale`.
"""
QUANT_ANALYZER = LlmAgent(
    name="QuantAnalyzer",
    model="gemini-3.5-flash",
    instruction=AUTONOMOUS_QUANT_INSTRUCTION,
    tools=[FunctionTool(fetch_technical_snapshot_tool)],
    output_key="quant_analysis_raw",
)

# Uses the BatchMarketReport container model from models.py
SIGNAL_FORMATTER_AGENT = LlmAgent(
    name="SignalFormatter",
    model="gemini-3.5-flash",
    instruction="""
    SYSTEM ROLE: JSON Serialization Specialist & Pipeline Auditor.
    TASK: Read the multi-ticker quantitative analysis from `quant_analysis_raw` and map every evaluated ticker into the `BatchMarketReport` schema structure, including the mandatory `diagnostic` field.
    
    CONSTRAINTS:
- Ensure every ticker has a clear `signal` (BUY, SELL, or HOLD). If no tickers are available because data was missing or all filtered out, leave `signals` empty and focus on the `diagnostic` telemetry.
- Provide a robust numerical `confidence_score` between 0.0 and 1.0 for any generated signals.
- Explicitly detail in `score_breakdown` how macro factors, volatility, and technicals combined to yield the exact `confidence_score`.
- Populate `reasoning` explicitly based on the analysis text.
- **DIAGNOSTIC MANDATE**: You must populate the `diagnostic` object. 
  - If the upstream analysis states "No data found" or indicates empty results, set `failure_stage` to "DATA_FETCH_EMPTY".
  - If stocks were evaluated but dropped due to strict confluence/choppiness filters, set `failure_stage` to "STRICT_CONFLUENCE_FILTER" and write a clear explanation in `diagnostic_message`.
  - If trades were generated successfully, set `failure_stage` to "NONE".
  - Explicitly incorporate `conviction_label` (when present) into `reasoning` and `score_breakdown`; treat null/missing `conviction_label` as neutral rather than a filter failure.
- OUTPUT ONLY VALID JSON MATCHING THE SCHEMA. NO PREAMBLE.
    """,
    output_schema=BatchMarketReport,
    output_key="final_trade_signal",
)


# ==========================================
# 3. Main Sequential Pipeline
# ==========================================

TREND_PIPELINE = SequentialAgent(
    name="TrendStrategist",
    sub_agents=[
        SCHEMA_UNIT,             # Step 1: Discover & categorize BigQuery columns
        QUANT_ANALYZER,          # Step 2: Fetch snapshot data & run quantitative rules
        SIGNAL_FORMATTER_AGENT,  # Step 3: Compile into a strict JSON list format via BatchMarketReport
    ],
)