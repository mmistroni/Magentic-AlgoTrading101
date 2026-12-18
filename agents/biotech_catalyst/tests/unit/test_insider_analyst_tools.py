import importlib.util
from pathlib import Path
from types import SimpleNamespace


def _load_insider_tools_module():
    """Load the insider_analyst tools module dynamically without relying on package layout."""
    here = Path(__file__).resolve().parent
    repo_root = (here / "../..").resolve()
    candidates = [
        repo_root / "biotech_catalyst" / "skills" / "insider_analyst" / "tools.py",
        repo_root / "skills" / "insider_analyst" / "tools.py",
        repo_root / "tools.py",
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError("Could not locate insider_analyst tools.py")

    spec = importlib.util.spec_from_file_location("insider_tools_mod", str(target))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tools_mod = _load_insider_tools_module()


class _FakeToolContext:
    def __init__(self, state=None):
        self.state = dict(state or {})


def _sales_payload(ticker: str) -> dict:
    return {
        "ticker": ticker,
        "total_dollars_dumped": 580_000.0,
        "sale_count": 2,
        "unique_insiders_selling": 2,
        "c_suite_sales_count": 1,
        "latest_sale_date": "2026-11-05",
        "days_since_last_sale": 8,
        "significant_sales": [],
        "error_message": None,
    }


def _news_payload(ticker: str) -> dict:
    return {
        "ticker": ticker,
        "articles": [{"date": "2026-11-04", "title": f"{ticker} update"}],
        "error_message": None,
    }


def test_stage_insider_analysis_clears_state_when_no_candidates():
    ctx = _FakeToolContext(state={"candidates": [], "staged_insiders": [{"ticker": "OLD"}]})

    result = tools_mod.stage_insider_analysis(as_of_date="2026-11-13", tool_context=ctx)

    assert result == {"count": 0, "staged_insiders": [], "error": None}
    assert ctx.state["staged_insiders"] == []


def test_stage_insider_analysis_stages_dossiers_without_squeeze(monkeypatch):
    recorded_calls = []

    def fake_sales(ticker, days_back, min_value, as_of_date):
        recorded_calls.append(("sales", ticker, days_back, min_value, as_of_date))
        return _sales_payload(ticker)

    def fake_news(ticker, as_of_date, days_back):
        recorded_calls.append(("news", ticker, as_of_date, days_back))
        return _news_payload(ticker)

    monkeypatch.setattr(
        tools_mod,
        "_scripts",
        SimpleNamespace(
            get_bearish_insider_sales=fake_sales,
            get_fmp_news=fake_news,
        ),
    )

    ctx = _FakeToolContext(state={"candidates": [{"ticker": "BCTX"}, {"ticker": "SRRK"}]})

    result = tools_mod.stage_insider_analysis(
        as_of_date="2026-11-13",
        days_back=180,
        min_value=250_000.0,
        include_news=True,
        include_squeeze=False,
        news_days_back=7,
        tool_context=ctx,
    )

    assert result["error"] is None
    assert result["count"] == 2
    assert ctx.state["staged_insiders"] == result["staged_insiders"]

    first = result["staged_insiders"][0]
    assert first["ticker"] == "BCTX"
    assert first["as_of_date"] == "2026-11-13"
    assert first["squeeze"] == {
        "short_percent_of_float": 0.0,
        "free_float": 999_999_999.0,
        "is_historical": True,
    }
    assert ("sales", "BCTX", 180, 250_000.0, "2026-11-13") in recorded_calls
    assert ("news", "BCTX", "2026-11-13", 7) in recorded_calls


def test_stage_insider_analysis_skips_news_and_fetches_squeeze(monkeypatch):
    squeeze_calls = []

    def fake_news(*args, **kwargs):
        raise AssertionError("get_fmp_news should not run when include_news=False")

    def fake_squeeze(ticker, as_of_date):
        squeeze_calls.append((ticker, as_of_date))
        return {
            "short_percent_of_float": 14.2,
            "free_float": 18_500_000.0,
            "is_historical": False,
        }

    monkeypatch.setattr(
        tools_mod,
        "_scripts",
        SimpleNamespace(
            get_bearish_insider_sales=lambda ticker, days_back, min_value, as_of_date: _sales_payload(ticker),
            get_fmp_news=fake_news,
            get_squeeze_metrics=fake_squeeze,
        ),
    )

    ctx = _FakeToolContext(state={"candidates": [{"ticker": "NVAX"}]})

    result = tools_mod.stage_insider_analysis(
        as_of_date=None,
        include_news=False,
        include_squeeze=True,
        tool_context=ctx,
    )

    assert squeeze_calls == [("NVAX", None)]
    assert result["count"] == 1
    assert result["staged_insiders"][0]["news"] == {"articles": [], "error_message": None}
    assert result["staged_insiders"][0]["squeeze"]["short_percent_of_float"] == 14.2


def test_stage_insider_analysis_handles_missing_tool_context(monkeypatch):
    monkeypatch.setattr(
        tools_mod,
        "_scripts",
        SimpleNamespace(
            get_bearish_insider_sales=lambda ticker, days_back, min_value, as_of_date: _sales_payload(ticker),
            get_fmp_news=lambda ticker, as_of_date, days_back: _news_payload(ticker),
            get_squeeze_metrics=lambda ticker, as_of_date: {
                "short_percent_of_float": 0.0,
                "free_float": 999_999_999.0,
                "is_historical": True,
            },
        ),
    )

    result = tools_mod.stage_insider_analysis(as_of_date="2026-11-13", tool_context=None)
    assert result == {"count": 0, "staged_insiders": [], "error": None}