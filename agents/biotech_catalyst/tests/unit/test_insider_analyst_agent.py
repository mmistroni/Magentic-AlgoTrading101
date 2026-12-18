import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest
from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool


def _load_agent_module():
    """Load insider_analyst/agent.py via importlib to match skill test conventions."""
    here = Path(__file__).resolve().parent
    repo_root = (here / "../..").resolve()
    candidates = [
        repo_root / "biotech_catalyst" / "skills" / "insider_analyst" / "agent.py",
        repo_root / "skills" / "insider_analyst" / "agent.py",
        repo_root / "agent.py",
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError("Could not locate insider_analyst agent.py")

    spec = importlib.util.spec_from_file_location("insider_analyst_agent_mod", str(target))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_mod = _load_agent_module()


def test_parse_skill_instructions_strips_frontmatter(tmp_path):
    skill_md = tmp_path / "SKILL.md"
    skill_md.write_text(
        "---\nname: insider_analyst\ndescription: Stage Form 4 sales\n---\n\n# Insider Analyst\nUse include_squeeze=False for backtests.\n",
        encoding="utf-8",
    )

    instructions = agent_mod.parse_skill_instructions(tmp_path)

    assert instructions.startswith("# Insider Analyst")
    assert "include_squeeze=False" in instructions
    assert "name: insider_analyst" not in instructions


def test_parse_skill_instructions_handles_missing_frontmatter(tmp_path):
    skill_md = tmp_path / "SKILL.md"
    skill_md.write_text("Stage insider dossiers from state.", encoding="utf-8")

    assert agent_mod.parse_skill_instructions(tmp_path) == "Stage insider dossiers from state."


def test_insider_analyst_agent_configuration():
    agent = agent_mod.insider_analyst

    assert isinstance(agent, LlmAgent)
    assert agent.name == "InsiderAnalyst"
    assert agent.output_key == "insider_analysis"
    assert agent_mod.stage_insider_analysis_tool in agent.tools
    assert any(isinstance(t, FunctionTool) for t in agent.tools)


def test_insider_analyst_instructions_loaded_from_skill_md():
    expected = agent_mod.parse_skill_instructions(agent_mod.SKILL_DIR)
    assert agent_mod.insider_analyst.instruction == expected


def test_parse_skill_instructions_raises_when_file_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        agent_mod.parse_skill_instructions(tmp_path)


def test_agent_module_raises_if_tools_spec_missing(monkeypatch, tmp_path):
    fake_agent = tmp_path / "agent.py"
    fake_agent.write_text(
        (Path(agent_mod.__file__)).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp_path / "SKILL.md").write_text("test instruction", encoding="utf-8")

    spec = importlib.util.spec_from_file_location("insider_analyst_agent_broken", str(fake_agent))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)

    with patch.object(importlib.util, "spec_from_file_location", return_value=None):
        with pytest.raises(ImportError, match="Could not load insider_analyst tools"):
            spec.loader.exec_module(module)