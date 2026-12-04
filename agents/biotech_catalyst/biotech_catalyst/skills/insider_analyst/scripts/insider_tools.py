import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import requests
from google.cloud import bigquery

PROJECT_ID = "datascience-projects"
DATASET_ID = "finviz_blacklist"
NEWS_TABLE_REF = f"{PROJECT_ID}.{DATASET_ID}.daily_news_context"
C_SUITE_ROLES = ("CEO", "CFO", "COO", "PRESIDENT")



def load_sql_query(filename: str = "insider_trades.sql") -> str:
    """Read a SQL query from ../resources/<filename> relative to this script."""
    current_dir = os.path.dirname(os.path.abspath(__file__))
    sql_path = os.path.normpath(os.path.join(current_dir, "..", "resources", filename))
    with open(sql_path, "r", encoding="utf-8") as f:
        return f.read()


def _normalize_date(as_of_date: str | None) -> str:
    """Normalize 'YYYY-MM-DD' or timestamp strings to 'YYYY-MM-DD'."""
    if not as_of_date:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")
    date_part = as_of_date.strip()[:10]
    datetime.strptime(date_part, "%Y-%m-%d")
    return date_part


def _matches_ticker(item: dict[str, Any], target_ticker: str) -> bool:
    """Match target_ticker against FMP 'tickers' (e.g. 'NYSE:CGAU') or 'symbol'."""
    sym = target_ticker.strip().upper()
    raw_tickers = item.get("tickers")
    if raw_tickers:
        for part in str(raw_tickers).split(","):
            cleaned = part.strip().upper()
            if not cleaned:
                continue
            bare = cleaned.split(":", 1)[-1].strip()
            if cleaned == sym or bare == sym:
                return True
    raw_symbol = str(item.get("symbol") or "").strip().upper()
    return raw_symbol == sym


def log_news_context_to_bigquery(
    ticker: str,
    evaluation_date: str,
    news_items: list[dict[str, Any]],
    source_name: str = "FMPNews",
    bq_client: bigquery.Client | None = None,
) -> dict[str, Any]:
    """Stream raw news headlines into BigQuery for auditability and return a summary dict."""
    sym = ticker.strip().upper()
    if not news_items:
        return {"ticker": sym, "inserted_count": 0, "errors": []}

    rows_to_insert: list[dict[str, Any]] = []
    timestamp_now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f UTC")

    for item in news_items:
        headline_text = item.get("headline") or item.get("title") or item.get("text")
        if not headline_text:
            continue
        rows_to_insert.append(
            {
                "evaluation_date": evaluation_date,
                "ticker": sym,
                "source": source_name,
                "headline": str(headline_text).strip(),
                "fetched_at": timestamp_now,
            }
        )

    if not rows_to_insert:
        return {"ticker": sym, "inserted_count": 0, "errors": []}

    try:
        client = bq_client or bigquery.Client(project=PROJECT_ID)
        errors = client.insert_rows_json(NEWS_TABLE_REF, rows_to_insert)
        return {
            "ticker": sym,
            "inserted_count": len(rows_to_insert) if not errors else 0,
            "errors": list(errors or []),
        }
    except Exception as exc:
        logging.error("log_news_context_to_bigquery error for %s: %s", sym, exc)
        return {"ticker": sym, "inserted_count": 0, "errors": [str(exc)]}


def get_fmp_news(
    ticker: str,
    as_of_date: str = "",
    days_back: int = 7,
    bq_client: bigquery.Client | None = None,
) -> dict[str, Any]:
    """Fetch news headlines from FMP, log them to BigQuery, and return a plain dict."""
    sym = ticker.strip().upper()
    api_key = os.environ.get("FMP_API_KEY", "").strip()

    if as_of_date:
        try:
            end_dt = datetime.strptime(_normalize_date(as_of_date), "%Y-%m-%d")
            from_str = (end_dt - timedelta(days=days_back)).strftime("%Y-%m-%d")
            to_str = end_dt.strftime("%Y-%m-%d")
            url = (
                f"https://financialmodelingprep.com/stable/news/stock"
                f"?symbols={sym}&from={from_str}&to={to_str}"
                f"&page=0&limit=50&apikey={api_key}"
            )
        except Exception:
            safe_date = as_of_date.strip()[:10]
            url = (
                f"https://financialmodelingprep.com/stable/news/stock"
                f"?symbols={sym}&from={safe_date}&to={safe_date}"
                f"&page=0&limit=50&apikey={api_key}"
            )
    else:
        url = (
            f"https://financialmodelingprep.com/stable/news/stock-latest"
            f"?page=0&limit=50&apikey={api_key}"
        )

    try:
        response = requests.get(url, timeout=10)
        if response.status_code != 200:
            return {
                "ticker": sym,
                "articles": [],
                "error_message": f"HTTP {response.status_code}: {response.text[:100]}",
            }

        data = response.json() or []
        if not isinstance(data, list):
            return {
                "ticker": sym,
                "articles": [],
                "error_message": f"Unexpected FMP response type: {type(data).__name__}",
            }

        articles: list[dict[str, str]] = []
        for item in data:
            if isinstance(item, dict) and _matches_ticker(item, sym):
                title = str(item.get("title") or "").strip()
                if title:
                    pub_date = str(item.get("date") or item.get("publishedDate") or "").strip()
                    articles.append(
                        {
                            "date": pub_date,
                            "title": title,
                        }
                    )

        trimmed = articles[:10]
        if not trimmed:
            return {
                "ticker": sym,
                "articles": [],
                "error_message": "No news found.",
            }

        log_news_context_to_bigquery(
            ticker=sym,
            evaluation_date=as_of_date[:10] if as_of_date else datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            news_items=trimmed,
            bq_client=bq_client,
        )
        return {
            "ticker": sym,
            "articles": trimmed,
            "error_message": None,
        }
    except Exception as exc:
        logging.error("get_fmp_news error for %s: %s", sym, exc)
        return {
            "ticker": sym,
            "articles": [],
            "error_message": str(exc),
        }


def get_bearish_insider_sales(
    ticker: str,
    days_back: int = 180,
    min_value: float = 250_000.0,
    as_of_date: str | None = None,
    bq_client: bigquery.Client | None = None,
) -> dict[str, Any]:
    """Query BigQuery form4_master and return a plain dictionary of qualifying insider sales."""
    sym = ticker.strip().upper()
    anchor_str = _normalize_date(as_of_date)
    anchor_date = datetime.strptime(anchor_str, "%Y-%m-%d").date()
    cutoff_date = anchor_date - timedelta(days=days_back)

    try:
        raw_query = load_sql_query()
        client = bq_client or bigquery.Client(project=PROJECT_ID)
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("tk", "STRING", sym),
                bigquery.ScalarQueryParameter("dt", "DATE", anchor_str),
                bigquery.ScalarQueryParameter("db", "INT64", days_back),
            ]
        )
        records = list(client.query(raw_query, job_config=job_config).result())
    except Exception as exc:
        logging.error("get_bearish_insider_sales error for %s: %s", sym, exc)
        return {
            "ticker": sym,
            "total_dollars_dumped": 0.0,
            "significant_sales": [],
            "error_message": str(exc),
        }

    total = 0.0
    significant_sales: list[dict[str, Any]] = []

    for row in records:
        filing_date = row.filing_date if hasattr(row, "filing_date") else row["filing_date"]
        owner_name = (row.owner_name if hasattr(row, "owner_name") else row["owner_name"]) or ""
        officer_title = (
            (row.officer_title if hasattr(row, "officer_title") else row["officer_title"]) or ""
        ).upper()
        shares = float((row.shares if hasattr(row, "shares") else row["shares"]) or 0)
        price = float((row.price if hasattr(row, "price") else row["price"]) or 0)

        if isinstance(filing_date, datetime):
            filing_date = filing_date.date()
        elif isinstance(filing_date, str):
            filing_date = datetime.strptime(filing_date[:10], "%Y-%m-%d").date()

        if filing_date is None or not (cutoff_date <= filing_date <= anchor_date):
            continue

        value = shares * price
        if value < min_value:
            continue

        if not any(role in officer_title for role in KEY_ROLES):
            continue

        total += value
        significant_sales.append(
            {
                "date": filing_date.isoformat(),
                "name": str(owner_name),
                "title": officer_title,
                "value_sold": round(value, 2),
            }
        )

    return {
        "ticker": sym,
        "total_dollars_dumped": round(total, 2),
        "significant_sales": significant_sales,
        "error_message": None,
    }


def _extract_row_field(row: Any, field: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(field, default)
    if hasattr(row, field):
        return getattr(row, field)
    try:
        return row[field]
    except (KeyError, TypeError, IndexError):
        return default


def _coerce_date(raw_date: Any) -> Any:
    if raw_date is None:
        return None
    if isinstance(raw_date, datetime):
        return raw_date.date()
    from datetime import date as date_cls

    if isinstance(raw_date, date_cls):
        return raw_date
    if isinstance(raw_date, str):
        text = raw_date.strip()[:10]
        if not text:
            return None
        try:
            return datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def get_bearish_insider_sales(
    ticker: str,
    days_back: int = 180,
    min_value: float = 250_000.0,
    as_of_date: str | None = None,
    bq_client: bigquery.Client | None = None,
) -> dict[str, Any]:
    """Query BigQuery form4_master and return qualifying sales plus timing and cluster metrics."""
    sym = ticker.strip().upper()
    anchor_str = _normalize_date(as_of_date)
    anchor_date = datetime.strptime(anchor_str, "%Y-%m-%d").date()
    cutoff_date = anchor_date - timedelta(days=days_back)

    try:
        raw_query = load_sql_query()
        client = bq_client or bigquery.Client(project=PROJECT_ID)
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("tk", "STRING", sym),
                bigquery.ScalarQueryParameter("dt", "DATE", anchor_str),
                bigquery.ScalarQueryParameter("db", "INT64", days_back),
            ]
        )
        records = list(client.query(raw_query, job_config=job_config).result())
    except Exception as exc:
        logging.error("get_bearish_insider_sales error for %s: %s", sym, exc)
        return {
            "ticker": sym,
            "total_dollars_dumped": 0.0,
            "sale_count": 0,
            "unique_insiders_selling": 0,
            "c_suite_sales_count": 0,
            "latest_sale_date": None,
            "days_since_last_sale": None,
            "significant_sales": [],
            "error_message": str(exc),
        }

    total = 0.0
    c_suite_sales_count = 0
    unique_insiders: set[str] = set()
    latest_sale_dt = None
    significant_sales: list[dict[str, Any]] = []

    for row in records:
        filing_date = _coerce_date(_extract_row_field(row, "filing_date"))
        if filing_date is None or not (cutoff_date <= filing_date <= anchor_date):
            continue

        raw_name = _extract_row_field(row, "owner_name", "")
        owner_name = " ".join(str(raw_name or "").split())

        raw_title = _extract_row_field(row, "officer_title", "")
        officer_title = " ".join(str(raw_title or "").upper().split())

        shares = float(_extract_row_field(row, "shares", 0.0) or 0.0)
        price = float(_extract_row_field(row, "price", 0.0) or 0.0)
        value = shares * price
        if value < min_value:
            continue

        if not any(role in officer_title for role in KEY_ROLES):
            continue

        total += value
        if owner_name:
            unique_insiders.add(owner_name.upper())
        if any(role in officer_title for role in C_SUITE_ROLES):
            c_suite_sales_count += 1
        if latest_sale_dt is None or filing_date > latest_sale_dt:
            latest_sale_dt = filing_date

        significant_sales.append(
            {
                "date": filing_date.isoformat(),
                "name": owner_name,
                "title": officer_title,
                "value_sold": round(value, 2),
            }
        )

    days_since_last_sale = (
        (anchor_date - latest_sale_dt).days if latest_sale_dt is not None else None
    )

    return {
        "ticker": sym,
        "total_dollars_dumped": round(total, 2),
        "sale_count": len(significant_sales),
        "unique_insiders_selling": len(unique_insiders),
        "c_suite_sales_count": c_suite_sales_count,
        "latest_sale_date": latest_sale_dt.isoformat() if latest_sale_dt is not None else None,
        "days_since_last_sale": days_since_last_sale,
        "significant_sales": significant_sales,
        "error_message": None,
    }