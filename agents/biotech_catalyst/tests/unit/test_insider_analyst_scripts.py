import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _load_scripts_insider_tools():
    here = Path(__file__).resolve().parent
    repo_root = (here / "../..").resolve()
    candidates = [
        repo_root / "biotech_catalyst" / "skills" / "insider_analyst" / "scripts" / "insider_tools.py",
        repo_root / "skills" / "insider_analyst" / "scripts" / "insider_tools.py",
        repo_root / "scripts" / "insider_tools.py",
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError(
            f"Could not find insider_tools.py in {[str(c) for c in candidates]}"
        )

    spec = importlib.util.spec_from_file_location("scripts_insider_tools", str(target))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


insider_tools = _load_scripts_insider_tools()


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
        self.last_sql = None
        self.last_job_config = None
        self.last_insert_table = None
        self.inserted_rows = []

    def query(self, sql, job_config=None):
        self.last_sql = sql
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
        """
        SELECT filing_date, owner_name, officer_title, shares, price
        FROM `datascience-projects.gcp_shareloader.form4_master`
        WHERE ticker = @tk
          AND filing_date BETWEEN DATE_SUB(@dt, INTERVAL @db DAY) AND @dt
        """.strip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(insider_tools, "__file__", str(scripts_dir / "insider_tools.py"))
    return sql_file


def test_load_sql_query(patched_sql_file):
    sql = insider_tools.load_sql_query("insider_trades.sql")
    assert "form4_master" in sql
    assert "WHERE ticker = @tk" in sql


def test_get_bearish_insider_sales_filters_and_sums(patched_sql_file):
    rows = [
        # Qualifying CEO sale: 10,000 * 30.0 = 300,000.0
        SimpleNamespace(
            filing_date=date(2026, 11, 1),
            owner_name="Alice Vance",
            officer_title="CEO",
            shares=10_000,
            price=30.0,
        ),
        # Qualifying Director sale (UTC datetime): 8,000 * 35.0 = 280,000.0
        SimpleNamespace(
            filing_date=datetime(2026, 10, 15, 14, 30, tzinfo=timezone.utc),
            owner_name="Bob Mercer",
            officer_title="Board Director",
            shares=8_000,
            price=35.0,
        ),
        # Excluded: below min_value (100 * 10 = 1,000.0 < 250,000.0)
        SimpleNamespace(
            filing_date=date(2026, 11, 2),
            owner_name="Small Seller",
            officer_title="CFO",
            shares=100,
            price=10.0,
        ),
        # Excluded: role not in KEY_ROLES
        SimpleNamespace(
            filing_date=date(2026, 11, 3),
            owner_name="Lab Lead",
            officer_title="VP RESEARCH",
            shares=50_000,
            price=20.0,
        ),
        # Excluded: outside [cutoff_date, anchor_date]
        SimpleNamespace(
            filing_date=date(2025, 1, 1),
            owner_name="Stale Seller",
            officer_title="CEO",
            shares=50_000,
            price=20.0,
        ),
    ]
    bq = _FakeBQClient(rows=rows)

    result = insider_tools.get_bearish_insider_sales(
        ticker=" eltx ",
        days_back=180,
        min_value=250_000.0,
        as_of_date="2026-11-13",
        bq_client=bq,
    )

    assert isinstance(result, dict)
    assert result["ticker"] == "ELTX"
    assert result["total_dollars_dumped"] == 580_000.0
    assert result["error_message"] is None
    assert result["significant_sales"] == [
        {
            "date": "2026-11-01",
            "name": "Alice Vance",
            "title": "CEO",
            "value_sold": 300_000.0,
        },
        {
            "date": "2026-10-15",
            "name": "Bob Mercer",
            "title": "BOARD DIRECTOR",
            "value_sold": 280_000.0,
        },
    ]

    params = {p.name: p.value for p in bq.last_job_config.query_parameters}
    dt_str = params["dt"].isoformat() if hasattr(params["dt"], "isoformat") else str(params["dt"])
    assert params["tk"] == "ELTX"
    assert dt_str == "2026-11-13"
    assert params["db"] == 180


def test_get_bearish_insider_sales_bq_error(patched_sql_file):
    bq = _FakeBQClient(query_error=RuntimeError("BQ query failed"))

    result = insider_tools.get_bearish_insider_sales(
        ticker="INCY",
        as_of_date="2026-11-13",
        bq_client=bq,
    )

    assert isinstance(result, dict)
    assert result["ticker"] == "INCY"
    assert result["total_dollars_dumped"] == 0.0
    assert result["significant_sales"] == []
    assert "BQ query failed" in result["error_message"]


def test_log_news_context_to_bigquery():
    bq = _FakeBQClient()

    empty = insider_tools.log_news_context_to_bigquery("ELTX", "2026-11-13", [], bq_client=bq)
    assert empty == {"ticker": "ELTX", "inserted_count": 0, "errors": []}

    logged = insider_tools.log_news_context_to_bigquery(
        "eltx",
        "2026-11-13",
        [{"title": "Phase 2 trial paused"}],
        source_name="FMPNews",
        bq_client=bq,
    )
    assert logged["ticker"] == "ELTX"
    assert logged["inserted_count"] == 1
    assert logged["errors"] == []
    assert bq.last_insert_table == insider_tools.NEWS_TABLE_REF
    assert bq.inserted_rows[0]["headline"] == "Phase 2 trial paused"


def test_get_fmp_news_historical_and_logs(monkeypatch):
    bq = _FakeBQClient()
    monkeypatch.setattr(insider_tools.bigquery, "Client", lambda project=None: bq)
    monkeypatch.setenv("FMP_API_KEY", "test-fmp-key")

    calls = []

    def fake_get(url, timeout=10):
        calls.append((url, timeout))
        return _FakeHttpResponse(
            status_code=200,
            payload=[
                {
                    "symbol": "ELTX",
                    "publishedDate": "2026-11-10 11:00:00",
                    "title": "ELTX clinical hold update",
                },
                {
                    "symbol": "OTHER",
                    "publishedDate": "2026-11-10 12:00:00",
                    "title": "Other company headline",
                },
            ],
        )

    monkeypatch.setattr(insider_tools.requests, "get", fake_get)

    res = insider_tools.get_fmp_news(ticker="eltx", as_of_date="2026-11-13")

    assert isinstance(res, dict)
    assert res["ticker"] == "ELTX"
    assert res["error_message"] is None
    assert res["articles"] == [
        {
            "date": "2026-11-10 11:00:00",
            "title": "ELTX clinical hold update",
        }
    ]
    assert len(calls) == 1
    assert calls[0][1] == 10
    assert "symbols=ELTX&from=2026-11-06&to=2026-11-13" in calls[0][0]
    assert len(bq.inserted_rows) == 1


def test_get_fmp_news_http_error_and_empty(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "test-fmp-key")
    monkeypatch.setattr(
        insider_tools.requests,
        "get",
        lambda url, timeout=10: _FakeHttpResponse(status_code=500, text="Internal Server Error"),
    )

    err_res = insider_tools.get_fmp_news("ELTX", as_of_date="2026-11-13")
    assert isinstance(err_res, dict)
    assert err_res["articles"] == []
    assert "HTTP 500" in err_res["error_message"]

    monkeypatch.setattr(
        insider_tools.requests,
        "get",
        lambda url, timeout=10: _FakeHttpResponse(status_code=200, payload=[]),
    )

    empty_res = insider_tools.get_fmp_news("ELTX", as_of_date="2026-11-13")
    assert isinstance(empty_res, dict)
    assert empty_res["articles"] == []
    assert empty_res["error_message"] == "No news found."


def test_get_squeeze_metrics_historical_and_live(monkeypatch):
    hist = insider_tools.get_squeeze_metrics("eltx", as_of_date="2026-11-13")
    assert isinstance(hist, dict)
    assert hist == {
        "ticker": "ELTX",
        "short_percent_of_float": 0.0,
        "free_float": 999_999_999.0,
        "is_historical": True,
    }

    monkeypatch.setenv("FMP_API_KEY", "test-fmp-key")

    def fake_get(url, timeout=10):
        if "stock-short-interest" in url:
            return MagicMock(json=lambda: [{"shortPercentOfFloat": 19.2}])
        if "shares_float" in url:
            return MagicMock(json=lambda: [{"freeFloat": 12_000_000.0}])
        return MagicMock(json=lambda: [])

    monkeypatch.setattr(insider_tools.requests, "get", fake_get)

    live = insider_tools.get_squeeze_metrics("eltx", as_of_date=None)
    assert isinstance(live, dict)
    assert live["ticker"] == "ELTX"
    assert live["short_percent_of_float"] == pytest.approx(19.2)
    assert live["free_float"] == pytest.approx(12_000_000.0)
    assert live["is_historical"] is False