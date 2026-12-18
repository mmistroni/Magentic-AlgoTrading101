import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.integration

SELL_FIXTURES = [
    ("ADMA", "2026-12-15", 84, True),
    ("SE", "2026-12-16", 978, False),
    ("DUOL", "2026-12-14", 761, True),
    ("ZM", "2026-12-14", 242, False),
]


def _load_module(module_name: str, relative_path: str):
    here = Path(__file__).resolve().parent
    repo_root = (here / "../..").resolve()
    candidates = [
        repo_root / "biotech_catalyst" / "skills" / "insider_analyst" / relative_path,
        repo_root / "skills" / "insider_analyst" / relative_path,
        repo_root / relative_path,
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError(f"Could not locate {relative_path}")

    spec = importlib.util.spec_from_file_location(module_name, str(target))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


insider_scripts = _load_module("insider_tools_int", "scripts/insider_tools.py")
insider_tools = _load_module("insider_analyst_tools_int", "tools.py")


class _SessionStateContext:
    def __init__(self, state=None):
        self.state = dict(state or {})


@pytest.fixture(scope="module", autouse=True)
def require_gcp_credentials():
    env_cred = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    local_key = Path("gcp_key.json")

    if env_cred:
        if not Path(env_cred).is_file():
            pytest.fail(f"GOOGLE_APPLICATION_CREDENTIALS missing on disk: {env_cred}")
        return

    if local_key.is_file():
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(local_key.resolve())
        return

    pytest.fail(
        "Missing GCP credentials: set GOOGLE_APPLICATION_CREDENTIALS or provide gcp_key.json."
    )


def test_insider_trades_sql_asset_contract():
    sql = insider_scripts.load_sql_query("insider_trades.sql")
    upper_sql = sql.upper()
    assert "SELECT" in upper_sql
    assert "FROM" in upper_sql
    assert "SELL" in upper_sql
    assert "@tk" in sql or "TK" in upper_sql


@pytest.mark.parametrize(
    "ticker,as_of_date,min_expected_rows,has_named_owners",
    SELL_FIXTURES,
)
def test_live_bigquery_form4_sell_rows_found(
    ticker, as_of_date, min_expected_rows, has_named_owners
):
    sales = insider_scripts.get_bearish_insider_sales(
        ticker=ticker,
        days_back=900,
        min_value=0.0,
        as_of_date=as_of_date,
    )

    assert sales["ticker"] == ticker
    assert sales["error_message"] is None
    assert sales["sale_count"] > 0
    if has_named_owners:
        assert sales["unique_insiders_selling"] >= 1
    else:
        assert sales["unique_insiders_selling"] == 0
    assert isinstance(sales["c_suite_sales_count"], int)
    assert isinstance(sales["total_dollars_dumped"], float)
    assert sales["latest_sale_date"] is not None
    assert sales["latest_sale_date"] <= as_of_date
    assert isinstance(sales["days_since_last_sale"], int)
    assert sales["days_since_last_sale"] >= 0
    assert sales["sale_count"] <= min_expected_rows * 2


def test_live_bigquery_staging_contract_and_point_in_time_cutoff(monkeypatch):
    ticker = os.environ.get("TEST_INSIDER_TICKER", "ADMA").strip().upper()
    as_of_date = os.environ.get("TEST_AS_OF_DATE", "2026-12-15")

    live_scripts_proxy = SimpleNamespace(
        get_bearish_insider_sales=insider_scripts.get_bearish_insider_sales,
        get_fmp_news=insider_scripts.get_fmp_news,
        get_squeeze_metrics=getattr(insider_scripts, "get_squeeze_metrics", None),
    )
    monkeypatch.setattr(insider_tools, "_scripts", live_scripts_proxy)

    ctx = _SessionStateContext(state={"candidates": [{"ticker": ticker}]})
    stage_fn = (
        insider_tools.stage_insider_analysis_tool.func
        if hasattr(insider_tools.stage_insider_analysis_tool, "func")
        else insider_tools.stage_insider_analysis
    )

    staged = stage_fn(
        as_of_date=as_of_date,
        days_back=365,
        min_value=50_000.0,
        include_news=False,
        include_squeeze=False,
        tool_context=ctx,
    )

    assert staged["error"] is None
    assert staged["count"] == 1
    assert ctx.state["staged_insiders"] == staged["staged_insiders"]

    dossier = json.loads(json.dumps(ctx.state["staged_insiders"]))[0]
    print(f"Staged dossier for {ticker} as of {as_of_date}: {dossier}")
    assert dossier["ticker"] == ticker
    assert dossier["as_of_date"] == as_of_date

    insider = dossier["insider"]
    assert insider["error_message"] is None
    assert insider["total_dollars_dumped"] >= 50_000.0
    assert len(insider["significant_sales"]) >= 1

    sale_dates = [sale["date"] for sale in insider["significant_sales"] if sale.get("date")]
    if sale_dates:
        assert max(sale_dates) <= as_of_date