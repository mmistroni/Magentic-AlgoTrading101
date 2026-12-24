import importlib.util
from pathlib import Path
import sys
from typing import Optional

from google.adk.tools import FunctionTool, ToolContext

# Use absolute package import for schemas to prevent 'unknown location' errors
from biotech_catalyst.schemas import ClinicalSignalRecord, ClinicalSignalResponse

# 1. Dynamically load bq_scout_tools.py using absolute file paths
# (This completely avoids relative dot-imports and hyphenated folder resolution issues)
_current_dir = Path(__file__).resolve().parent
_script_path = _current_dir / "scripts" / "bq_scout_tools.py"

_spec = importlib.util.spec_from_file_location("bq_scout_tools", _script_path)
assert _spec is not None and _spec.loader is not None
_bq_scout_tools = importlib.util.module_from_spec(_spec)
sys.modules["bq_scout_tools"] = _bq_scout_tools
_spec.loader.exec_module(_bq_scout_tools)

# Extract the underlying query function safely
fetch_clinical_signals = _bq_scout_tools.fetch_clinical_signals


def fetch_clinical_signals_fn(
    reference_date: str = "",
    tool_context: Optional[ToolContext] = None,
) -> ClinicalSignalResponse:
    """Retrieves terminated or suspended clinical trial signals from BigQuery up to a target reference date.

    Use this tool as the primary entry point to extract negative clinical trial catalysts
    (e.g., TERMINATED, SUSPENDED, WITHDRAWN) from BigQuery up to the specified `reference_date`.
    Each returned signal item includes trial metadata, sponsor details, trial title, and failure reasons.

    Args:
        reference_date (str): Cutoff reference timestamp string (e.g., '2025-12-03 23:59:59 UTC').
        tool_context (Optional[ToolContext]): ADK runtime tool context used to update shared pipeline state.

    Returns:
        ClinicalSignalResponse: Pydantic object containing the reference date, total count,
            and a list of ClinicalSignalRecord models (or an error message if the query fails).
    """
    effective_ref_date = reference_date.strip() or None
    try:
        raw_signals = fetch_clinical_signals(effective_ref_date)
        print(f"Fetched {len(raw_signals)} clinical signal records for {reference_date}")

        signal_items = [
            item
            if isinstance(item, ClinicalSignalRecord)
            else ClinicalSignalRecord(
                **(item.model_dump() if hasattr(item, "model_dump") else dict(item))
            )
            for item in raw_signals
        ]

        response = ClinicalSignalResponse(
            reference_date=reference_date,
            signals=signal_items,
            count=len(signal_items),
        )

        # 2. Mutate shared PipelineState via ADK ToolContext
        if tool_context and signal_items:
            raw_candidates = tool_context.state.get("candidates", [])
            candidates = [c for c in raw_candidates if isinstance(c, dict)]
            by_ticker = {
                c["ticker"]: c
                for c in candidates
                if c.get("ticker")
            }

            for item in signal_items:
                candidate_dict = {
                    "ticker": item.ticker,
                    "cusip": item.cusip,
                    "sponsor": item.sponsor,
                    "failure_status": item.failure_status,
                    "failure_post_date": item.failure_post_date,
                    "nct_id": item.nct_id,
                    "trial_title": item.trial_title,
                    "failure_reason": item.failure_reason,
                }
                if item.ticker in by_ticker:
                    by_ticker[item.ticker].update(candidate_dict)
                else:
                    by_ticker[item.ticker] = candidate_dict

            tool_context.state["candidates"] = list(by_ticker.values())

        return response

    except Exception as e:
        print(f"Error fetching clinical signals: {e}")
        return ClinicalSignalResponse(
            reference_date=reference_date,
            error=str(e),
        )


# 3. Correctly wrap the function tool so ADK and the LLM agent can consume it
fetch_clinical_signals_tool = FunctionTool(fetch_clinical_signals_fn)