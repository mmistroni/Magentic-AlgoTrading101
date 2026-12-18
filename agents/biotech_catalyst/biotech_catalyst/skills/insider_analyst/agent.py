import importlib.util
from pathlib import Path

from google.adk.agents import LlmAgent

SKILL_DIR = Path(__file__).resolve().parent

# Dynamically load tools.py using an absolute file path to avoid package/hyphen import issues
_tool_path = SKILL_DIR / "tools.py"
_spec = importlib.util.spec_from_file_location("insider_analyst_tools_internal", _tool_path)
if _spec is None or _spec.loader is None:
    raise ImportError(f"Could not load insider_analyst tools from {_tool_path}")

_insider_tools = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_insider_tools)

# Extract the wrapped tool function
stage_insider_analysis_tool = _insider_tools.stage_insider_analysis_tool


def parse_skill_instructions(skill_dir: Path) -> str:
    """Extract instructions from SKILL.md without triggering directory validation."""
    skill_file = skill_dir / "SKILL.md"
    content = skill_file.read_text(encoding="utf-8")
    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            return parts[2].strip()
    return content.strip()


insider_analyst = LlmAgent(
    name="InsiderAnalyst",
    model="gemini-3.5-flash",
    instruction=parse_skill_instructions(SKILL_DIR),
    tools=[stage_insider_analysis_tool],
    output_key="insider_analysis",
)