import importlib.util
from pathlib import Path
from typing import Any

from google.adk.tools import FunctionTool, ToolContext

from biotech_catalyst.schemas import InsiderAnalystDossier
import json
import logging

logger = logging.getLogger(__name__)

# 1. Dynamically load scripts/insider_tools.py using an absolute path
_current_dir = Path(__file__).resolve().parent
_script_path = _current_dir / "scripts" / "insider_tools.py"

_spec = importlib.util.spec_from_file_location("insider_tools", _script_path)
if _spec is None or _spec.loader is None:
    raise ImportError(f"Could not load insider_tools module from {_script_path}")

_scripts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_scripts)


def _extract_tickers(candidates: Any) -> list[str]:
    """Extract unique, normalized ticker symbols from candidate dicts or objects."""
    if not isinstance(candidates, list):
        return []

    tickers: list[str] = []
    for item in candidates:
        raw_ticker = (
            item.get("ticker")
            if isinstance(item, dict)
            else getattr(item, "ticker", None)
        )
        if isinstance(raw_ticker, str):
            normalized = raw_ticker.strip().upper()
            if normalized and normalized not in tickers:
                tickers.append(normalized)
    return tickers


def _default_squeeze_payload(as_of_date: str | None) -> dict[str, Any]:
    """Fallback squeeze payload for point-in-time historical runs or removed metrics."""
    return {
        "short_percent_of_float": 0.0,
        "free_float": 999_999_999.0,
        "is_historical": bool(as_of_date),
    }


def stage_insider_analysis(
    as_of_date: str | None = None,
    days_back: int = 180,
    min_value: float = 250_000.0,
    include_news: bool = True,
    include_squeeze: bool = False,
    news_days_back: int = 7,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Stage validated insider, news, and optional squeeze dossiers for candidates in state."""
    state = tool_context.state if tool_context is not None else {}
    tickers = _extract_tickers(state.get("candidates", []))

    if not tickers:
        if tool_context is not None:
            tool_context.state["staged_insiders"] = []
        return {
            "count": 0,
            "staged_insiders": [],
            "error": None,
        }

    squeeze_fn = getattr(_scripts, "get_squeeze_metrics", None)
    staged_records: list[dict[str, Any]] = []

    for ticker in tickers:
        insider_data = _scripts.get_bearish_insider_sales(
            ticker=ticker,
            days_back=days_back,
            min_value=min_value,
            as_of_date=as_of_date,
        )

        news_data = (
            _scripts.get_fmp_news(
                ticker=ticker,
                as_of_date=as_of_date or "",
                days_back=news_days_back,
            )
            if include_news
            else {"articles": [], "error_message": None}
        )

        if include_squeeze and callable(squeeze_fn):
            squeeze_data = squeeze_fn(
                ticker=ticker,
                as_of_date=as_of_date,
            )
        else:
            squeeze_data = _default_squeeze_payload(as_of_date)

        dossier = InsiderAnalystDossier.model_validate(
            {
                "ticker": ticker,
                "as_of_date": as_of_date,
                "insider": insider_data,
                "news": news_data,
                "squeeze": squeeze_data,
            }
        )
        staged_records.append(dossier.model_dump(mode="json"))

    if tool_context is not None:
        tool_context.state["staged_insiders"] = staged_records

    return {
        "count": len(staged_records),
        "staged_insiders": staged_records,
        "error": None,
    }


stage_insider_analysis_tool = FunctionTool(stage_insider_analysis)