import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _load_insider_script_module():
    here = Path(__file__).resolve().parent
    repo_root = (here / "../..").resolve()
    candidates = [
        repo_root / "biotech_catalyst" / "skills" / "insider_analyst" / "scripts" / "insider_tools.py",
        repo_root / "skills" / "insider_analyst" / "scripts" / "insider_tools.py",
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError(f"Could not find insider_tools.py in {[str(c) for c in candidates]}")

    spec = importlib.util.spec_from_file_location("insider_dict_script_tools", str(target))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load_insider_script_module()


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
        self.last_query = None
        self.last_job_config = None
        self.inserted_rows = []
        self.last_table = None

    def query(self, sql, job_config=None):
        self.last_query = sql
        self.last_job_config = job_config
        if self.query_error is not None:
            raise self.query_error
        return _FakeQueryJob(self.rows)

    def insert_rows_json(self, table_ref, rows):
        self.last_table = table_ref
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
def temp_sql_layout(tmp_path, monkeypatch):
    scripts_dir = tmp_path / "scripts"
    resources_dir = tmp_path / "resources"
    scripts_dir.mkdir()
    resources_dir.mkdir()

    sql_path = resources_dir / "insider_trades.sql"
    sql_path.write_text(
        """
        SELECT filing_date, owner_name, officer_title, shares, price
        FROM `datascience-projects.gcp_shareloader.form4_master`
        WHERE ticker = @tk
          AND filing_date BETWEEN DATE_SUB(@dt, INTERVAL @db DAY) AND @dt
        """.strip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "__file__", str(scripts_dir / "insider_tools.py"))
    return sql_path


def test_load_sql_query_reads_from_resources(temp_sql_layout):
    sql = mod.load_sql_query("insider_trades.sql")
    assert "form4_master" in sql
    assert "WHERE ticker = @tk" in sql


def test_get_bearish_insider_sales_returns_dict_and_filters_properly(temp_sql_layout):
    rows = [
        # Valid CEO sale: 10,000 * 30.0 = 300,000
        SimpleNamespace(
            filing_date=date(2026, 11, 1),
            owner_name="Alice Vance",
            officer_title="CEO",
            shares=10_000,
            price=30.0,
        ),
        # Valid Director sale (datetime timestamp): 8,000 * 35.0 = 280,000
        SimpleNamespace(
            filing_date=datetime(2026, 10, 15, 14, 30, tzinfo=timezone.utc),
            owner_name="Bob Mercer",
            officer_title="Board Director",
            shares=8_000,
            price=35.0,
        ),
        # Filtered out: below $250k threshold (100 * 10 = 1,000)
        SimpleNamespace(
            filing_date=date(2026, 11, 2),
            owner_name="Small Seller",
            officer_title="CFO",
            shares=100,
            price=10.0,
        ),
        # Filtered out: non-executive title
        SimpleNamespace(
            filing_date=date(2026, 11, 3),
            owner_name="Lab Tech",
            officer_title="VP RESEARCH",
            shares=50_000,
            price=20.0,
        ),
        # Filtered out: outside [cutoff_date, anchor_date] window
        SimpleNamespace(
            filing_date=date(2025, 1, 1),
            owner_name="Old Seller",
            officer_title="CEO",
            shares=50_000,
            price=20.0,
        ),
    ]
    bq = _FakeBQClient(rows=rows)

    result = mod.get_bearish_insider_sales(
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
    assert params == {"tk": "ELTX", "dt": "2026-11-13", "db": 180}


def test_get_bearish_insider_sales_handles_bq_exception_with_dict(temp_sql_layout):
    bq = _FakeBQClient(query_error=RuntimeError("BQ permission denied"))

    result = mod.get_bearish_insider_sales(
        ticker="INCY",
        as_of_date="2026-09-03",
        bq_client=bq,
    )

    assert isinstance(result, dict)
    assert result["ticker"] == "INCY"
    assert result["total_dollars_dumped"] == 0.0
    assert result["significant_sales"] == []
    assert "BQ permission denied" in result["error_message"]


def test_log_news_context_to_bigquery_returns_dict():
    bq = _FakeBQClient()

    empty_res = mod.log_news_context_to_bigquery("ELTX", "2026-11-13", [], bq_client=bq)
    assert empty_res == {"ticker": "ELTX", "inserted_count": 0, "errors": []}

    ok_res = mod.log_news_context_to_bigquery(
        "eltx",
        "2026-11-13",
        [{"title": "Trial paused"}],
        source_name="FMPNews",
        bq_client=bq,
    )
    assert ok_res["ticker"] == "ELTX"
    assert ok_res["inserted_count"] == 1
    assert ok_res["errors"] == []
    assert bq.last_table == mod.NEWS_TABLE_REF
    assert bq.inserted_rows[0]["headline"] == "Trial paused"


def test_get_fmp_news_returns_dict_and_logs_headlines(monkeypatch):
    bq = _FakeBQClient()
    monkeypatch.setattr(mod.bigquery, "Client", lambda project=None: bq)
    monkeypatch.setenv("FMP_API_KEY", "test-key")

    seen_calls = []

    def fake_get(url, timeout=10):
        seen_calls.append((url, timeout))
        return _FakeHttpResponse(
            status_code=200,
            payload=[
                {
                    "symbol": "ELTX",
                    "publishedDate": "2026-11-11 08:00:00",
                    "title": "ELTX announces clinical hold",
                },
                {
                    "symbol": "OTHER",
                    "publishedDate": "2026-11-11 09:00:00",
                    "title": "Unrelated news",
                },
            ],
        )

    monkeypatch.setattr(mod.requests, "get", fake_get)

    res = mod.get_fmp_news(ticker="eltx", as_of_date="2026-11-13")

    assert isinstance(res, dict)
    assert res["ticker"] == "ELTX"
    assert res["error_message"] is None
    assert res["articles"] == [
        {
            "date": "2026-11-11 08:00:00",
            "title": "ELTX announces clinical hold",
        }
    ]
    assert len(seen_calls) == 1
    assert seen_calls[0][1] == 10
    assert "symbols=ELTX&from=2026-11-06&to=2026-11-13" in seen_calls[0][0]
    assert len(bq.inserted_rows) == 1


def test_get_fmp_news_error_and_empty_cases_return_dict(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "test-key")
    monkeypatch.setattr(
        mod.requests,
        "get",
        lambda url, timeout=10: _FakeHttpResponse(status_code=429, text="Rate limit exceeded"),
    )
    rate_limited = mod.get_fmp_news("ELTX", as_of_date="2026-11-13")
    assert isinstance(rate_limited, dict)
    assert rate_limited["articles"] == []
    assert "HTTP 429" in rate_limited["error_message"]

    monkeypatch.setattr(
        mod.requests,
        "get",
        lambda url, timeout=10: _FakeHttpResponse(status_code=200, payload=[]),
    )
    no_news = mod.get_fmp_news("ELTX", as_of_date="2026-11-13")
    assert isinstance(no_news, dict)
    assert no_news["articles"] == []
    assert no_news["error_message"] == "No news found."


def test_get_squeeze_metrics_returns_dict(monkeypatch):
    historical = mod.get_squeeze_metrics("eltx", as_of_date="2026-11-13")
    assert isinstance(historical, dict)
    assert historical == {
        "ticker": "ELTX",
        "short_percent_of_float": 0.0,
        "free_float": 999_999_999.0,
        "is_historical": True,
    }

    monkeypatch.setenv("FMP_API_KEY", "test-key")

    def fake_get(url, timeout=10):
        if "stock-short-interest" in url:
            return MagicMock(json=lambda: [{"shortPercentOfFloat": 22.5}])
        if "shares_float" in url:
            return MagicMock(json=lambda: [{"freeFloat": 15_000_000.0}])
        return MagicMock