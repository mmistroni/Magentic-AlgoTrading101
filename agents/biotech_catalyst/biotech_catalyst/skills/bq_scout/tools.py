import importlib.util
from pathlib import Path
import sys
from typing import Optional

from google.adk.tools import FunctionTool, ToolContext

from biotech_catalyst.schemas import ClinicalSignalRecord, ClinicalSignalResponse

_current_dir = Path(__file__).resolve().parent
_script_path = _current_dir / "scripts" / "bq_scout_tools.py"

_spec = importlib.util.spec_from_file_location("bq_scout_tools", _script_path)
assert _spec is not None and _spec.loader is not None
_bq_scout_tools = importlib.util.module_from_spec(_spec)
sys.modules["bq_scout_tools"] = _bq_scout_tools
_spec.loader.exec_module(_bq_scout_tools)

fetch_clinical_signals = _bq_scout_tools.fetch_clinical_signals


def fetch_clinical_signals_fn(
    reference_date: str = "",
    tool_context: Optional[ToolContext] = None,
) -> ClinicalSignalResponse:
    """Retrieves terminated or suspended clinical trial signals from BigQuery."""
    effective_ref_date = reference_date.strip() or None
    try:
        raw_signals = fetch_clinical_signals(effective_ref_date)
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

        if tool_context and signal_items:
            raw_candidates = tool_context.state.get("candidates", [])
            candidates = [c for c in raw_candidates if isinstance(c, dict)]
            by_ticker = {c.get("ticker"): c for c in candidates if c.get("ticker")}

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
        return ClinicalSignalResponse(
            reference_date=reference_date,
            error=str(e),
        )


fetch_clinical_signals_tool = FunctionTool(fetch_clinical_signals_fn)