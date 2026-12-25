import re
from functools import lru_cache
from pathlib import Path
from models import GameState, SubgenreKey
from tools import load_state
from typing import get_args
import json

PROMPT_DIR = Path("prompts")
@lru_cache(maxsize=None)
def _read_prompt(prompt_name: str) -> str:
    prompt_path = PROMPT_DIR / prompt_name
    if not prompt_path.exists():
        raise FileNotFoundError(f"Prompt file '{prompt_path}' does not exist.")
    
    with open(prompt_path, "r", encoding="utf-8") as file:
        return file.read()
def _extract_section(
    markdown_text: str,
    heading: str,
    include_heading: bool = True,
) -> str:
    """Extracts a level-2 Markdown section by exact heading text."""
    pattern = rf"(^##\s+{re.escape(heading)}[ \t]*(?:\n|\Z))(.*?)(?=^##\s+|\Z)"
    match = re.search(pattern, markdown_text, flags=re.MULTILINE | re.DOTALL)
    if not match:
        raise ValueError(f"Heading '{heading}' not found in the provided markdown.")
    return (match.group(1) + match.group(2)).strip() if include_heading else match.group(2).strip()
def _build_setup_subgenre_catalog() -> str:
    
    """
    Builds a lightweight catalog of all 7 subgenres and their importable
    mechanisms for Step 1A/1B setup, enforcing exact SubgenreKey slugs.
    """
    entries = get_args(SubgenreKey)
    details = []
    for key in entries:
        raw_md = _read_prompt(f"subgenres/{key}.md")
        display_name = key.replace("_", " ").title()

        # 1. Grab the first non-heading line under Primary Setting Profile
        profile_section = _extract_section(raw_md, "Primary Setting Profile",False)
        profile_lines = [
            line.strip()
            for line in profile_section.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        summary = "\n  ".join(profile_lines) if profile_lines else f"Core {display_name} setting."
        details.append(
            f"### `{key}` ({display_name})\n"
            f"- **Primary Setting Profile:**\n  {summary}\n"
        )   
    return "\n\n".join(details)
def _format_state_telemetry(state: GameState) -> str:
    """
    Formats the GameState telemetry into a human-readable string.
    """
    data = state.model_dump(mode="json")
    if len(data["chronicle_log"]) > 5:
        omitted = len(data["chronicle_log"]) - 5
        data["chronicle_log"] = [f"...({omitted} earlier entries omitted)"] + data["chronicle_log"][-5:]
    return json.dumps(data, indent=2)
def build_system_prompt(save_path: str | None) -> str:
    """
    Builds the system prompt for the AI based on the current game state.
    If save_path is provided, it will load the GameState from that path.
    """
    system_prompt = "\n\n---Core GM Rules---\n\n" +_read_prompt("core_gm.md")
    if(save_path):
        state = load_state(save_path)
        genre_prompt = _read_prompt(f"subgenres/{state.primary_subgenre}.md")
        system_prompt += "\n\n---Primary Setting Profile---\n\n" + _extract_section(genre_prompt, "Primary Setting Profile")
        imported = list(dict.fromkeys(m for m in state.imported_mechanisms if m != state.primary_subgenre))
        if imported:
            system_prompt += "\n\n---Hybrid Rules---\n\n" + _read_prompt("hybrid_rules.md")
            for mech in state.imported_mechanisms:
                system_prompt += "\n\n---Subgenre Mechanics---\n\n" + _extract_section(_read_prompt(f"subgenres/{mech}.md"), "Importable Mechanisms (For Hybrid Settings)")
        if(state.mode == "Combat"):
            system_prompt += "\n\n---Combat Mode Rules---\n\n" + _read_prompt("combat_rules.md")
        telemetry = _format_state_telemetry(state)
        system_prompt += f"\n\n---Current Game State--\n\n{telemetry}"
        return system_prompt
    else:
        system_prompt += "\n\n---Subgenre Catalog---\n\n" + _build_setup_subgenre_catalog()
        return system_prompt

# with open("bug.txt", "w", encoding="utf-8") as file:
#     file.write(build_system_prompt(None))
#     file.write(_build_setup_subgenre_catalog())