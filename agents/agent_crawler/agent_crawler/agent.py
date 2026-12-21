import os

from google.adk.agents import Agent
from google.adk.tools import FunctionTool, google_search
from google.adk.tools.agent_tool import AgentTool

from agent_crawler.prompts import RESEARCHER_INSTRUCTION, ROOT_AGENT_INSTRUCTION
from agent_crawler.tools.scraper_tools import (
    scrape_filtered_racers_catalog,
    track_and_log_price,
)

DEFAULT_MODEL = "gemini-3.5-flash"
SEARCH_MODEL = os.getenv("ADK_SEARCH_MODEL", DEFAULT_MODEL)
ROOT_MODEL = os.getenv("ADK_ROOT_MODEL", DEFAULT_MODEL)

# 1. THE SPECIALIST (Built-in Google Search grounding only)
search_specialist = Agent(
    name="search_expert",
    model=SEARCH_MODEL,
    description="A specialist that finds current retail prices using Google Search.",
    instruction=RESEARCHER_INSTRUCTION,
    tools=[google_search],
)

# 2. THE ROOT AGENT (Orchestrator + GCS/BigQuery logging + catalog scraper)
root_agent = Agent(
    name="price_monitoring_agent",
    model=ROOT_MODEL,
    instruction=ROOT_AGENT_INSTRUCTION,
    tools=[
        AgentTool(search_specialist),
        FunctionTool(track_and_log_price),
        FunctionTool(scrape_filtered_racers_catalog),
    ],
)