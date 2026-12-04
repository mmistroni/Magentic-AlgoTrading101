import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


def _load_insider_tools():
    here = Path(__file__).resolve().parent
    repo_root = (here / "../..").resolve()
    candidates = [
        repo_root / "biotech_catalyst" / "skills" / "insider_analyst" / "scripts" / "insider_tools.py",
        repo_root / "skills" / "insider_analyst" / "scripts" / "insider_tools.py",
        repo_root / "scripts" / "insider_tools.py",
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError("Could not locate insider_tools.py")

    spec = importlib.util.spec_from_file_location("insider_tools_mod", str(target))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


insider_tools = _load_insider_tools()


class _FakeQueryJob:
    def __init__(self, rows):
        self._rows = rows

    def result(self):
        return self._rows


class _FakeBQClient:
    def __init__(self, rows=None, query_error=None, insert_errors=None):
        self.rows = rows or []
        self.query_error = query_error
        self.insert_errors = insert_errors or []
        self.last_job_config = None
        self.last_insert_table = None
        self.inserted_rows = []

    def query(self, sql, job_config=None):
        self.last_job_config = job_config
        if self.query_error is not None:
            raise self.query_error
        return _FakeQueryJob(self.rows)

    def insert_rows_json(self, table_ref, rows):
        self.last_insert_table = table_ref
        self.inserted_rows.extend(rows)
        return self.insert_errors


class _FakeHttpResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


@pytest.fixture
def patched_sql_file(tmp_path, monkeypatch):
    scripts_dir = tmp_path / "scripts"
    resources_dir = tmp_path / "resources"
    scripts_dir.mkdir()
    resources_dir.mkdir()

    sql_file = resources_dir / "insider_trades.sql"
    sql_file.write_text(
        "SELECT filing_date, owner_name, officer_title, shares, price FROM form4_master",
        encoding="utf-8",
    )
    monkeypatch.setattr(insider_tools, "__file__", str(scripts_dir / "insider_tools.py"))
    return sql_file


def test_get_bearish_insider_sales_computes_summary_and_cluster_metrics(patched_sql_file):
    rows = [
        # Qualifying C-suite sale ($300,000 >= $250,000; 12 days before 2026-11-13)
        SimpleNamespace(
            filing_date=date(2026, 11, 1),
            owner_name=" Alice  Vance ",
            officer_title="ceo",
            shares=10_000,
            price=30.0,
        ),
        # Second qualifying C-suite sale by same insider ($300,000; 8 days before 2026-11-13)
        # Second qualifying C-suite sale by same insider ($300,000; 8 days before 2026-11-13)
        # Second qualifying C-suite sale by same insider ($300,000; 8 days before 2026-11-13)
        SimpleNamespace(
            filing_date=date(2026, 11, 5),
            owner_name="alice vance",
            officer_title="CEO",
            shares=15_000,
            price=20.0,
        ),
        # Qualifying non-C-suite Director sale ($280,000 >= $250,000; 29 days before 2026-11-13)
        SimpleNamespace(
            filing_date=datetime(2026, 10, 15, 14, 30, tzinfo=timezone.utc),
            owner_name="Bob Mercer",
            officer_title="Director",
            shares=8_000,
            price=35.0,
        ),
        # Below min_value ($1,000 < $250,000) -> filtered out
        SimpleNamespace(
            filing_date=date(2026, 11, 2),
            owner_name="Small Seller",
            officer_title="CFO",
            shares=100,
            price=10.0,
        ),
        # Outside lookback window -> filtered out
        SimpleNamespace(
            filing_date=date(2025, 1, 1),
            owner_name="Old Seller",
            officer_title="CEO",
            shares=50_000,
            price=50.0,
        ),
    ]
    bq = _FakeBQClient(rows=rows)

    res = insider_tools.get_bearish_insider_sales(
        ticker=" bctx ",
        days_back=180,
        min_value=250_000.0,
        as_of_date="2026-11-13",
        bq_client=bq,
    )

    # 300,000 + 300,000 + 280,000 = 880,000
    assert res["ticker"] == "BCTX"
    assert res["total_dollars_dumped"] == 880_000.0
    assert res["sale_count"] == 3
    assert res["unique_insiders_selling"] == 2
    assert res["c_suite_sales_count"] == 2
    assert res["latest_sale_date"] == "2026-11-05"
    assert res["days_since_last_sale"] == 8
    assert res["error_message"] is None
    assert len(res["significant_sales"]) == 3


def test_get_bearish_insider_sales_handles_empty_and_query_error(patched_sql_file):
    empty_res = insider_tools.get_bearish_insider_sales(
        ticker="XYZ",
        as_of_date="2026-11-13",
        bq_client=_FakeBQClient(rows=[]),
    )
    assert empty_res["sale_count"] == 0
    assert empty_res["unique_insiders_selling"] == 0
    assert empty_res["c_suite_sales_count"] == 0
    assert empty_res["latest_sale_date"] is None
    assert empty_res["days_since_last_sale"] is None
    assert empty_res["total_dollars_dumped"] == 0.0
    assert empty_res["error_message"] is None

    err_res = insider_tools.get_bearish_insider_sales(
        ticker="XYZ",
        as_of_date="2026-11-13",
        bq_client=_FakeBQClient(query_error=RuntimeError("BQ permission denied")),
    )
    assert err_res["sale_count"] == 0
    assert err_res["unique_insiders_selling"] == 0
    assert err_res["c_suite_sales_count"] == 0
    assert err_res["latest_sale_date"] is None
    assert err_res["days_since_last_sale"] is None
    assert err_res["error_message"] == "BQ permission denied"


def test_get_fmp_news_parses_tickers_prefix_and_logs(monkeypatch):
    bq = _FakeBQClient()
    monkeypatch.setenv("FMP_API_KEY", "test-key")

    def fake_get(url, timeout=10):
        assert "symbols=CGAU&from=2026-07-23&to=2026-07-30" in url
        return _FakeHttpResponse(
            status_code=200,
            payload=[
                {
                    "title": "Centerra Gold (NYSE:CGAU) Drives Growth",
                    "date": "2026-07-30 16:11:45",
                    "tickers": "NYSE:CGAU",
                },
                {
                    "title": "Other stock headline",
                    "date": "2026-07-30 15:00:00",
                    "tickers": "NASDAQ:AAPL",
                },
            ],
        )

    monkeypatch.setattr(insider_tools.requests, "get", fake_get)

    res = insider_tools.get_fmp_news(
        ticker="cgau",
        as_of_date="2026-07-30",
        days_back=7,
        bq_client=bq,
    )

    assert res["ticker"] == "CGAU"
    assert res["error_message"] is None
    assert res["articles"] == [
        {
            "date": "2026-07-30 16:11:45",
            "title": "Centerra Gold (NYSE:CGAU) Drives Growth",
        }
    ]
    assert bq.last_insert_table == insider_tools.NEWS_TABLE_REF
    assert len(bq.inserted_rows) == 1