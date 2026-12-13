from typing import List, Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator


class TechnicalSchema(BaseModel):
    """Schema mapping for BigQuery technical snapshot columns.

    Schema alias & spelling notes:
    - 'prev_obv' in quant rules maps to BigQuery column 'previous_obv'.
    - 'obv_historical' in quant rules maps to BigQuery column 'obv_last_20_days'.
    - 'current_cmf' in quant rules maps to BigQuery column 'last_cmf'.
    - 'spx_choppiness' in quant rules maps to BigQuery column 'spx_choppyness' (note double 'p').
    - 'conviction_label' exists only in the 34-column table and may be NULL/None.
    """

    metadata: list[str] = Field(
        default_factory=list,
        description=(
            "Metadata columns such as symbol, ticker, exchange, country, marketCap, "
            "asodate, cob, selection, highlight, and optionally 'conviction_label' "
            "(present in 34-col schema; nullable)."
        ),
    )
    indicators: list[str] = Field(
        default_factory=list,
        description=(
            "Trend and momentum columns: SMA20, SMA50, SMA200, slope, slope_old, "
            "trend_velocity_gap, RSI, demarker, ADX, fib_161, ewo, choppiness, "
            "and 'spx_choppyness' (maps to prompt 'spx_choppiness')."
        ),
    )
    volume_metrics: list[str] = Field(
        default_factory=list,
        description=(
            "Volume and money-flow columns: current_obv, 'previous_obv' (maps to "
            "prompt 'prev_obv'), 'obv_last_20_days' (maps to prompt 'obv_historical'), "
            "'last_cmf' (maps to prompt 'current_cmf'), previous_cmf, and cmf_last_20_days."
        ),
    )
    beta: list[str] = Field(
        default_factory=list,
        description="Beta columns, such as 'beta' (optional/nullable).",
    )

    @field_validator("indicators")
    @classmethod
    def check_min_indicators(cls, v):
        if len(v) < 2:
            raise ValueError("Strategic analysis requires at least 2 indicators for confluence.")
        return v

    @field_validator("metadata")
    @classmethod
    def must_have_identity(cls, v):
        if not any(item.lower() in ["ticker", "symbol"] for item in v):
            raise ValueError("Identity field (ticker/symbol) missing from schema.")
        return v

    @model_validator(mode="before")
    @classmethod
    def debug_input_data(cls, data):
        print(f"DEBUG: ======Pydantic receiving data: {data}")
        return data

    @model_validator(mode="after")
    def check_for_empty_discovery(self):
        if not self.indicators and not self.metadata:
            raise ValueError("The Agent failed to map any columns from the discovery tool.")
        return self


class ParameterBreakdown(BaseModel):
    technical_weights: str = Field(
        description="Explanation of technical indicator score (e.g., OBV + CMF = +0.8)"
    )
    macro_regime_impact: str = Field(
        description=(
            "Impact of broader market regime, volatility, and optional conviction_label "
            "(e.g., Range-bound penalty applied; conviction_label=None treated as neutral)."
        )
    )


class TrendSignal(BaseModel):
    ticker: str
    signal: Literal["BUY", "SELL", "HOLD"]
    conviction_label: Optional[str] = Field(
        default=None,
        description="Optional conviction_label from the 34-column snapshot; None if null/missing.",
    )
    confidence_score: float = Field(
        ge=0,
        le=1,
        description="Calculated conviction score based on technicals and macro factors.",
    )
    technical_indicators: List[str] = Field(
        description="List of indicators used (e.g., RSI, MACD)"
    )
    fundamental_metrics: List[str] = Field(
        description="List of metrics used (e.g., P/E ratio, Revenue Growth)"
    )
    score_breakdown: ParameterBreakdown = Field(
        description="Detailed audit explaining how the numerical confidence_score was derived."
    )
    reasoning: str


class PipelineDiagnostic(BaseModel):
    snapshot_date_queried: str
    rows_fetched_count: int = Field(description="Number of rows returned by BigQuery tool.")
    failure_stage: Literal[
        "NONE",
        "DATA_FETCH_EMPTY",
        "SCHEMA_VALIDATION_ERROR",
        "STRICT_CONFLUENCE_FILTER",
    ] = Field(description="The exact choke point where candidates were dropped.")
    diagnostic_message: str = Field(
        description="Detailed explanation of why no signals were generated."
    )


class BatchMarketReport(BaseModel):
    """Batch report container for multi-ticker runs.

    Breakdown of macro, volatility, technicals, and optional conviction_label.
    Treat 'previous_obv'/'prev_obv', 'obv_last_20_days'/'obv_historical',
    'last_cmf'/'current_cmf', and 'spx_choppyness'/'spx_choppiness' as equivalent.
    """

    signals: List[TrendSignal] = Field(
        description="List of individual stock trend signals evaluated during the pipeline run.",
        default_factory=list,
    )
    diagnostic: PipelineDiagnostic = Field(
        description="Diagnostic metadata explaining pipeline health and why candidates were or were not generated."
    )