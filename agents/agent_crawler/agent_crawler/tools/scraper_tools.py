import json
import os
from typing import Any, Optional

from crawl4ai import AsyncWebCrawler, BrowserConfig
from google.cloud import bigquery, storage

from agent_crawler.scraper import RACERS_FILTERED_URL, get_filtered_bikes


def _load_json_blob(bucket_name: str, blob_name: str) -> dict[str, Any]:
    client = storage.Client()
    blob = client.bucket(bucket_name).blob(blob_name)
    if not blob.exists():
        return {}
    return json.loads(blob.download_as_text())


def _save_json_blob(bucket_name: str, blob_name: str, payload: dict[str, Any]) -> None:
    client = storage.Client()
    blob = client.bucket(bucket_name).blob(blob_name)
    blob.upload_from_string(json.dumps(payload), content_type="application/json")


# --- 1. PERSISTENCE TOOLS ---
def check_price_history(product_name: str, current_price: float) -> dict[str, Any]:
    """Compares current_price against historical GCS data and updates price_history.json."""
    bucket_name = os.getenv("GCS_BUCKET_NAME", "mm_dataflow_bucket")
    blob_name = "price_history.json"

    try:
        history = _load_json_blob(bucket_name, blob_name)
    except Exception as exc:
        return {"trend": "Error loading history", "previous_price": None, "status": f"error: {exc}"}

    prev_data = history.get(product_name, {})
    old_price = prev_data.get("price")

    if old_price is None:
        trend_msg = "First check - New item added to tracking."
    elif current_price < old_price:
        trend_msg = f"PRICE DROP! (Previously £{old_price})"
    elif current_price > old_price:
        trend_msg = f"Price increased (Previously £{old_price})"
    else:
        trend_msg = "Price is stable since last week."

    history[product_name] = {"price": current_price}
    _save_json_blob(bucket_name, blob_name, history)

    return {
        "trend": trend_msg,
        "previous_price": old_price,
        "status": "success",
    }


async def track_and_log_price(
    product_name: str,
    current_price: float,
    retailer: str,
) -> dict[str, Any]:
    """Compares weekly GCS history, logs to BigQuery, and updates weekly_history.json."""
    bucket_name = os.getenv("GCS_BUCKET_NAME", "mm_dataflow_bucket")
    blob_name = "weekly_history.json"

    history = _load_json_blob(bucket_name, blob_name)
    last_week = history.get(product_name, {})
    prev_price: Optional[float] = last_week.get("price")

    if prev_price is not None:
        diff = round(current_price - prev_price, 2)
        if current_price < prev_price:
            trend = "DROPPED"
        elif current_price > prev_price:
            trend = "INCREASED"
        else:
            trend = "Stable"
    else:
        diff = 0.0
        trend = "New"

    table_id = os.getenv("BQ_TABLE_ID", "datascience-projects.gcp_shareloader.price_history")
    bq_client = bigquery.Client()
    row = [
        {
            "product_name": product_name,
            "current_price": current_price,
            "previous_price": prev_price,
            "price_diff": diff,
            "trend_status": trend,
            "retailer": retailer,
        }
    ]
    errors = bq_client.insert_rows_json(table_id, row)

    history[product_name] = {"price": current_price}
    _save_json_blob(bucket_name, blob_name, history)

    return {
        "trend": trend,
        "difference": diff,
        "last_week": prev_price,
        "bq_status": "ok" if not errors else f"partial_error: {errors}",
    }


async def scrape_filtered_racers_catalog(url: str = RACERS_FILTERED_URL) -> dict[str, Any]:
    """Crawls the filtered Fitness Superstore racers URL and returns structured bike listings."""
    browser_cfg = BrowserConfig(headless=True, enable_stealth=True, browser_type="chromium")
    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        catalog = await get_filtered_bikes(crawler, url=url)
    return catalog.model_dump()