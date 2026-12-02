# short_selling_agent/tools.py

import os
import logging
import requests
from datetime import datetime, timedelta
from typing import List, Dict, Any
from google.cloud import bigquery

# Configure destination from environment variables or defaults
PROJECT_ID = "datascience-projects"
DATASET_ID = "finviz_blacklist"
NEWS_TABLE_REF = f"{PROJECT_ID}.{DATASET_ID}.daily_news_context"

from .schemas import (
    BiggestLosersReport,
    MarketLoser,
    StockNewsReport,
    NewsArticle,
    InsiderTradingReport,
    InsiderTrade,
)


def log_news_context_to_bigquery(ticker: str, evaluation_date: str, news_items: List[Dict[str, Any]], 
                                 source_name: str = "FMPNews"):
    """
    Utility function to instantly stream raw text evidence into BigQuery.
    Inject this directly at the bottom of your news fetching tools!
    """
    if not news_items:
        print(f"⚠️ [TOOL AUDIT] No news articles fetched for {ticker}. Skipping BigQuery logging.")
        return

    try:
        bq_client = bigquery.Client(project=PROJECT_ID)
        rows_to_insert = []
        
        # Capture the exact network transaction time
        timestamp_now = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f UTC')

        for item in news_items:
            # Gracefully extract headline text regardless of dictionary shape
            headline_text = item.get("headline") or item.get("title") or item.get("text")
            
            if not headline_text:
                continue
                
            rows_to_insert.append({
                "evaluation_date": evaluation_date,
                "ticker": ticker.upper(),
                "source": source_name,
                "headline": str(headline_text).strip(),
                "fetched_at": timestamp_now
            })

        if rows_to_insert:
            print(f"📤 [TOOL AUDIT] Streaming {len(rows_to_insert)} raw news evidence rows to BigQuery for {ticker}...")
            errors = bq_client.insert_rows_json(NEWS_TABLE_REF, rows_to_insert)
            if errors:
                print(f"❌ [TOOL AUDIT] BigQuery context logging errors occurred: {errors}")
            else:
                print(f"🎉 [TOOL AUDIT] Traceability verification successfully stored for {ticker}.")
    except Exception as e:
        print(f"💥 [TOOL AUDIT] Exception during BigQuery logging: {str(e)}")

def get_fmp_news(
    ticker: str,
    as_of_date: str = ''
) -> StockNewsReport:
    """
    Fetches historical or live institutional news headlines and catalysts for an equity ticker.

    AGENT INSTRUCTIONS:
    • Calls the FMP Stock News Archive API endpoint:
        https://financialmodelingprep.com/stable/news/stock
      using the required 'symbols' parameter to unlock historical lookups.
    • Historical Scoping Mode (as_of_date is provided): Dynamically builds a trailing 7-day 
      window (&from=as_of_date-7&to=as_of_date) to ensure early-week or weekend catalysts are captured.
    • Live Scoping Mode (as_of_date is ''): Falls back to global real-time streams via /news/stock-latest.
    • Outputs a truncated collection mapping up to 10 strict NewsArticle schemas.

    Args:
        ticker (str): Capitalized market asset symbol string (e.g., 'LNZA', 'CTEV').
        as_of_date (str, optional): Target observation baseline formatted as 'YYYY-MM-DD'. 
            Defaults to an empty string '' for real-time streaming lookups.

    Returns:
        StockNewsReport: Data payload containment object tracking filtered NewsArticle records.
            Supplies an explicit error_message string if empty or if an error occurs.
    """
    api_key = os.environ.get("FMP_API_KEY", "")
    
    # 1. Trailing range logic utilizing the proper archive path and 'symbols' parameter
    if as_of_date:
        try:
            end_dt = datetime.strptime(as_of_date, "%Y-%m-%d")
            # 🛠️ STRATEGY UPDATE: Expanded lookback window to a full 7 days
            start_dt = end_dt - timedelta(days=7)
            from_str = start_dt.strftime("%Y-%m-%d")
            
            url = (
                f"https://financialmodelingprep.com/stable/news/stock"
                f"?symbols={ticker.upper()}&from={from_str}&to={as_of_date}"
                f"&page=0&limit=50&apikey={api_key}"
            )
        except Exception:
            url = (
                f"https://financialmodelingprep.com/stable/news/stock"
                f"?symbols={ticker.upper()}&from={as_of_date}&to={as_of_date}"
                f"&page=0&limit=50&apikey={api_key}"
            )
    else:
        # Fall back to live streaming if no date is specified
        url = (
            f"https://financialmodelingprep.com/stable/news/stock-latest"
            f"?page=0&limit=50&apikey={api_key}"
        )

    print(f"🚀 [DEBUG URL] get_fmp_news executing network fetch via:\n{url}")

    try:
        response = requests.get(url, timeout=10)
        
        # Guard against bad HTTP responses completely
        if response.status_code != 200:
            error_msg = f"HTTP {response.status_code}: {response.text[:100]}"
            return StockNewsReport(ticker=ticker, articles=[], error_message=error_msg)
            
        data = response.json() or []
        
        # Guard against non-list structures (error dict responses from FMP)
        if not isinstance(data, list):
            return StockNewsReport(
                ticker=ticker, 
                articles=[], 
                error_message=f"FMP endpoint returned unexpected response layout: {str(data)[:100]}"
            )

        # Type-safe parsing loop to extract the records cleanly
        articles = []
        for item in data:
            if isinstance(item, dict):
                # Double check that the article matches our target ticker
                item_symbol = item.get("symbol") or ""
                if item_symbol.upper() == ticker.upper():
                    articles.append(
                        NewsArticle(
                            date=str(item.get("publishedDate") or ""),
                            title=str(item.get("title") or "")
                        )
                    )

        if not articles:
            return StockNewsReport(
                ticker=ticker, articles=[], error_message="No news found."
            )
            
        # Return up to 10 matching news items
        print(f"🚀 [DEBUG URL] Storing news {len(articles[:10])} in Big query table")
        log_news_context_to_bigquery(ticker, as_of_date or datetime.utcnow().strftime("%Y-%m-%d"), [a.model_dump() for a in articles[:10]])
        return StockNewsReport(ticker=ticker, articles=articles[:10])
        
    except Exception as e:
        logging.error(f"get_fmp_news error: {e}")
        return StockNewsReport(ticker=ticker, articles=[], error_message=str(e))


# -----------------------------------------------------------------------------
def get_bearish_insider_sales(
    ticker: str,
    days_back: int = 180,
    min_value: int = 250_000,
    as_of_date: str | None = None
) -> InsiderTradingReport:
    """
    Fetch insider S-Sales for management.

    AGENT INSTRUCTIONS:
    • Live (as_of_date=None): calls FMP /api/v4/insider-trading.
    • Historical (as_of_date set): queries BQ table `form4_master` for
      filing_date in [as_of_date - days_back, as_of_date], transaction_side='S'.

    Filters (both):
      – transactionType == 'S-Sale'
      – shares*price >= min_value
      – officer_title contains CEO|CFO|COO|PRESIDENT|DIRECTOR

    Returns an InsiderTradingReport.
    """
    if as_of_date:
        client = bigquery.Client(project="datascience-projects")
        sql = """
          SELECT filing_date,
                 owner_name,
                 officer_title,
                 transaction_side,
                 shares,
                 price
          FROM `datascience-projects.gcp_shareloader.form4_master`
          WHERE ticker = @tk
            AND filing_date BETWEEN
                DATE_SUB(@dt, INTERVAL @db DAY) AND @dt
            AND transaction_side = 'S'
        """
        job = client.query(
            sql,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter("tk","STRING",ticker),
                    bigquery.ScalarQueryParameter("dt","DATE",as_of_date),
                    bigquery.ScalarQueryParameter("db","INT64",days_back),
                ]
            ),
        )
        records = list(job.result())
    else:
        api_key = os.environ.get("FMP_API_KEY", "")
        url = (
            f"https://financialmodelingprep.com/api/v4/insider-trading"
            f"?symbol={ticker}&apikey={api_key}"
        )
        try:
            records = requests.get(url).json() or []
        except Exception as e:
            logging.error(f"get_bearish_insider_sales error: {e}")
            return InsiderTradingReport(
                ticker=ticker,
                total_dollars_dumped=0.0,
                significant_sales=[],
                error_message=str(e)
            )

    cutoff = (
        datetime.fromisoformat(as_of_date) if as_of_date else datetime.now()
    ) - timedelta(days=days_back)

    total = 0.0
    sig: list[InsiderTrade] = []
    roles = {"CEO","CFO","COO","PRESIDENT","DIRECTOR"}

    for tr in records:
        # LIVE API dict path
        if isinstance(tr, dict) and "transactionDate" in tr:
            # Only consider S-Sale transactions
            if tr.get("transactionType") != "S-Sale":
                continue

            dt_str = tr.get("transactionDate","")[:10]
            date   = datetime.strptime(dt_str, "%Y-%m-%d").date()
            name   = tr.get("reportingName","")
            title  = str(tr.get("typeOfOwner","")).upper()
            shares = float(tr.get("securitiesTransacted",0) or 0)
            price  = float(tr.get("price",0) or 0)

        else:
            # HISTORICAL BQ row path uses transaction_side='S' in SQL
            date   = tr.filing_date if hasattr(tr, "filing_date") else tr["filing_date"]
            name   = tr.owner_name    if hasattr(tr, "owner_name")   else tr["owner_name"]
            title  = (tr.officer_title or "").upper()             if hasattr(tr, "officer_title") else str(tr["officer_title"]).upper()
            shares = float(tr.shares or 0)                        if hasattr(tr, "shares")       else float(tr["shares"] or 0)
            price  = float(tr.price or 0)                         if hasattr(tr, "price")        else float(tr["price"] or 0)

            # Convert to date if it was a datetime
            if isinstance(date, datetime):
                date = date.date()

        # Skip out-of-window trades
        if date < cutoff.date():
            continue

        value = shares * price
        if value < min_value:
            continue

        if not any(r in title for r in roles):
            continue

        total += value
        sig.append(
            InsiderTrade(
                date=date.isoformat(),
                name=name,
                title=title,
                value_sold=value
            )
        )

    return InsiderTradingReport(
        ticker=ticker,
        total_dollars_dumped=round(total,2),
        significant_sales=sig
    )



# -----------------------------------------------------------------------------
def get_squeeze_metrics(
    ticker: str,
    as_of_date: str | None = None
) -> tuple[float, float]:
    """
    Fetch short interest % and free float.

    AGENT INSTRUCTIONS:
    • Live only (as_of_date=None): calls FMP endpoints.
    • Historical: returns zeros since no historical endpoint.

    Returns: (short_percent_of_float, free_float)
    """
    if as_of_date:
        return 0.0, 0.0

    short_pct  = 0.0
    free_float = 999999999.0
    api_key    = os.environ.get("FMP_API_KEY", "")

    try:
        si = requests.get(
            f"https://financialmodelingprep.com/api/v4/stock-short-interest"
            f"?symbol={ticker}&apikey={api_key}"
        ).json() or []
        if si and isinstance(si, list):
            raw = si[0].get("shortPercentOfFloat")
            short_pct = float(raw) if raw is not None else 0.0

        ff = requests.get(
            f"https://financialmodelingprep.com/api/v4/shares_float"
            f"?symbol={ticker}&apikey={api_key}"
        ).json() or []
        if ff and isinstance(ff, list):
            raw = ff[0].get("freeFloat")
            free_float = float(raw) if raw is not None else free_float

    except Exception as e:
        logging.warning(f"get_squeeze_metrics error: {e}")

    return short_pct, free_float


