import importlib.util
import inspect
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from google.adk.tools import FunctionTool

pytestmark = pytest.mark.integration


def _load_tools_module():
    project_root = Path(__file__).resolve().parents[2]  # .../agents/biotech_catalyst
    candidates = [
        project_root / "biotech_catalyst" / "skills" / "bq_scout" / "tools.py",
        project_root / "skills" / "bq_scout" / "tools.py",
    ]
    tools_path = next((p for p in candidates if p.is_file()), None)
    if tools_path is None:
        raise FileNotFoundError(f"Could not locate bq_scout/tools.py; checked {candidates}")

    spec = importlib.util.spec_from_file_location("bq_scout_tools_integration", tools_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tools_mod = _load_tools_module()


def _invoke_fn(reference_date: str = "", state: dict | None = None):
    tool_context = MagicMock()
    tool_context.state = state if state is not None else {"candidates": []}

    fn = getattr(tools_mod, "fetch_clinical_signals_fn", None)
    if fn is None:
        wrapped = tools_mod.fetch_clinical_signals_tool
        fn = getattr(wrapped, "func", wrapped)

    response = fn(reference_date=reference_date, tool_context=tool_context)
    return response, tool_context.state["candidates"]


def test_fetch_clinical_signals_fn_signature_and_tool_wrapper():
    fn = getattr(tools_mod, "fetch_clinical_signals_fn", None)
    assert callable(fn), "Expected callable fetch_clinical_signals_fn in bq_scout/tools.py"

    sig = inspect.signature(fn)
    ref_param = sig.parameters["reference_date"]
    assert ref_param.annotation is str, f"Expected str annotation, got {ref_param.annotation}"
    assert ref_param.default == "", f"Expected empty string default, got {ref_param.default!r}"

    wrapped = tools_mod.fetch_clinical_signals_tool
    assert isinstance(wrapped, FunctionTool)
    declaration = wrapped._get_declaration()
    assert declaration is not None


@pytest.mark.parametrize(
    ("reference_date", "expected_ticker", "expected_nct_id", "min_count"),
    [
        ("2026-09-03 06:03:20 UTC", "INCY", "NCT06873789", 1),
        ("2026-11-13 06:02:18 UTC", "ELTX", "NCT06723171", 1),
    ],
)
def test_bq_scout_fn_returns_expected_candidates_for_reference_date(
    reference_date: str,
    expected_ticker: str,
    expected_nct_id: str,
    min_count: int,
):
    response, candidates = _invoke_fn(reference_date=reference_date)

    assert response.error is None, f"Tool returned error: {response.error}"
    assert response.count >= min_count
    assert len(response.signals) == response.count

    # Ensure dates were coerced to ISO/string rather than leaking datetime objects
    for signal in response.signals:
        if signal.failure_post_date is not None:
            assert isinstance(signal.failure_post_date, str)

    unique_tickers = {s.ticker for s in response.signals if s.ticker}
    assert len(candidates) <= len(unique_tickers)

    matched = [
        item
        for item in candidates
        if item.get("ticker") == expected_ticker and item.get("nct_id") == expected_nct_id
    ]
    assert len(matched) == 1
    assert matched[0].get("failure_status") in {"TERMINATED", "SUSPENDED", "WITHDRAWN"}


def test_bq_scout_fn_merges_existing_candidates_without_duplicates():
    seed_candidates = [
        {"ticker": "GILD", "nct_id": "NCT06544733", "failure_status": "TERMINATED"},
        "INVALID_NON_DICT_ENTRY",
    ]
    response, candidates = _invoke_fn(
        reference_date="2026-11-13 06:02:18 UTC",
        state={"candidates": seed_candidates},
    )

    print(f'===== response is:{response }')
    assert response.error is None
    tickers = [c.get("ticker") for c in candidates if isinstance(c, dict)]
    assert len(tickers) == len(set(tickers)), f"Duplicate tickers in state: {tickers}"
    assert "GILD" in tickers


def test_bq_scout_fn_returns_empty_result_for_quiet_window():
    response, candidates = _invoke_fn(reference_date="2026-08-15 00:00:00 UTC")

    assert response.error is None
    assert response.count == 0
    assert response.signals == []
    assert candidates == []