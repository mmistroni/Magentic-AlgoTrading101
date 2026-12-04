from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from google.adk.tools import FunctionTool, ToolContext


def _load_insider_scripts():
    here = Path(__file__).resolve().parent
    script_path = here / "scripts" / "insider_tools.py"
    if not script_path.is_file():
        raise FileNotFoundError(f"Insider script not found: {script_path}")

    spec = importlib.util.spec_from_file_location("insider_analyst_scripts_mod", str(script_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_scripts = _load_insider_scripts()


def _extract_tickers(candidates: Any) -> list[str]:
    """Extract normalized unique ticker strings from state['candidates']."""
    if not isinstance(candidates, list):
        return []

    tickers: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        raw_ticker = (
            item.get("ticker")
            if isinstance(item, dict)
            else getattr(item, "ticker", None)
        )
        if not raw_ticker:
            continue
        sym = str(raw_ticker).strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            tickers.append(sym)
    return tickers


def stage_insider_analysis(
    as_of_date: str | None = None,
    days_back: int = 180,
    min_value: float = 250_000.0,
    include_news: bool = True,
    include_squeeze: bool = True,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Stage insider sales, optional news, and optional squeeze metrics for candidates in state."""
    state = tool_context.state if tool_context is not None else {}
    tickers = _extract_tickers(state.get("candidates", []))

    if not tickers:
        staged: list[dict[str, Any]] = []
        if tool_context is not None:
            tool_context.state["staged_insiders"] = staged
        return {
            "count": 0,
            "staged_insiders": staged,
            "error": None,
        }

    staged_records: list[dict[str, Any]] = []
    for ticker in tickers:
        insider_data = _scripts.get_bearish_insider_sales(
            ticker=ticker,
            days_back=days_back,
            min_value=min_value,
            as_of_date=as_of_date,
        )

        record: dict[str, Any] = {
            "ticker": ticker,
            "as_of_date": as_of_date,
            "insider_sales": insider_data,
            "news": None,
            "squeeze": None,
        }

        if include_news:
            record["news"] = _scripts.get_fmp_news(
                ticker=ticker,
                as_of_date=as_of_date or "",
            )

        if include_squeeze:
            record["squeeze"] = _scripts.get_squeeze_metrics(
                ticker=ticker,
                as_of_date=as_of_date,
            )

        staged_records.append(record)

    if tool_context is not None:
        tool_context.state["staged_insiders"] = staged_records

    return {
        "count": len(staged_records),
        "staged_insiders": staged_records,
        "error": None,
    }


stage_insider_analysis_tool = FunctionTool(func=stage_insider_analysis)