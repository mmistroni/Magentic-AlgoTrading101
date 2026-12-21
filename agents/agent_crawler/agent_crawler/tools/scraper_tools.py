import json
import os
from typing import Any, Optional

from google.cloud import bigquery, storage

DEFAULT_RACERS_FILTERED_URL = (
    "https://www.fitness-superstore.co.uk/fitness-equipment/exercise-bikes/racers"
    "?tablet_holder=6838&cycle_type=6849&resistance_system=6851&price=333-670.01"
)


def _get_blob(bucket_name: str, blob_name: str):
    client = storage.Client()
    return client.bucket(bucket_name).blob(blob_name)


def _load_json_blob(bucket_name: str, blob_name: str) -> dict[str, Any]:
    blob = _get_blob(bucket_name, blob_name)
    if not blob.exists():
        return {}
    raw = blob.download_as_text()
    return json.loads(raw) if raw else {}


def _save_json_blob(bucket_name: str, blob_name: str, payload: dict[str, Any]) -> None:
    blob = _get_blob(bucket_name, blob_name)
    blob.upload_from_string(json.dumps(payload), content_type="application/json")


# --- 1. PERSISTENCE TOOLS ---
def check_price_history(product_name: str, current_price: float) -> dict[str, Any]:
    """Compares current_price against historical GCS data and updates price_history.json."""
    bucket_name = os.getenv("GCS_BUCKET_NAME", "mm_dataflow_bucket")
    blob_name = "price_history.json"

    try:
        history = _load_json_blob(bucket_name, blob_name)
    except Exception as exc:
        return {
            "trend": "Error loading history",
            "previous_price": None,
            "status": f"error: {exc}",
        }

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
    try:
        _save_json_blob(bucket_name, blob_name, history)
    except Exception as exc:
        return {
            "trend": trend_msg,
            "previous_price": old_price,
            "status": f"error saving history: {exc}",
        }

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
        diff = round(float(current_price) - float(prev_price), 2)
        if current_price < prev_price:
            trend = "DROPPED"
        elif current_price > prev_price:
            trend = "INCREASED"
        else:
            trend = "Stable"
    else:
        diff = 0.0
        trend = "New"

    table_id = os.getenv(
        "BQ_TABLE_ID", "datascience-projects.gcp_shareloader.price_history"
    )
    bq_client = bigquery.Client()
    row = [
        {
            "product_name": product_name,
            "current_price": float(current_price),
            "previous_price": prev_price,
            "price_diff": diff,
            "trend_status": trend,
            "retailer": retailer,
        }
    ]
    errors = bq_client.insert_rows_json(table_id, row)

    history[product_name] = {"price": float(current_price)}
    _save_json_blob(bucket_name, blob_name, history)

    return {
        "trend": trend,
        "difference": diff,
        "last_week": prev_price,
        "bq_status": "ok" if not errors else f"partial_error: {errors}",
    }


# --- 2. OPTIONAL CRAWL4AI CATALOG TOOL (LAZY IMPORT) ---
async def scrape_filtered_racers_catalog(
    url: str = DEFAULT_RACERS_FILTERED_URL,
) -> dict[str, Any]:
    """Crawls the filtered racers catalog if crawl4ai is installed; otherwise degrades safely."""
    try:
        from crawl4ai import AsyncWebCrawler, BrowserConfig
        from agent_crawler.scraper import get_filtered_bikes
    except ImportError as exc:
        return {
            "bikes": [],
            "status": "unavailable",
            "reason": f"crawl4ai not installed in runtime: {exc}",
        }

    browser_cfg = BrowserConfig(
        headless=True,
        enable_stealth=True,
        browser_type="chromium",
    )
    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        catalog = await get_filtered_bikes(crawler, url=url)
    return {
        "status": "ok",
        "bikes": catalog.model_dump().get("bikes", []),
    }