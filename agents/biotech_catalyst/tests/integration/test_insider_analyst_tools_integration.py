import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import google.auth
import pytest
from google.cloud import bigquery

pytestmark = pytest.mark.integration

# Verified SELL fixtures from job_M7SoAEWSKPxgoOEuWyzNHQMQYGsL.csv
SELL_FIXTURES = [
    ("ADMA", "2026-12-15", 84),
    ("SE", "2026-12-16", 978),
    ("DUOL", "2026-12-14", 761),
    ("ZM", "2026-12-14", 242),
]


def _load_module(module_name: str, relative_path: str):
    """Load an insider_analyst module via importlib to match repo conventions."""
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
    """Minimal ToolContext stand-in carrying a mutable session state dict."""

    def __init__(self, state=None):
        self.state = dict(state or {})


@pytest.fixture(scope="module", autouse=True)
def require_google_application_credentials():
    """Fail every test in this module if GOOGLE_APPLICATION_CREDENTIALS is unset or invalid."""
    cred_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if not cred_path:
        pytest.fail(
            "GOOGLE_APPLICATION_CREDENTIALS is not set. "
            "Export the path to your GCP service account JSON before running integration tests."
        )

    cred_file = Path(cred_path)
    if not cred_file.is_file():
        pytest.fail(
            f"GOOGLE_APPLICATION_CREDENTIALS does not point to an existing file: {cred_path}"
        )


@pytest.fixture(scope="module")
def bq_client(require_google_application_credentials) -> bigquery.Client:
    """Build a read-only BigQuery client explicitly from GOOGLE_APPLICATION_CREDENTIALS."""
    cred_path = os.environ["GOOGLE_APPLICATION_CREDENTIALS"].strip()
    try:
        credentials, project = google.auth.load_credentials_from_file(
            cred_path,
            scopes=["https://www.googleapis.com/auth/bigquery.readonly"],
        )
    except Exception as exc:
        pytest.fail(
            f"Failed to load credentials from GOOGLE_APPLICATION_CREDENTIALS ({cred_path}): {exc}"
        )

    target_project = getattr(insider_scripts, "PROJECT_ID", None) or project
    if not target_project:
        pytest.fail("Could not determine GCP project ID for BigQuery client.")

    return bigquery.Client(project=target_project, credentials=credentials)


def test_insider_trades_sql_asset_contract():
    sql = insider_scripts.load_sql_query("insider_trades.sql")
    upper_sql = sql.upper()
    assert "SELECT" in upper_sql
    assert "FROM" in upper_sql
    assert "SELL" in upper_sql
    assert "@tk" in sql or "TK" in upper_sql


@pytest.mark.parametrize("ticker,as_of_date,min_expected_rows", SELL_FIXTURES)
def test_live_bigquery_form4_sell_rows_found(bq_client, ticker, as_of_date, min_expected_rows):
    sales = insider_scripts.get_bearish_insider_sales(
        ticker=ticker,
        days_back=900,
        min_value=0.0,
        as_of_date=as_of_date,
        bq_client=bq_client,
    )

    assert sales["ticker"] == ticker
    assert sales["error_message"] is None
    assert sales["sale_count"] > 0
    assert sales["unique_insiders_selling"] >= 1
    assert isinstance(sales["c_suite_sales_count"], int)
    assert isinstance(sales["total_dollars_dumped"], float)
    assert sales["latest_sale_date"] is not None
    assert sales["latest_sale_date"] <= as_of_date
    assert isinstance(sales["days_since_last_sale"], int)
    assert sales["days_since_last_sale"] >= 0
    assert sales["sale_count"] <= min_expected_rows * 2


def test_live_bigquery_staging_contract_and_point_in_time_cutoff(bq_client, monkeypatch):
    ticker = os.environ.get("TEST_INSIDER_TICKER", "ADMA").strip().upper()
    as_of_date = os.environ.get("TEST_AS_OF_DATE", "2026-12-15")

    live_scripts_proxy = SimpleNamespace(
        get_bearish_insider_sales=lambda **kwargs: insider_scripts.get_bearish_insider_sales(
            bq_client=bq_client, **kwargs
        ),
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

    serialized = json.dumps(ctx.state["staged_insiders"])
    round_tripped = json.loads(serialized)
    dossier = round_tripped[0]

    assert dossier["ticker"] == ticker
    assert dossier["as_of_date"] == as_of_date
    assert dossier["insider"]["error_message"] is None
    assert dossier["insider"]["sale_count"] >= 1
    latest_date = dossier["insider"]["latest_sale_date"]
    if latest_date is not None:
        assert latest_date <= as_of_date