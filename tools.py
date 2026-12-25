import random
import re
import threading
from pathlib import Path
from typing import Annotated,Literal
from langchain_core.tools import InjectedToolArg
from models import Character, Companion, GameState, Protagonist, Quest, Skill, SubgenreKey


# ==============================================================================
# 1. INTERNAL HELPERS (Storage, Time Math & Guardrails)
# ==============================================================================

SAVES_DIR = Path("saves")
SavePathArg = Annotated[str, InjectedToolArg]
_STATE_LOCK = threading.RLock()


def _safe_save_path(campaign_title: str) -> Path:
    SAVES_DIR.mkdir(parents=True, exist_ok=True)
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", campaign_title.strip()).strip("_")
    return SAVES_DIR / f"{clean or 'chronicle_save'}.json"


def save_state(state: GameState) -> str:
    """Writes GameState to its deterministic JSON file and returns the path."""
    path = _safe_save_path(state.campaign_title)
    path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    return str(path)


def load_state(save_path: str) -> GameState:
    """Loads and validates a GameState JSON save file."""
    path = Path(save_path)
    if not path.exists():
        raise FileNotFoundError(f"Save file not found: {save_path}")
    return GameState.model_validate_json(path.read_text(encoding="utf-8"))


def list_saves() -> list[str]:
    """Returns all available campaign save file paths."""
    if not SAVES_DIR.exists():
        return []
    return sorted(str(p) for p in SAVES_DIR.glob("*.json"))


def _enforce_passive_mp(skills: list[Skill]) -> None:
    """Deterministic guardrail: Passive skills always cost 0 MP."""
    for skill in skills:
        if skill.category == "Passive":
            skill.mp_cost = 0


def _to_total_minutes(day: int, time_hhmm: str) -> int:
    hours, minutes = map(int, time_hhmm.split(":"))
    return (day - 1) * 1440 + (hours * 60) + minutes


def _from_total_minutes(total_minutes: int) -> tuple[int, str]:
    total_minutes = max(0, total_minutes)
    day = (total_minutes // 1440) + 1
    rem = total_minutes % 1440
    return day, f"{rem // 60:02d}:{rem % 60:02d}"


def _parse_clock_string(clock_str: str) -> int | None:
    """Parses 'Day X, HH:MM' into total minutes for deadline comparisons."""
    match = re.search(r"Day\s*(\d+)\s*,\s*(\d{1,2}):(\d{2})", clock_str, re.IGNORECASE)
    if not match:
        return None
    day, hours, minutes = int(match.group(1)), int(match.group(2)), int(match.group(3))
    return (day - 1) * 1440 + (hours * 60) + minutes


def _find_character(state: GameState, target_name: str) -> Character | None:
    """Finds the protagonist or a companion by name (case-insensitive)."""
    query = target_name.strip().lower()
    if query in ("protagonist", "player", state.protagonist.name.lower()):
        return state.protagonist
    for comp in state.recruited_roster:
        if comp.name.lower() == query:
            return comp
    return None


# ==============================================================================
# 2. SETUP TOOL (Fired Automatically Upon Step 1B Lock-In)
# ==============================================================================

def initialize_campaign_save(
    campaign_title: str,
    primary_subgenre: SubgenreKey,
    imported_mechanisms: list[SubgenreKey],
    difficulty_tone: str,
    starting_location: str,
    protagonist: Protagonist,
    starting_day: int = 1,
    starting_time_hhmm: str = "08:30",
) -> str:
    """
    Creates the initial JSON save file ONLY after Step 1B is explicitly confirmed by the player.
    - Do NOT call this immediately after Step 1A (setting, hybrid mechanisms, and tone).
    - Before calling, you must ask for character profile details AND recommend 3-4 tailored
    starting/signature ('cheat') skills (showing Active/Passive, level, mp_cost, and
    restriction_or_trigger), then wait for the player's approval in a separate reply.
    - Never invent or auto-pick the player's starting skills without confirmation.
    - Format protagonist.currencies as a JSON dict mapping name to int, e.g. {"Copper Coins": 12}.
    """
    _enforce_passive_mp(protagonist.skills)

    state = GameState(
        campaign_title=campaign_title,
        primary_subgenre=primary_subgenre,
        imported_mechanisms=imported_mechanisms,
        difficulty_tone=difficulty_tone,
        day=starting_day,
        time_hhmm=starting_time_hhmm,
        current_location=starting_location,
        last_safe_checkpoint=starting_location,
        protagonist=protagonist,
        chronicle_log=[
            f"Day {starting_day}, {starting_time_hhmm} — Campaign initialized at {starting_location}."
        ],
    )

    filepath = save_state(state)
    return f"New Chronicle initialized and saved at {filepath}"


# ==============================================================================
# 3. CLOCK, LOCATION & MODE TOOLS
# ==============================================================================

def advance_time(save_path: SavePathArg, minutes: int) -> str:
    """
    Advances the in-world Day X, HH:MM clock by the given number of minutes.
    Automatically checks active Quest deadlines/Support Mission return times
    and Unconscious Companion rescue windows.
    """
    if minutes <= 0:
        return "Time unchanged (minutes must be > 0)."
    with _STATE_LOCK:
        state = load_state(save_path)
        new_total = _to_total_minutes(state.day, state.time_hhmm) + minutes
        state.day, state.time_hhmm = _from_total_minutes(new_total)

        alerts: list[str] = []

        # Check Quest deadlines & Support Mission returns
        for quest in state.quests:
            if quest.status == "Active" and quest.deadline:
                due = _parse_clock_string(quest.deadline)
                if due is not None and new_total >= due:
                    if quest.category == "Support":
                        alerts.append(
                            f"Support Mission ready for return: '{quest.title}' "
                            f"(Assigned: {', '.join(quest.assigned_members) or 'None'}). "
                            f"Call manage_quest(action='update', title='{quest.title}', status='Completed') once resolved."
                        )
                    else:
                        alerts.append(f"Quest deadline reached/expired: '{quest.title}'."
                        f"Call manage_quest(action='update', title='{quest.title}', status='Failed') if missed.")

        # Check Companion knockout rescue windows
        for comp in state.recruited_roster:
            if comp.status == "Unconscious" and comp.rescue_deadline:
                due = _parse_clock_string(comp.rescue_deadline)
                if due is not None and new_total >= due:
                    alerts.append(
                        f"CRITICAL: Rescue window expired for {comp.name}! "
                        f"Call update_companion_status(companion_name='{comp.name}', status=...) "
                        f"to resolve as Deceased, Captured, or Corrupted."
                    )

        save_state(state)
        base_msg = f"Clock advanced to Day {state.day}, {state.time_hhmm}."
        return f"{base_msg} Alerts: {' | '.join(alerts)}" if alerts else base_msg


def update_scene_state(
    save_path: SavePathArg,
    current_location: str | None = None,
    mode: Literal["Exploration", "Combat"] | None = None,
    mark_safe_checkpoint: bool = False,
    log_entry: str | None = None,
) -> str:
    """
    Updates current location, switches between Exploration and Combat modes,
    updates the Last Safe Checkpoint when entering a safe zone, and optionally
    appends a major beat to the chronicle_log.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        changes: list[str] = []

        if current_location:
            state.current_location = current_location
            changes.append(f"Location -> {current_location}")
        if mark_safe_checkpoint:
            state.last_safe_checkpoint = state.current_location
            changes.append(f"Safe Checkpoint -> {state.last_safe_checkpoint}")
        if mode:
            state.mode = mode
            changes.append(f"Mode -> {mode}")
        if log_entry:
            stamped = f"Day {state.day}, {state.time_hhmm} — {log_entry}"
            state.chronicle_log.append(stamped)
            changes.append("Logged chronicle beat")

        save_state(state)
        return "; ".join(changes) if changes else "No scene changes applied."


# ==============================================================================
# 4. CHARACTER VITALS, STATS, SKILLS & INVENTORY TOOLS
# ==============================================================================

def update_character_vitals(
    save_path: SavePathArg,
    target_name: str,
    hp_delta: int = 0,
    mp_delta: int = 0,
    xp_gain: int = 0,
    stat_changes: dict[str, int] | None = None,
    add_status_effects: list[str] | None = None,
    remove_status_effects: list[str] | None = None,
    rescue_window_minutes: int = 90,
) -> str:
    """
    Modifies HP, MP, XP (with auto level-up), core stats (STR/AGI/VIT/INT/LUK),
    and status effects for the protagonist or any companion. Automatically opens a
    1-2 hour rescue window if a companion drops to 0 HP.
    """
    
    with _STATE_LOCK:
        state = load_state(save_path)
        char = _find_character(state, target_name)
        if not char:
            return f"Character '{target_name}' not found."

        notes: list[str] = []

        # HP & MP clamping
        if hp_delta:
            char.hp = max(0, min(char.max_hp, char.hp + hp_delta))
            notes.append(f"HP: {char.hp}/{char.max_hp}")
        if mp_delta:
            char.mp = max(0, min(char.max_mp, char.mp + mp_delta))
            notes.append(f"MP: {char.mp}/{char.max_mp}")

        # Companion knockout & rescue deadline check
        if isinstance(char, Companion):
            if char.hp == 0 and char.status == "Active":
                char.status = "Unconscious"
                due_total = _to_total_minutes(state.day, state.time_hhmm) + rescue_window_minutes
                due_day, due_time = _from_total_minutes(due_total)
                char.rescue_deadline = f"Day {due_day}, {due_time}"
                notes.append(f"UNCONSCIOUS! Rescue deadline: {char.rescue_deadline}")
            elif char.hp > 0 and char.status == "Unconscious":
                char.status = "Active"
                char.rescue_deadline = None
                notes.append("Stabilized and back to Active")
        elif isinstance(char, Protagonist) and char.hp == 0:
            notes.append(
                f"PROTAGONIST AT 0 HP! Resolve defeat or respawn at last_safe_checkpoint ('{state.last_safe_checkpoint}')."
            )
            
        # XP & deterministic level-up loop
        if xp_gain > 0:
            char.xp += xp_gain
            leveled_up = 0
            while char.xp >= char.max_xp:
                char.xp -= char.max_xp
                char.level += 1
                char.max_xp = int(char.max_xp * 1.5)
                char.max_hp += 20
                char.max_mp += 15
                char.hp = char.max_hp
                char.mp = char.max_mp
                leveled_up += 1
            if leveled_up:
                notes.append(
                    f"LEVEL UP (+{leveled_up}) -> Lv. {char.level} "
                    f"(HP {char.hp}/{char.max_hp}, MP {char.mp}/{char.max_mp})"
                )
            else:
                notes.append(f"XP: {char.xp}/{char.max_xp}")

        # Core stat updates
        if stat_changes:
            for stat, delta in stat_changes.items():
                key = stat.upper()
                char.stats[key] = max(1, char.stats.get(key, 10) + delta)
            notes.append(f"Stats updated: {stat_changes}")

        # Buffs / Debuffs
        if add_status_effects:
            for effect in add_status_effects:
                if effect not in char.status_effects:
                    char.status_effects.append(effect)
        if remove_status_effects:
            char.status_effects = [
                e for e in char.status_effects if e not in remove_status_effects
            ]

        save_state(state)
        return f"{char.name} updated — " + " | ".join(notes) if notes else f"{char.name} unchanged."


def manage_skill(
    save_path: SavePathArg,
    target_name: str,
    skill: Skill,
    level_delta: int = 0,
) -> str:
    """
    Adds a new Skill or updates/levels up an existing Skill on the protagonist
    or a companion. Enforces mp_cost = 0 for all Passive skills.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        char = _find_character(state, target_name)
        if not char:
            return f"Character '{target_name}' not found."

        if skill.category == "Passive":
            skill.mp_cost = 0

        for idx, existing in enumerate(char.skills):
            if existing.name.lower() == skill.name.lower():
                if level_delta and existing.level > 0:
                    skill.level = max(1, existing.level + level_delta)
                char.skills[idx] = skill
                save_state(state)
                return f"Updated skill '{skill.name}' (Lv. {skill.level}, {skill.category}, {skill.mp_cost} MP) on {char.name}."

        char.skills.append(skill)
        save_state(state)
        return f"Added new {skill.category} skill '{skill.name}' ({skill.mp_cost} MP) to {char.name}."


def manage_inventory_and_currency(
    save_path: SavePathArg,
    add_items: list[str] | None = None,
    remove_items: list[str] | None = None,
    currency_deltas: dict[str, int] | None = None,
    new_rank_title: str | None = None,
) -> str:
    """
    Adds/removes non-currency items from the protagonist's inventory, updates currencies
    (preventing negative balances), or updates the protagonist's rank_title.
    Do NOT pass coins, money, or currencies in add_items—record them only in currency_deltas.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        p = state.protagonist
        notes: list[str] = []

        if add_items:
            p.inventory.extend(add_items)
            notes.append(f"Added items: {add_items}")

        if remove_items:
            removed, missing = [], []
            for item in remove_items:
                if item in p.inventory:
                    p.inventory.remove(item)
                    removed.append(item)
                else:
                    missing.append(item)
            if removed:
                notes.append(f"Removed items: {removed}")
            if missing:
                notes.append(f"Not found in inventory: {missing}")

        if currency_deltas:
            for currency, delta in currency_deltas.items():
                current = p.currencies.get(currency, 0)
                if current + delta < 0:
                    return f"Insufficient {currency}: have {current}, tried to spend {abs(delta)}."
                p.currencies[currency] = current + delta
            notes.append(f"Currencies: {p.currencies}")

        if new_rank_title:
            p.rank_title = new_rank_title
            notes.append(f"Rank/Title -> {new_rank_title}")

        save_state(state)
        return " | ".join(notes) if notes else "No inventory or currency changes."


# ==============================================================================
# 5. PARTY, ROSTER & QUEST TOOLS
# ==============================================================================

def recruit_companion(save_path: SavePathArg, companion: Companion) -> str:
    """
    Adds a new Companion to recruited_roster. Enforces 0 MP on their Passive skills
    and automatically benches them (active_party=False) if 4 active slots are already full.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        if any(c.name.lower() == companion.name.lower() for c in state.recruited_roster):
            return f"Companion '{companion.name}' is already in the roster."

        _enforce_passive_mp(companion.skills)

        active_count = sum(1 for c in state.recruited_roster if c.active_party and c.status == "Active")
        benched_note = ""
        if companion.active_party and active_count >= 4:
            companion.active_party = False
            benched_note = " (Active party full at 4/4 — placed in idle roster.)"
        state.recruited_roster.append(companion)
        save_state(state)
        return f"Recruited {companion.name} (Lv. {companion.level}).{benched_note}"


def update_companion_status(
    save_path: SavePathArg,
    companion_name: str,
    bond_delta: int = 0,
    active_party: bool | None = None,
    status: Literal["Active", "Unconscious", "Captured", "Corrupted", "Deceased"] | None = None,
    rescue_deadline: str | None = None,
) -> str:
    """
    Updates a companion's bond_trust (0-100), active party assignment (max 4),
    fate status, or rescue deadline.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        comp = next(
            (c for c in state.recruited_roster if c.name.lower() == companion_name.strip().lower()),
            None,
        )
        if not comp:
            return f"Companion '{companion_name}' not found."

        if bond_delta:
            comp.bond_trust = max(0, min(100, comp.bond_trust + bond_delta))

        if active_party is True and not comp.active_party:
            active_count = sum(1 for c in state.recruited_roster if c.active_party and c.status == "Active")
            if active_count >= 4:
                return "Cannot add to active party: all 4 active party slots are full."
            comp.active_party = True
        elif active_party is False:
            comp.active_party = False

        if status:
            comp.status = status
            if status != "Active":
                comp.active_party = False
            if status in ("Active", "Deceased"):
                comp.rescue_deadline = None

        if rescue_deadline is not None:
            comp.rescue_deadline = rescue_deadline

        save_state(state)
        return (
            f"{comp.name} updated — Status: {comp.status} | Active Party: {comp.active_party} "
            f"| Bond: {comp.bond_trust}/100 | Rescue Deadline: {comp.rescue_deadline}"
        )


def manage_quest(
    save_path: SavePathArg,
    action: Literal["add", "update"],
    quest: Quest | None = None,
    title: str | None = None,
    status: Literal["Active", "Completed", "Failed"] | None = None,
    objectives: list[str] | None = None,
    assigned_members: list[str] | None = None,
    deadline: str | None = None,
) -> str:
    """
    Adds a new Main/Side/Support Quest or updates an existing quest's status,
    objectives, assigned roster members, or deadline.
    """
    with _STATE_LOCK:
        state = load_state(save_path)

        if action == "add":
            if not quest:
                return "Must provide a Quest object when action='add'."
            if any(q.title.lower() == quest.title.lower() for q in state.quests):
                return f"Quest '{quest.title}' already exists."
            state.quests.append(quest)
            save_state(state)
            return f"Added {quest.category} Quest: '{quest.title}' (Deadline: {quest.deadline or 'None'})."

        # action == "update"
        lookup = (title or (quest.title if quest else "")).strip().lower()
        existing = next((q for q in state.quests if q.title.lower() == lookup), None)
        if not existing:
            return f"Quest '{title}' not found."

        if status:
            existing.status = status
        if objectives is not None:
            existing.objectives = objectives
        if assigned_members is not None:
            existing.assigned_members = assigned_members
        if deadline is not None:
            existing.deadline = deadline

        save_state(state)
        reward_note = f" | Listed Rewards: {existing.rewards}" if existing.status == "Completed" else ""
        return f"Quest '{existing.title}' updated -> Status: {existing.status}{reward_note}"


# ==============================================================================
# 6. DETERMINISTIC COMBAT TOOL
# ==============================================================================

TacticalTag = Literal[
    "Ambush",
    "Weak Spot",
    "Flanking",
    "Target Stunned",
    "High Ground",
    "Guaranteed Crit",
]

TACTICAL_CRIT_BONUSES: dict[str, float] = {
    "Ambush": 0.45,          # Stealth strike or unaware target
    "Weak Spot": 0.35,       # Exposed core, armor gap, vitals
    "Target Stunned": 0.30,  # Stunned, paralyzed, frozen, or knocked down
    "Flanking": 0.20,        # Backstab or pincer attack
    "High Ground": 0.15,     # Terrain or elevation advantage
    "Guaranteed Crit": 1.00, # Helpless/bound target or skill auto-crit
}

INCAPACITATED_STATUSES = {"stunned", "paralyzed", "frozen", "immobilized", "asleep"}


def roll_combat_action(
    save_path: SavePathArg,
    attacker_name: str,
    target_name: str,
    base_power: int,
    stat_used: Literal["STR", "AGI", "INT"] = "STR",
    skill_name: str | None = None,
    tactical_conditions: list[TacticalTag] | None = None,
    attacker_stat_override: int = 10,
    attacker_luk_override: int = 10,
    target_defense: int = 5,
    elemental_multiplier: float = 1.0,
) -> str:
    """
    Deterministically resolves one attack or skill in combat:
    - Deducts MP if attacker is a party member using an Active skill.
    - Calculates crit chance from base LUK + scenario-driven tactical_conditions.
    - Applies HP damage automatically if target is the protagonist or a companion.
    Returns exact RPG combat numbers for the GM to narrate.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        attacker = _find_character(state, attacker_name)
        target = _find_character(state, target_name)

        mp_note = ""
        if attacker:
            stat_val = attacker.stats.get(stat_used, 10)
            luk_val = attacker.stats.get("LUK", 10)

            if skill_name:
                skill = next(
                    (s for s in attacker.skills if s.name.lower() == skill_name.strip().lower()),
                    None,
                )
                if not skill:
                    return f"{attacker.name} does not possess skill '{skill_name}'."
                cost = 0 if skill.category == "Passive" else skill.mp_cost
                if attacker.mp < cost:
                    return f"Action failed: {attacker.name} has {attacker.mp} MP, needs {cost} MP for '{skill.name}'."
                attacker.mp -= cost
                mp_note = f" (-{cost} MP; {attacker.mp}/{attacker.max_mp} MP left)"
        else:
            stat_val = attacker_stat_override
            luk_val = attacker_luk_override

        # 1. Base Crit (LUK-driven, capped at 70%)
        base_crit = min(0.70, 0.05 + (luk_val * 0.01))

        # 2. Scenario / Tactical Crit Bonuses (deduplicated)
        applied_tags: set[str] = set(tactical_conditions or [])
        if target and any(s.lower() in INCAPACITATED_STATUSES for s in target.status_effects):
            applied_tags.add("Target Stunned")

        tactical_bonus = sum(TACTICAL_CRIT_BONUSES.get(tag, 0) for tag in applied_tags)
        total_crit_chance = min(1.0, base_crit + tactical_bonus)

        # 3. Roll & Damage Math
        variance = random.uniform(0.9, 1.1)
        is_crit = random.random() < total_crit_chance
        crit_mult = 1.5 if is_crit else 1.0

        raw_damage = (base_power + (stat_val * 1.5) - target_defense) * elemental_multiplier * crit_mult * variance
        final_damage = max(1, int(round(raw_damage)))

        target_note = ""
        if target:
            target.hp = max(0, target.hp - final_damage)
            target_note = f" | {target.name} HP: {target.hp}/{target.max_hp}"
            if isinstance(target, Companion) and target.hp == 0 and target.status == "Active":
                target.status = "Unconscious"
                due_total = _to_total_minutes(state.day, state.time_hhmm) + 90
                due_day, due_time = _from_total_minutes(due_total)
                target.rescue_deadline = f"Day {due_day}, {due_time}"
                target_note += f" (UNCONSCIOUS! Rescue window until {target.rescue_deadline})"
            elif isinstance(target, Protagonist) and target.hp == 0:
                target_note += (f" (PROTAGONIST AT 0 HP! Resolve defeat or respawn at '{state.last_safe_checkpoint}'.)")

        save_state(state)

        crit_tag = " [CRITICAL HIT!]" if is_crit else ""
        skill_tag = f" using '{skill_name}'" if skill_name else ""
        tactics_note = f" | Tactics: {', '.join(sorted(applied_tags))}" if applied_tags else ""
        return (
            f"[Combat Roll] {attacker_name} attacks {target_name}{skill_tag}{mp_note} -> "
            f"{final_damage} DMG{crit_tag} "
            f"(Crit Chance: {int(round(total_crit_chance * 100))}%{tactics_note}).{target_note}"
        )
    
# ==============================================================================
# 7. TOOL REGISTRIES FOR AGENT BINDING (Phase 3)
# ==============================================================================

SETUP_TOOLS = [
    initialize_campaign_save,
]

GAMEPLAY_TOOLS = [
    advance_time,
    update_scene_state,
    update_character_vitals,
    manage_skill,
    manage_inventory_and_currency,
    recruit_companion,
    update_companion_status,
    manage_quest,
    roll_combat_action,
]