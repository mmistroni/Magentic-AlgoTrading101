import asyncio
import json
import os
import re
from typing import Optional

from crawl4ai import (
    AsyncWebCrawler,
    BrowserConfig,
    CacheMode,
    CrawlerRunConfig,
    LLMConfig,
)
from crawl4ai.extraction_strategy import (
    JsonCssExtractionStrategy,
    LLMExtractionStrategy,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

RACERS_FILTERED_URL = (
    "https://www.fitness-superstore.co.uk/fitness-equipment/exercise-bikes/racers"
    "?tablet_holder=6838&cycle_type=6849&resistance_system=6851&price=333-670.01"
)


# --- 1. DATA MODELS ---
class PriceReport(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    description: str
    product_name: str = Field(default="Unknown Product", alias="name")
    current_price: float = Field(default=0.0, alias="price")
    availability: bool = Field(default=False)
    currency: str = "GBP"

    @field_validator("current_price", mode="before")
    @classmethod
    def clean_price(cls, v) -> float:
        if v is None or v == "NOT_FOUND":
            return 0.0
        if isinstance(v, (int, float)):
            return float(v)
        nums = re.findall(r"\d+\.\d+|\d+", str(v).replace(",", ""))
        return float(nums[0]) if nums else 0.0


class BikeItem(BaseModel):
    name: str
    price_gbp: Optional[float] = Field(default=None)
    was_price_gbp: Optional[float] = Field(default=None)
    in_stock: Optional[bool] = Field(default=None)


class BikeCatalog(BaseModel):
    bikes: list[BikeItem] = Field(default_factory=list)


# --- 2. SCRAPER FUNCTIONS ---
async def get_bike_price(crawler: AsyncWebCrawler) -> PriceReport:
    """Scrapes single-PDP Fitness Superstore bike price."""
    schema = {
        "name": "Bike",
        "baseSelector": "body",
        "fields": [
            {"name": "name", "selector": "h1.page-title", "type": "text"},
            {"name": "price", "selector": ".price-wrapper .price", "type": "text"},
        ],
    }
    result = await crawler.arun(
        url="https://www.fitness-superstore.co.uk/horizon-fitness-3-0sc-indoor-cycle.html",
        config=CrawlerRunConfig(extraction_strategy=JsonCssExtractionStrategy(schema)),
    )
    if result.success and result.extracted_content:
        data = json.loads(result.extracted_content)
        if data:
            return PriceReport(description="Bike", **data[0])
    return PriceReport(description="Bike", name="Error", price=0.0)


async def get_rayban_price(crawler: AsyncWebCrawler) -> PriceReport:
    """Uses stealth Crawl4AI settings to bypass 'Suspicious Activity' blocks."""
    schema = {
        "name": "Ray-Ban Meta",
        "baseSelector": "body",
        "fields": [
            {"name": "name", "selector": "h1", "type": "text"},
            {
                "name": "price",
                "selector": ".oop-variant-overview_price, .oop-price-container, [data-testid='price-container']",
                "type": "text",
            },
        ],
    }

    run_cfg = CrawlerRunConfig(
        extraction_strategy=JsonCssExtractionStrategy(schema),
        magic=True,
        cache_mode=CacheMode.BYPASS,
        delay_before_return_html=5.0,
        wait_for="css:h1",
    )

    url = "https://www.idealo.co.uk/compare/207822748/ray-ban-meta-wayfarer-gen-2-rw4012.html"
    result = await crawler.arun(url=url, config=run_cfg)

    if result.success and result.extracted_content:
        raw_data = json.loads(result.extracted_content)
        if raw_data and raw_data[0].get("price"):
            return PriceReport(description="Ray-Ban Meta Wayfarer Gen 2", **raw_data[0])

    return PriceReport(
        description="Ray-Ban Meta Wayfarer Gen 2 (Fallback)",
        product_name="Failed",
        current_price=0.0,
    )


async def get_filtered_bikes(
    crawler: AsyncWebCrawler,
    url: str = RACERS_FILTERED_URL,
    provider: Optional[str] = None,
) -> BikeCatalog:
    """Extracts multiple racer bikes from the filtered Fitness Superstore catalog."""
    llm_provider = provider or os.getenv("CRAWL4AI_LLM_PROVIDER", "gemini/gemini-3.5-flash")
    api_token = os.getenv("GEMINI_API_KEY")
    if not api_token:
        raise RuntimeError("GEMINI_API_KEY is not set in the environment.")

    llm_cfg = LLMConfig(provider=llm_provider, api_token=api_token)
    strategy = LLMExtractionStrategy(
        llm_config=llm_cfg,
        schema=BikeCatalog.model_json_schema(),
        extraction_type="schema",
        instruction=(
            "Extract every exercise bike / racer listing shown on this Fitness "
            "Superstore page with GBP prices. Ignore nav links, headers, and footers."
        ),
        input_format="fit_markdown",
        apply_chunking=True,
    )
    run_cfg = CrawlerRunConfig(
        extraction_strategy=strategy,
        magic=True,
        cache_mode=CacheMode.BYPASS,
        delay_before_return_html=3.0,
    )

    result = await crawler.arun(url=url, config=run_cfg)
    if not result.success or not result.extracted_content:
        return BikeCatalog()

    raw = json.loads(result.extracted_content)
    if isinstance(raw, list):
        bikes: list[BikeItem] = []
        for entry in raw:
            if isinstance(entry, dict):
                items = entry.get("bikes", [])
                bikes.extend(BikeItem.model_validate(item) for item in items)
        return BikeCatalog(bikes=bikes)
    if isinstance(raw, dict):
        return BikeCatalog.model_validate(raw)
    return BikeCatalog()


# --- 3. MAIN ---
async def main() -> None:
    browser_cfg = BrowserConfig(
        headless=True,
        enable_stealth=True,
        browser_type="chromium",
    )

    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        print("Running Strategic Scrape (Bike + Price Comparison)...")
        bike, glasses, catalog = await asyncio.gather(
            get_bike_price(crawler),
            get_rayban_price(crawler),
            get_filtered_bikes(crawler),
        )

        print("\n" + "=" * 50)
        print(f"Bike: {bike.description}: £{bike.current_price} ({bike.product_name})")
        print(f"Glasses: {glasses.description}: £{glasses.current_price} ({glasses.product_name})")
        print(f"Filtered Racers Found: {len(catalog.bikes)}")
        for item in catalog.bikes:
            print(f"  - {item.name}: £{item.price_gbp} (was £{item.was_price_gbp}, in_stock={item.in_stock})")
        print("=" * 50)


if __name__ == "__main__":
    asyncio.run(main())