import asyncio
import importlib.util
import os
import re
from pathlib import Path

import pytest
from google.adk.runners import InMemoryRunner
from google.genai import types

pytestmark = pytest.mark.integration

ANCHOR_DATE = "2026-11-19"
CORE_ANCHOR_TICKERS = {"GILD", "BCRX", "ARQT", "SABS"}

EXPECTED_SELL_VALUE_FLOOR = {
    "GILD": 10_000_000.0,   # ~73.20M in discovery CSV
    "BCRX": 1_000_000.0,    # ~7.09M in discovery CSV
    "ARQT": 1_000_000.0,    # ~10.20M in discovery CSV
}


def _load_module(module_name: str, relative_path: str):
    project_root = Path(__file__).resolve().parents[2]  # .../agents/biotech_catalyst
    candidates = [
        project_root / "biotech_catalyst" / "skills" / relative_path,
        project_root / "skills" / relative_path,
        project_root / relative_path,
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError(
            f"Could not locate {relative_path}; checked: {[str(p) for p in candidates]}"
        )

    spec = importlib.util.spec_from_file_location(module_name, str(target))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _resolve_agent(module, preferred_names: tuple[str, ...]):
    for name in preferred_names:
        agent = getattr(module, name, None)
        if agent is not None:
            return agent

    for attr in vars(module).values():
        if getattr(attr, "name", None) and hasattr(attr, "instruction"):
            return attr

    available = [k for k in vars(module) if not k.startswith("_")]
    raise AttributeError(
        f"Could not resolve agent in {module.__name__}; tried {preferred_names}, available={available}"
    )


bq_scout_mod = _load_module("bq_scout_agent_int", "bq_scout/agent.py")
insider_mod = _load_module("insider_analyst_agent_int", "insider_analyst/agent.py")


@pytest.fixture(scope="module", autouse=True)
def require_live_credentials():
    env_cred = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    local_key = Path("gcp_key.json")
    if env_cred and not Path(env_cred).is_file():
        pytest.fail(f"GOOGLE_APPLICATION_CREDENTIALS missing on disk: {env_cred}")
    if not env_cred and local_key.is_file():
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(local_key.resolve())
    if not (
        os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_GENAI_USE_VERTEXAI") == "1"
    ):
        pytest.skip("Missing Gemini/Vertex credentials for two-agent integration test")


def _extract_text(events) -> str:
    return "\n".join(
        part.text
        for event in events
        for part in (getattr(getattr(event, "content", None), "parts", None) or [])
        if getattr(part, "text", None)
    ).strip()


def _evaluate_grounding(staged: list[dict], analysis_text: str, as_of_date: str) -> dict:
    """Deterministic grounding & hygiene checks for InsiderAnalyst output."""
    staged_tickers = [d["ticker"].upper() for d in staged]
    unique_tickers = set(staged_tickers)

    checks = {
        "no_duplicate_staged_tickers": len(staged_tickers) == len(unique_tickers),
        "all_as_of_date_match": all(d.get("as_of_date") == as_of_date for d in staged),
        "no_insider_errors": all(d["insider"].get("error_message") is None for d in staged),
        "all_sale_dates_within_cutoff": all(
            (sale.get("date") is None or sale["date"] <= as_of_date)
            for d in staged
            for sale in d["insider"].get("significant_sales", [])
        ),
        "mentions_at_least_one_staged_ticker": any(t in analysis_text for t in unique_tickers),
        "no_fabricated_zero_for_high_value": True,
    }

    # Check if any high-value staged ticker is contradicted as having $0 sales in prose
    lower_analysis = analysis_text.lower()
    for d in staged:
        ticker = d["ticker"].upper()
        dumped = float(d["insider"].get("total_dollars_dumped", 0.0))
        if dumped >= 1_000_000.0 and re.search(rf"\b{ticker.lower()}\b.*\$0(\.00)?\b", lower_analysis):
            checks["no_fabricated_zero_for_high_value"] = False

    checks["score"] = sum(1 for k, v in checks.items() if k != "score" and v) / (len(checks) - 1)
    return checks


def test_live_bqscout_to_insider_analyst_pinned_handoff_and_eval():
    ref_date = os.environ.get("TEST_REFERENCE_DATE", ANCHOR_DATE)
    as_of_date = os.environ.get("TEST_AS_OF_DATE", ANCHOR_DATE)
    app_name = "bqscout_insider_pinned_eval"
    user_id = "integration_user"

    scout_agent = _resolve_agent(
        bq_scout_mod,
        ("bq_scout", "bq_scout_agent", "root_agent", "agent"),
    )
    insider_agent = _resolve_agent(
        insider_mod,
        ("insider_analyst", "insider_analyst_agent", "root_agent", "agent"),
    )

    async def _run():
        scout_runner = InMemoryRunner(agent=scout_agent, app_name=app_name)
        session = await scout_runner.session_service.create_session(
            app_name=app_name,
            user_id=user_id,
            state={"reference_date": ref_date},
        )

        # Unhinted date-window discovery so BQScout actually queries BigQuery
        scout_prompt = (
            f"Run clinical failure discovery for TERMINATED, SUSPENDED, and WITHDRAWN trials "
            f"using reference_date={ref_date} and a 90-day window. Store deduplicated candidates in state['candidates']."
        )
        scout_events = [
            ev
            async for ev in scout_runner.run_async(
                user_id=user_id,
                session_id=session.id,
                new_message=types.Content(
                    role="user", parts=[types.Part.from_text(text=scout_prompt)]
                ),
            )
        ]

        after_scout = await scout_runner.session_service.get_session(
            app_name=app_name, user_id=user_id, session_id=session.id
        )
        candidates = after_scout.state.get("candidates") or []
        assert candidates, f"Expected BQScout candidates for reference_date={ref_date}"

        insider_runner = InMemoryRunner(agent=insider_agent, app_name=app_name)
        insider_runner.session_service = scout_runner.session_service

        insider_prompt = (
            f"Stage and analyze insider sales for the candidates in state as of {as_of_date} "
            f"(days_back=365, min_value=50000, include_news=false, include_squeeze=false). "
            f"Include total_dollars_dumped and explicitly note Unknown/UNKNOWN_OWNER rows."
        )
        insider_events = [
            ev
            async for ev in insider_runner.run_async(
                user_id=user_id,
                session_id=session.id,
                new_message=types.Content(
                    role="user", parts=[types.Part.from_text(text=insider_prompt)]
                ),
            )
        ]

        final_session = await scout_runner.session_service.get_session(
            app_name=app_name, user_id=user_id, session_id=session.id
        )
        return _extract_text(scout_events), _extract_text(insider_events), final_session.state

    scout_text, insider_text, state = asyncio.run(_run())

    candidate_tickers = {
        (c["ticker"] if isinstance(c, dict) else str(c)).upper()
        for c in (state.get("candidates") or [])
    }
    assert candidate_tickers & CORE_ANCHOR_TICKERS, (
        f"Expected overlap with {CORE_ANCHOR_TICKERS}, got {sorted(candidate_tickers)}"
    )

    staged = state.get("staged_insiders") or []
    assert len(staged) >= 1

    for dossier in staged:
        ticker = dossier["ticker"].upper()
        dumped = float(dossier["insider"].get("total_dollars_dumped", 0.0))
        if ticker in EXPECTED_SELL_VALUE_FLOOR:
            assert dumped >= EXPECTED_SELL_VALUE_FLOOR[ticker]

    analysis = state.get("insider_analysis") or insider_text
    assert analysis, "InsiderAnalyst produced no analysis text"

    eval_report = _evaluate_grounding(staged, analysis, as_of_date)
    assert eval_report["no_duplicate_staged_tickers"]
    assert eval_report["all_as_of_date_match"]
    assert eval_report["no_insider_errors"]
    assert eval_report["all_sale_dates_within_cutoff"]
    assert eval_report["no_fabricated_zero_for_high_value"]
    assert eval_report["score"] >= 0.8
    assert scout_text or state.get("bq_scout_output")