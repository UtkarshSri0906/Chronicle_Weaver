import re
from functools import lru_cache
from pathlib import Path
from models import Character, GameState, SubgenreKey
from tools import effective_max, gear_bonuses, load_state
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
    Builds a lightweight catalog of all subgenres and their importable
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
SKILL_FIELDS = ("name", "category", "level", "mp_cost", "restriction_or_trigger")
MEMBER_FIELDS = (
    "name", "age", "gender", "race", "combat_style", "level", "xp", "max_xp", "hp", "max_hp",
    "mp", "max_mp", "stats", "stat_points", "status_effects", "skills",
)
PROTAGONIST_FIELDS = MEMBER_FIELDS + ("rank_title", "job_class", "titles", "inventory", "currencies")
# personality_goal is always sent for active companions, because the GM voices them every turn
ACTIVE_COMPANION_FIELDS = MEMBER_FIELDS + (
    "personality_goal", "status", "active_party", "bond_trust", "rescue_deadline", "equipped_items",
)
IDLE_COMPANION_FIELDS = (
    "name", "level", "combat_style", "status", "active_party", "bond_trust", "rescue_deadline",
    "stat_points",
)
SCENE_FIELDS = (
    "campaign_title", "primary_subgenre", "difficulty_tone", "mode", "day", "time_hhmm",
    "current_location", "last_safe_checkpoint", "combat_round",
)
RECENT_LOG_ENTRIES = 5


def _member_view(state: GameState, char: Character, data: dict, fields: tuple[str, ...]) -> dict:
    """One party member with gear already counted, limited to the listed fields."""
    bonus = gear_bonuses(state, char)[0]
    data["stats"] = {key: value + bonus[key] for key, value in data["stats"].items()}
    data["max_hp"], data["max_mp"] = effective_max(state, char)
    data["skills"] = [{key: skill[key] for key in SKILL_FIELDS} for skill in data["skills"]]
    return {key: data[key] for key in fields}


def _format_state_telemetry(state: GameState) -> str:
    """
    The part of the GameState the model needs on every turn, as compact JSON, preceded
    by a list of what was left out (all of it available through get_details).
    """
    full = state.model_dump(mode="json")
    shown = {key: full[key] for key in SCENE_FIELDS}
    shown["protagonist"] = _member_view(state, state.protagonist, full["protagonist"], PROTAGONIST_FIELDS)
    shown["recruited_roster"] = [
        _member_view(
            state, comp, data,
            ACTIVE_COMPANION_FIELDS
            if comp.status == "Unconscious" or (comp.status == "Active" and comp.active_party)
            else IDLE_COMPANION_FIELDS,
        )
        for comp, data in zip(state.recruited_roster, full["recruited_roster"])
    ]
    shown["enemies"] = [
        {key: value for key, value in enemy.items() if key != "effect_rounds"} for enemy in full["enemies"]
    ]
    shown["quests"] = [quest for quest in full["quests"] if quest["status"] == "Active"]
    shown["closed_quests"] = [f"{q.title} ({q.status})" for q in state.quests if q.status != "Active"]
    shown["chronicle_log"] = state.chronicle_log[-RECENT_LOG_ENTRIES:]

    older = max(0, len(state.chronicle_log) - RECENT_LOG_ENTRIES)
    note = (
        "`stats`, `max_hp` and `max_mp` already include gear. Left out of this block, and available "
        "through `get_details`: appearance, backstory, the protagonist's personality and goal, skill "
        "descriptions, idle companions' details, gear bonuses, finished quests' details, and "
        f"{older} older chronicle entries."
    )
    return note + "\n\n" + json.dumps(shown, separators=(",", ":"), ensure_ascii=False)


def build_system_prompt(save_path: str | None, opening_scene: bool = False) -> str:
    """
    Builds the system prompt for the current phase. Setup gets the setup rules and the
    subgenre catalog; a saved campaign gets the gameplay rules and state instead.
    Set opening_scene on the turn that has to write Turn 1.
    """
    system_prompt = "\n\n---Core GM Rules---\n\n" + _read_prompt("core_gm.md")
    if not save_path:
        system_prompt += "\n\n---Campaign Setup Rules---\n\n" + _read_prompt("setup.md")
        system_prompt += "\n\n---Subgenre Catalog---\n\n" + _build_setup_subgenre_catalog()
        return system_prompt

    state = load_state(save_path)
    genre_prompt = _read_prompt(f"subgenres/{state.primary_subgenre}.md")
    system_prompt += "\n\n---Primary Setting Profile---\n\n" + _extract_section(genre_prompt, "Primary Setting Profile")
    system_prompt += "\n\n---Gameplay Rules---\n\n" + _read_prompt("gameplay.md")
    system_prompt += "\n\n---Tool Guide---\n\n" + _read_prompt("tool_guide.md")
    if opening_scene:
        system_prompt += "\n\n---Opening Scene---\n\n" + _read_prompt("opening_scene.md")
    if state.mode == "Combat":
        system_prompt += "\n\n---Combat Mode Rules---\n\n" + _read_prompt("combat_rules.md")
    system_prompt += "\n\n---Current Game State---\n\n" + _format_state_telemetry(state)
    return system_prompt
