from datetime import date, timedelta
from types import SimpleNamespace
import pytest
import requests
import importlib.util
from pathlib import Path

from biotech_catalyst.skills.insideranalyst.scripts.insider_tools import (
    get_bearish_insider_sales,
    get_fmp_news,
    load_sql_query,
)


class _FakeQueryJob:
    def __init__(self, rows):
        self._rows = rows

    def result(self):
        return self._rows


class _FakeBigQueryClient:
    def __init__(self, rows=None, error: Exception | None = None):
        self.rows = rows or []
        self.error = error
        self.last_sql = None
        self.last_job_config = None
        self.inserted_rows = []
        self.insert_table = None

    def query(self, sql, job_config=None):
        self.last_sql = sql
        self.last_job_config = job_config
        if self.error is not None:
            raise self.error
        return _FakeQueryJob(self.rows)

    def insert_rows_json(self, table_ref, rows):
        self.insert_table = table_ref
        self.inserted_rows.extend(rows)
        return []


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


@pytest.fixture
def sql_resource_dir(tmp_path, monkeypatch):
    scripts_dir = tmp_path / "scripts"
    resources_dir = tmp_path / "resources"
    scripts_dir.mkdir()
    resources_dir.mkdir()

    sql_file = resources_dir / "insider_trades.sql"
    sql_file.write_text(
        """
        SELECT
            filing_date,
            owner_name,
            officer_title,
            transaction_side,
            shares,
            price
        FROM `datascience-projects.gcp_shareloader.form4_master`
        WHERE ticker = @tk
          AND filing_date BETWEEN DATE_SUB(@dt, INTERVAL @db DAY) AND @dt
          AND transaction_side = 'S'
        """.strip(),
        encoding="utf-8",
    )

    fake_tools_file = scripts_dir / "tools.py"
    monkeypatch.setattr(tools_mod, "__file__", str(fake_tools_file))
    return resources_dir


def test_load_sql_query_reads_relative_resources(sql_resource_dir):
    sql = load_sql_query()
    assert "FROM `datascience-projects.gcp_shareloader.form4_master`" in sql
    assert "WHERE ticker = @tk" in sql


def test_get_bearish_insider_sales_filters_roles_value_and_window(sql_resource_dir):
    as_of = "2026-06-15"
    in_window_date = date(2026, 4, 1)
    old_date = date(2025, 10, 1)

    rows = [
        # Qualifying CEO sale: 20,000 * 15.0 = 300,000 >= 250,000
        SimpleNamespace(
            filing_date=in_window_date,
            owner_name="Jane Doe",
            officer_title="Chief Executive Officer",
            transaction_side="S",
            shares=20_000,
            price=15.0,
        ),
        # Below min_value: 10,000 * 10.0 = 100,000 < 250,000
        SimpleNamespace(
            filing_date=in_window_date,
            owner_name="John Smith",
            officer_title="CFO",
            transaction_side="S",
            shares=10_000,
            price=10.0,
        ),
        # Non-executive role: 50,000 * 10.0 = 500,000 but title is "CONSULTANT"
        SimpleNamespace(
            filing_date=in_window_date,
            owner_name="Bob Lee",
            officer_title="CONSULTANT",
            transaction_side="S",
            shares=50_000,
            price=10.0,
        ),
        # Outside 180-day window
        SimpleNamespace(
            filing_date=old_date,
            owner_name="Old Seller",
            officer_title="PRESIDENT",
            transaction_side="S",
            shares=40_000,
            price=10.0,
        ),
    ]
    fake_bq = _FakeBigQueryClient(rows=rows)

    report = get_bearish_insider_sales(
        ticker=" bctx ",
        days_back=180,
        min_value=250_000,
        as_of_date=as_of,
        bq_client=fake_bq,
    )

    assert report.error_message is None
    assert report.ticker == "BCTX"
    assert report.total_dollars_dumped == 300_000.0
    assert len(report.significant_sales) == 1
    assert report.significant_sales[0].name == "Jane Doe"
    assert report.significant_sales[0].date == "2026-04-01"
    assert report.significant_sales[0].value_sold == 300_000.0

    params = {p.name: p.value for p in fake_bq.last_job_config.query_parameters}
    assert params == {"tk": "BCTX", "dt": "2026-06-15", "db": 180}


def test_get_bearish_insider_sales_handles_bq_error(sql_resource_dir):
    fake_bq = _FakeBigQueryClient(error=RuntimeError("BQ permission denied"))

    report = get_bearish_insider_sales(
        ticker="BCTX",
        as_of_date="2026-06-15",
        bq_client=fake_bq,
    )

    assert report.ticker == "BCTX"
    assert report.total_dollars_dumped == 0.0
    assert report.significant_sales == []
    assert "BQ permission denied" in (report.error_message or "")


def test_get_fmp_news_filters_ticker_and_logs_to_bigquery(monkeypatch):
    fake_bq = _FakeBigQueryClient()
    monkeypatch.setattr(tools_mod.bigquery, "Client", lambda project=None: fake_bq)
    monkeypatch.setenv("FMP_API_KEY", "test-key")

    payload = [
        {
            "symbol": "BCTX",
            "publishedDate": "2026-06-10 14:00:00",
            "title": "Company announces clinical trial update",
        },
        {
            "symbol": "OTHER",
            "publishedDate": "2026-06-10 15:00:00",
            "title": "Unrelated ticker news",
        },
    ]
    captured_urls = []

    def fake_get(url, timeout=10):
        captured_urls.append(url)
        return _FakeResponse(status_code=200, payload=payload)

    monkeypatch.setattr(requests, "get", fake_get)

    report = get_fmp_news(ticker="BCTX", as_of_date="2026-06-12")

    assert report.error_message is None
    assert report.ticker == "BCTX"
    assert len(report.articles) == 1
    assert report.articles[0].title == "Company announces clinical trial update"
    assert "symbols=BCTX&from=2026-06-05&to=2026-06-12" in captured_urls[0]
    assert fake_bq.insert_table == tools_mod.NEWS_TABLE_REF
    assert len(fake_bq.inserted_rows) == 1
    assert fake_bq.inserted_rows[0]["ticker"] == "BCTX"


def test_get_fmp_news_handles_http_error(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda url, timeout=10: _FakeResponse(status_code=429, text="Rate limit"))

    report = get_fmp_news(ticker="BCTX", as_of_date="2026-06-12")

    assert report.articles == []
    assert "HTTP 429" in (report.error_message or "")