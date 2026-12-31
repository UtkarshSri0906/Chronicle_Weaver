import json
import random
import re
import threading
from pathlib import Path
from typing import Annotated,Literal
from langchain_core.tools import InjectedToolArg
from models import AttackElement, Gear, Character, Companion, Enemy, EnemyUpdate, GameState, InventoryItem, Protagonist, Quest, Skill, SubgenreKey, find_key, clean_item_name, clean_currency_name


# ==============================================================================
# 1. INTERNAL HELPERS (Storage, Time Math & Guardrails)
# ==============================================================================

SAVES_DIR = Path("saves")
SavePathArg = Annotated[str, InjectedToolArg]
_STATE_LOCK = threading.RLock()
SAVE_CREATED_PREFIX = "New Chronicle initialized and saved at "


def _safe_save_path(campaign_title: str) -> Path:
    SAVES_DIR.mkdir(parents=True, exist_ok=True)
    clean = re.sub(r"[^\w-]+", "_", campaign_title.strip()).strip("_")
    return SAVES_DIR / f"{clean or 'chronicle_save'}.json"


def _new_save_path(campaign_title: str) -> Path:
    """Picks a path for a new campaign without overwriting an existing save."""
    base = path = _safe_save_path(campaign_title)
    number = 2
    while path.exists():
        path = base.with_name(f"{base.stem}_{number}.json")
        number += 1
    return path


def save_state(state: GameState, save_path: str | Path) -> str:
    """Writes GameState back to the file it belongs to and returns the path."""
    # Every write goes through here, so HP/MP can never exceed the current maximum
    for char in (state.protagonist, *state.recruited_roster):
        max_hp, max_mp = effective_max(state, char)
        char.hp = max(0, min(char.hp, max_hp))
        char.mp = max(0, min(char.mp, max_mp))
    path = Path(save_path)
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

def _find_item(inventory: dict[str, int], name: str) -> str:
    """Returns the existing item name (ignoring case), or the new name trimmed."""
    return find_key(inventory, clean_item_name(name))

def _add_items(inventory: dict[str, int], items: dict[str, int]) -> dict[str, int]:
    """Stacks items into the inventory and returns what was added."""
    added: dict[str, int] = {}
    for name, qty in items.items():
        if qty > 0:
            key = _find_item(inventory, name)
            if key in inventory:
                inventory[key].quantity += qty
            else:
                inventory[key] = InventoryItem(quantity=qty)
            added[key] = added.get(key, 0) + qty
    return added

STAT_KEYS = ("STR", "AGI", "VIT", "INT", "LUK")
HP_PER_VIT = 5
MP_PER_INT = 3
STAT_POINTS_PER_LEVEL = 5
MAX_STAT_GAIN_PER_CALL = 3  # keeps stat_changes from standing in for level-up points

def describe_gear(gear: Gear) -> str:
    parts = [f"{getattr(gear, k):+d} {k}" for k in STAT_KEYS if getattr(gear, k)]
    parts += [f"{b.percent:+d}% {b.element} damage" for b in gear.damage_bonuses]
    return ", ".join(parts) or "no bonuses"

def gear_bonuses(state: GameState, char: Character) -> tuple[dict[str, int], dict[str, int]]:
    """Sums stat and damage-% bonuses of everything a character has equipped."""
    if isinstance(char, Protagonist):
        worn = [name for name, item in char.inventory.items() if item.equipped]
    else:
        worn = char.equipped_items
    stats = dict.fromkeys(STAT_KEYS, 0)
    damage: dict[str, int] = {}
    for key in {find_key(state.gear_catalog, name) for name in worn}:  # duplicates count once
        gear = state.gear_catalog.get(key)
        if gear:
            for stat in STAT_KEYS:
                stats[stat] += getattr(gear, stat)
            for bonus in gear.damage_bonuses:
                damage[bonus.element] = damage.get(bonus.element, 0) + bonus.percent
    return stats, damage

def _register_gear(state: GameState, gear: list[Gear] | None) -> list[str]:
    """Records (or replaces) the bonuses for each named item."""
    noted = []
    for piece in gear or []:
        key = find_key(state.gear_catalog, clean_item_name(piece.name))
        state.gear_catalog[key] = piece.model_copy(update={"name": key})
        noted.append(f"{key}: {describe_gear(piece)}")
    return noted

def effective_max(state: GameState, char: Character | Enemy) -> tuple[int, int]:
    """Max HP and MP including VIT/INT from equipped gear. The save keeps the values without gear."""
    if isinstance(char, Enemy):
        return char.max_hp, char.max_mp
    bonus = gear_bonuses(state, char)[0]
    return (
        max(1, char.max_hp + HP_PER_VIT * bonus["VIT"]),
        max(0, char.max_mp + MP_PER_INT * bonus["INT"]),
    )

def _change_base_stat(char: Character | Enemy, stat: str, delta: int) -> None:
    """Permanently changes a stat. For party members, VIT also moves max HP and INT max MP."""
    old = char.stats.get(stat, 10)
    new = max(1, old + delta)
    char.stats[stat] = new
    if isinstance(char, Enemy):
        return
    gained = new - old
    if stat == "VIT":
        char.max_hp = max(1, char.max_hp + HP_PER_VIT * gained)
        if gained > 0 and char.hp > 0:  # a boost never revives someone at 0 HP
            char.hp += HP_PER_VIT * gained
    elif stat == "INT":
        char.max_mp = max(0, char.max_mp + MP_PER_INT * gained)
        if gained > 0:
            char.mp += MP_PER_INT * gained

def _start_at_full(state: GameState, char: Character) -> None:
    """A new character starts full, including any HP/MP their starting gear adds."""
    for current, cap in (("hp", "max_hp"), ("mp", "max_mp")):
        if current not in char.model_fields_set:
            setattr(char, current, getattr(char, cap))
        elif getattr(char, current) > getattr(char, cap):
            setattr(char, cap, getattr(char, current))  # e.g. "999 MP" given without max_mp
    max_hp, max_mp = effective_max(state, char)
    if char.hp >= char.max_hp:
        char.hp = max_hp
    if char.mp >= char.max_mp:
        char.mp = max_mp

def _find_enemy(state: GameState, name: str) -> Enemy | None:
    query = name.strip().lower()
    return next((e for e in state.enemies if e.name.lower() == query), None)

def _find_combatant(state: GameState, name: str) -> Character | Enemy | None:
    """A party member or an enemy in the fight."""
    return _find_character(state, name) or _find_enemy(state, name)

def _tracked_names(state: GameState) -> str:
    everyone = [state.protagonist, *state.recruited_roster, *state.enemies]
    return ", ".join(c.name for c in everyone)

def _remove_enemy(state: GameState, enemy: Enemy, outcome: str) -> str:
    """Drops a slain/captured enemy and reports what the GM needs for XP and loot."""
    state.enemies.remove(enemy)
    rank = f", {enemy.rank}" if enemy.rank else ""
    count = f" x{enemy.count}" if enemy.count > 1 else ""
    note = f"{enemy.name}{count} (Lv. {enemy.level}{rank}, {enemy.tier}) {outcome} and removed."
    if not state.enemies:
        note += " No enemies remain: award XP and drops, then call update_scene_state(mode='Exploration')."
    return note

def _chip_guard(enemy: Enemy, amount: int) -> str:
    """Lowers Guard; at 0 the enemy loses its intent and is stunned for a round."""
    if amount <= 0 or enemy.max_guard <= 0 or enemy.guard <= 0:
        return ""
    enemy.guard = max(0, enemy.guard - amount)
    note = f"Guard {enemy.guard}/{enemy.max_guard}"
    if enemy.guard == 0:
        enemy.intent = ""
        if "stunned" not in (s.lower() for s in enemy.status_effects):
            enemy.status_effects.append("stunned")
            enemy.effect_rounds["stunned"] = 1
        note += " GUARD BREAK: intent cancelled, stunned"
    return note

# ==============================================================================
# 2. SETUP TOOL (Fired Automatically Upon Step 1B Lock-In)
# ==============================================================================

def initialize_campaign_save(
    campaign_title: str,
    primary_subgenre: SubgenreKey,
    difficulty_tone: str,
    starting_location: str,
    protagonist: Protagonist,
    starting_day: int = 1,
    starting_time_hhmm: str = "08:30",
    gear: list[Gear] | None = None,
) -> str:
    """
    Creates the initial JSON save file.
    - Call this only after the player confirms the Step 1B recap, which includes any skills
    and details you auto-filled for fields they left blank.
    - List starting gear in protagonist.inventory with equipped=true for anything worn.
    - Describe any item that grants bonuses in `gear`.
    - Format protagonist.currencies as a JSON dict mapping name to int, e.g. {"Copper Coins": 12}.
    """
    _enforce_passive_mp(protagonist.skills)

    state = GameState(
        campaign_title=campaign_title,
        primary_subgenre=primary_subgenre,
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

    _register_gear(state, gear)
    state.protagonist.stat_points = 0
    _start_at_full(state, state.protagonist)
    with _STATE_LOCK:
        filepath = save_state(state, _new_save_path(campaign_title))
    return f"{SAVE_CREATED_PREFIX}{filepath}"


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
                            f" Call manage_quest(action='update', title='{quest.title}', status='Completed') once resolved."
                            f" Completing it pays the listed rewards automatically."
                        )
                    else:
                        alerts.append(f"Quest deadline reached/expired: '{quest.title}'."
                        f" Call manage_quest(action='update', title='{quest.title}', status='Failed') if missed.")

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

        save_state(state, save_path)
        base_msg = f"Clock advanced to Day {state.day}, {state.time_hhmm}."
        return f"{base_msg} Alerts: {' | '.join(alerts)}" if alerts else base_msg


def update_scene_state(
    save_path: SavePathArg,
    current_location: str | None = None,
    mode: Literal["Exploration", "Combat"] | None = None,
    mark_safe_checkpoint: bool = False,
    log_entry: str | None = None,
    difficulty_tone: str | None = None,
) -> str:
    """
    Updates current location, switches between Exploration and Combat modes,
    updates the Last Safe Checkpoint when entering a safe zone, optionally
    appends a major beat to the chronicle_log, and changes the difficulty when
    the player asks for it. Switching to Exploration clears all enemies.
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
            if mode == "Combat":
                state.combat_round = state.combat_round or 1
            else:
                if state.enemies:
                    changes.append(f"Cleared enemies: {', '.join(e.name for e in state.enemies)}")
                state.enemies.clear()
                state.combat_round = 0
        if difficulty_tone:
            state.difficulty_tone = difficulty_tone
            changes.append(f"Difficulty -> {difficulty_tone}")
        if log_entry:
            stamped = f"Day {state.day}, {state.time_hhmm} — {log_entry}"
            state.chronicle_log.append(stamped)
            changes.append("Logged chronicle beat")

        save_state(state, save_path)
        return "; ".join(changes) if changes else "No scene changes applied."


# ==============================================================================
# 4. CHARACTER VITALS, STATS, SKILLS & INVENTORY TOOLS
# ==============================================================================


def tick_status_effects(save_path: str) -> str:
    """Run by the graph once per round. An effect with duration_rounds=1 lasts through the next round."""
    with _STATE_LOCK:
        state = load_state(save_path)
        expired = []
        for char in [state.protagonist, *state.recruited_roster, *state.enemies]:
            for name in list(char.effect_rounds):
                char.effect_rounds[name] -= 1
                if char.effect_rounds[name] < 0:
                    del char.effect_rounds[name]
                    char.status_effects = [e for e in char.status_effects if e.lower() != name]
                    expired.append(f"{char.name}: {name}")
            # Guard refills once the Guard Break stun is over
            if isinstance(char, Enemy) and char.max_guard and char.guard == 0:
                if "stunned" not in (s.lower() for s in char.status_effects):
                    char.guard = char.max_guard
        save_state(state, save_path)
        return f"Expired: {expired}" if expired else "No effects expired."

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
    duration_rounds: int | None = None,
    max_hp_delta: int = 0,
    max_mp_delta: int = 0,
) -> str:
    """
    Modifies HP, MP, XP (with auto level-up), core stats, max HP/MP and status effects
    for the protagonist, a companion or an enemy in the fight.
    - Award XP with xp_gain. This is the only way anyone levels up.
    - Sign rule: SPENDING/DAMAGE is negative (mp_delta=-5, hp_delta=-10); healing is positive.
    - Use mp_delta for MP use outside roll_combat_action (coating a sword, channeling, light).
    - stat_changes, max_hp_delta and max_mp_delta are for PERMANENT changes (boons, curses,
      absorption). VIT also moves max HP and INT max MP. Never use them for gear bonuses
      or level-up stat points. stat_changes can raise at most 3 points per call.
    Enemies at 0 HP are removed. A companion at 0 HP gets a 1-2 hour rescue window.
    """
    
    with _STATE_LOCK:
        state = load_state(save_path)
        char = _find_combatant(state, target_name)
        if not char:
            return f"Tool error: '{target_name}' not found. Tracked: {_tracked_names(state)}."

        changes = {k.strip().upper(): v for k, v in (stat_changes or {}).items()}
        unknown = [k for k in changes if k not in STAT_KEYS]
        if unknown:
            return f"Tool error: unknown stat(s) {unknown}; use {', '.join(STAT_KEYS)}. Nothing was changed."
        gain = sum(v for v in changes.values() if v > 0)
        if isinstance(char, Character) and gain > MAX_STAT_GAIN_PER_CALL:
            return (f"Tool error: stat_changes can raise at most {MAX_STAT_GAIN_PER_CALL} points per call "
                    f"(asked {gain}). Nothing was changed.")
        if mp_delta < 0 and char.mp < abs(mp_delta):
            return f"Action failed: {char.name} has {char.mp} MP, needs {abs(mp_delta)} MP. Nothing was changed."

        notes: list[str] = []

        # Permanent changes first, so healing below uses the new maximums
        if max_hp_delta:
            char.max_hp = max(1, char.max_hp + max_hp_delta)
        if max_mp_delta:
            char.max_mp = max(0, char.max_mp + max_mp_delta)
        for stat, delta in changes.items():
            _change_base_stat(char, stat, delta)
        if changes:
            gear = gear_bonuses(state, char)[0] if isinstance(char, Character) else dict.fromkeys(STAT_KEYS, 0)
            notes.append("Stats: " + ", ".join(f"{k} {char.stats[k] + gear[k]}" for k in changes))

        # HP & MP clamping
        max_hp, max_mp = effective_max(state, char)
        char.hp = max(0, min(max_hp, char.hp + hp_delta))
        char.mp = max(0, min(max_mp, char.mp + mp_delta))
        if hp_delta or max_hp_delta or "VIT" in changes:
            notes.append(f"HP: {char.hp}/{max_hp}")
        if mp_delta or max_mp_delta or "INT" in changes:
            notes.append(f"MP: {char.mp}/{max_mp}")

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
                char.rescue_deadline = ""
                notes.append("Stabilized and back to Active")
        elif isinstance(char, Protagonist) and char.hp == 0:
            notes.append(
                f"PROTAGONIST AT 0 HP! Resolve defeat or respawn at last_safe_checkpoint ('{state.last_safe_checkpoint}')."
            )
            
        # XP & deterministic level-up loop
        if xp_gain > 0 and isinstance(char, Enemy):
            notes.append("XP ignored for enemies")
        elif xp_gain > 0:
            char.xp += xp_gain
            leveled_up = 0
            while char.xp >= char.max_xp:
                char.xp -= char.max_xp
                char.level += 1
                char.max_xp = int(char.max_xp * 1.5)
                char.max_hp += 20
                char.max_mp += 15
                leveled_up += 1
            if leveled_up:
                char.hp, char.mp = effective_max(state, char)
                notes.append(
                    f"LEVEL UP (+{leveled_up}) -> Lv. {char.level} "
                    f"(full: {char.hp} HP, {char.mp} MP)"
                )
                gained = STAT_POINTS_PER_LEVEL * leveled_up
                char.stat_points += gained
                if isinstance(char, Protagonist):
                    next_step = "Only the player can assign them, in the sidebar."
                else:
                    next_step = "Assign them now with allocate_companion_stats to fit their combat style."
                notes.append(f"+{gained} stat points ({char.stat_points} unspent). {next_step}")
            else:
                notes.append(f"XP: {char.xp}/{char.max_xp}")

        # Buffs / Debuffs
        if remove_status_effects:
            drop = {e.lower() for e in remove_status_effects}
            removed = [e for e in char.status_effects if e.lower() in drop]
            if removed:
                notes.append(f"Removed effects: {removed}")
            char.status_effects = [e for e in char.status_effects if e.lower() not in drop]
            for name in drop:
                char.effect_rounds.pop(name, None)
        for effect in add_status_effects or []:
            if effect.lower() not in {e.lower() for e in char.status_effects}:
                char.status_effects.append(effect)
            if duration_rounds:
                char.effect_rounds[effect.lower()] = duration_rounds
            else:
                char.effect_rounds.pop(effect.lower(), None)
        if add_status_effects:
            span = f" for {duration_rounds} round(s)" if duration_rounds else " until cured"
            notes.append(f"Added effects: {add_status_effects}{span}")

        if isinstance(char, Enemy) and char.hp == 0:
            notes.append(_remove_enemy(state, char, "defeated"))

        save_state(state, save_path)
        return f"{char.name} updated — " + " | ".join(notes) if notes else f"{char.name} unchanged."


def manage_skill(
    save_path: SavePathArg,
    target_name: str,
    skill: Skill | None = None,
    level_delta: int = 0,
    remove_skills: list[str] | None = None,
) -> str:
    """
    Adds, updates, levels up or removes Skills on the protagonist or a companion.
    - Learn or change a skill: pass `skill` (its level changes only via level_delta).
    - Lose a skill: pass its name in `remove_skills`.
    - Fuse skills: pass the old names in `remove_skills` and the new one in `skill`.
    Enforces mp_cost = 0 for all Passive skills.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        char = _find_character(state, target_name)
        if not char:
            return f"Character '{target_name}' not found."

        notes: list[str] = []
        if remove_skills:
            owned = {s.name.lower() for s in char.skills}
            missing = [n for n in remove_skills if n.strip().lower() not in owned]
            if missing:
                return f"Tool error: {char.name} does not have {missing}. Nothing was changed."
            drop = {n.strip().lower() for n in remove_skills}
            removed = [s.name for s in char.skills if s.name.lower() in drop]
            char.skills = [s for s in char.skills if s.name.lower() not in drop]
            notes.append(f"Removed skills {removed} from {char.name}.")

        if skill:
            if skill.category == "Passive":
                skill.mp_cost = 0

            for idx, existing in enumerate(char.skills):
                if existing.name.lower() == skill.name.lower():
                    # Copy only fields the model actually sent; level changes only via level_delta
                    changes = skill.model_dump(exclude_unset=True, exclude={"name", "level"})
                    updated = existing.model_copy(update=changes)
                    if level_delta and existing.level > 0:
                        updated.level = max(1, existing.level + level_delta)
                    if updated.category == "Passive":
                        updated.mp_cost = 0
                    char.skills[idx] = updated
                    notes.append(f"Updated skill '{updated.name}' (Lv. {updated.level}, "
                                 f"{updated.category}, {updated.mp_cost} MP) on {char.name}.")
                    break
            else:
                char.skills.append(skill)
                notes.append(f"Added new {skill.category} skill '{skill.name}' ({skill.mp_cost} MP) to {char.name}.")

        if not notes:
            return "No skill change."
        save_state(state, save_path)
        return " ".join(notes)


def manage_inventory_and_currency(
    save_path: SavePathArg,
    add_items: dict[str, int] | None = None,
    remove_items: dict[str, int] | None = None,
    currency_deltas: dict[str, int] | None = None,
    new_rank_title: str | None = None,
    gear: list[Gear] | None = None,
    new_job_class: str | None = None,
    add_titles: list[str] | None = None,
) -> str:
    """
    Adds/removes non-currency items from the protagonist's inventory, updates currencies
    (preventing negative balances), or updates the protagonist's rank_title, job class or titles.
    If anything to remove or spend is missing, the whole call is refused and nothing changes.
    Pass `gear` for any item that grants bonuses (loot, rewards, enchantments, upgrades);
    passing an item again replaces its bonuses.
    add_items/remove_items map item name to quantity, e.g. add_items={"E-Rank Core": 2}.
    Do NOT pass coins, money, or currencies in add_items—record them only in currency_deltas.
    Always call this for ANY currency gain or loss—including Constellation coin
    donations, NPC tips/bribes, market sales, or looted purses. Do NOT use it for quest
    rewards: manage_quest pays those automatically.
    Example for Constellation donations: manage_inventory_and_currency(currency_deltas={"System Coins": 10})
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        p = state.protagonist
        notes: list[str] = []

        if add_items:
            added = _add_items(p.inventory, add_items)
            notes.append(f"Added items: {added}" if added else "No items added.")

        noted = _register_gear(state, gear)
        if noted:
            notes.append(f"Gear bonuses set: {noted}")

        if remove_items:
            removed, missing = {}, []
            for item, qty in remove_items.items():
                if qty <= 0:
                    continue
                key = _find_item(p.inventory, item)
                have = p.inventory[key].quantity if key in p.inventory else 0
                if have < qty:
                    missing.append(f"{item} (have {have}, need {qty})")
                    continue
                p.inventory[key].quantity = have - qty
                if p.inventory[key].quantity == 0:
                    del p.inventory[key]
                removed[key] = qty
            if removed:
                notes.append(f"Removed items: {removed}")
            if missing:
                # Returning before the save discards everything, so nothing is paid or added
                return f"Action failed: not enough in inventory: {missing}. Nothing was changed."

        if currency_deltas:
            for raw, delta in currency_deltas.items():
                currency = find_key(p.currencies, clean_currency_name(raw))
                current = p.currencies.get(currency, 0)
                if current + delta < 0:
                    return (f"Action failed: insufficient {currency}: have {current}, "
                            f"tried to spend {abs(delta)}. Nothing was changed.")
                p.currencies[currency] = current + delta
            notes.append(f"Currencies: {p.currencies}")

        if new_rank_title:
            p.rank_title = new_rank_title
            notes.append(f"Rank/Title -> {new_rank_title}")
        if new_job_class:
            p.job_class = new_job_class
            notes.append(f"Class -> {new_job_class}")
        new_titles = [t for t in add_titles or [] if t not in p.titles]
        if new_titles:
            p.titles.extend(new_titles)
            notes.append(f"Titles gained: {new_titles}")

        save_state(state, save_path)
        return " | ".join(notes) if notes else "No inventory or currency changes."

def manage_equipment(
    save_path: SavePathArg,
    target_name: str,
    equip_items: list[str] | None = None,
    unequip_items: list[str] | None = None,
) -> str:
    """
    Equips or unequips gear. Call this whenever a party member puts on, draws, swaps or removes gear.
    - Protagonist: the item must already be in inventory; this sets its equipped flag.
    - Companion: equipping moves one from the protagonist's inventory into the companion's
      equipped_items; unequipping returns it to the protagonist's inventory.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        char = _find_character(state, target_name)
        if not char:
            return f"Character '{target_name}' not found."
        inventory = state.protagonist.inventory
        notes: list[str] = []

        # Unequip first so a swap frees the old piece before the new one goes on
        for name in unequip_items or []:
            if isinstance(char, Protagonist):
                key = _find_item(inventory, name)
                if key in inventory and inventory[key].equipped:
                    inventory[key].equipped = False
                    notes.append(f"unequipped {key}")
                    continue
            else:
                wanted = clean_item_name(name)
                key = next((g for g in char.equipped_items if find_key({g: 1}, wanted) == g), None)
                if key:
                    char.equipped_items.remove(key)
                    _add_items(inventory, {key: 1})
                    notes.append(f"unequipped {key} (returned to inventory)")
                    continue
            notes.append(f"skipped {name}: not equipped")

        for name in equip_items or []:
            key = _find_item(inventory, name)
            if key not in inventory:
                notes.append(f"skipped {name}: not in inventory")
                continue
            if isinstance(char, Protagonist):
                inventory[key].equipped = True
            else:
                inventory[key].quantity -= 1
                if inventory[key].quantity == 0:
                    del inventory[key]
                char.equipped_items.append(key)
            notes.append(f"equipped {key}")

        save_state(state, save_path)
        max_hp, max_mp = effective_max(state, char)
        return (f"{char.name}: " + ("; ".join(notes) or "no equipment changes.")
                + f" | HP {char.hp}/{max_hp}, MP {char.mp}/{max_mp}")


# ==============================================================================
# 5. PARTY, ROSTER & QUEST TOOLS
# ==============================================================================

def recruit_companion(save_path: SavePathArg, companion: Companion, gear: list[Gear] | None = None) -> str:
    """
    Adds a new Companion to recruited_roster. Enforces 0 MP on their Passive skills
    and automatically benches them (active_party=False) if 4 active slots are already full.
    Put any gear they arrive with in equipped_items, and describe any bonuses in `gear`.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        if any(c.name.lower() == companion.name.lower() for c in state.recruited_roster):
            return f"Companion '{companion.name}' is already in the roster."

        _enforce_passive_mp(companion.skills)
        companion.stat_points = 0

        active_count = sum(1 for c in state.recruited_roster if c.active_party and c.status == "Active")
        benched_note = ""
        if companion.active_party and active_count >= 4:
            companion.active_party = False
            benched_note = " (Active party full at 4/4 — placed in idle roster.)"
        state.recruited_roster.append(companion)
        _register_gear(state, gear)
        _start_at_full(state, companion)
        save_state(state, save_path)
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
                comp.rescue_deadline = ""

        if rescue_deadline is not None:
            comp.rescue_deadline = rescue_deadline

        save_state(state, save_path)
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
    - For action="add": put `title` INSIDE `quest` (e.g., quest={"title": "...",
      "category": "Side", "description": "...", "objectives": [...],
      "currency_rewards": {money}, "item_rewards": {items}}).
      Do NOT pass top-level `title` when adding.
    - For action="update": pass top-level `title` (exact existing quest title) plus
      only the fields changing (`status`, `objectives`, `assigned_members`, `deadline`).
      Do NOT pass `quest` when updating.
    """
    with _STATE_LOCK:
        state = load_state(save_path)

        if action == "add":
            if not quest:
                return "Must provide a Quest object when action='add'."
            if any(q.title.lower() == quest.title.lower() for q in state.quests):
                return f"Quest '{quest.title}' already exists."
            quest.status = "Active"
            state.quests.append(quest)
            save_state(state, save_path)
            return f"Added {quest.category} Quest: '{quest.title}' (Deadline: {quest.deadline or 'None'})."

        # action == "update"
        lookup = (title or (quest.title if quest else "")).strip().lower()
        existing = next((q for q in state.quests if q.title.lower() == lookup), None)
        if not existing:
            return f"Quest '{title or lookup}' not found."

        previous_status = existing.status
        if previous_status == "Completed" and status and status != "Completed":
            return f"Quest '{existing.title}' is already completed and paid; status unchanged."

        reward_note = ""
        if status:
            existing.status = status
            if status == "Completed" and previous_status != "Completed":
                currencies = state.protagonist.currencies
                granted: dict[str, int] = {}
                for raw, amount in existing.currency_rewards.items():
                    if amount > 0:
                        name = find_key(currencies, clean_currency_name(raw))
                        currencies[name] = currencies.get(name, 0) + amount
                        granted[name] = granted.get(name, 0) + amount
                if granted:
                    reward_note += f" | Credited currencies: {granted} (already paid, do NOT add again)"
                added = _add_items(state.protagonist.inventory, existing.item_rewards)
                if added:
                    reward_note += f" | Added items: {added} (already given, do NOT add again)"

        if objectives is not None:
            existing.objectives = objectives
        if assigned_members is not None:
            existing.assigned_members = assigned_members
        if deadline is not None:
            existing.deadline = deadline

        save_state(state, save_path)
        if existing.status == "Completed" and not reward_note:
            reward_note = (
                f" | Listed Rewards: {existing.currency_rewards}, "
                f"items: {existing.item_rewards} (already paid, do NOT add again)"
            )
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
    extra_mp_cost: int = 0,
    tactical_conditions: list[TacticalTag] | None = None,
    target_defense: int = 5,
    elemental_multiplier: float = 1.0,
    element: AttackElement = "physical",
) -> str:
    """
    Deterministically resolves one attack or skill in combat.
    ALWAYS pass all 3 required fields: attacker_name, target_name, and base_power.
    - attacker_name / target_name: exact names of party members or enemies in the saved state.
      Add enemies with spawn_enemies first; unknown names are rejected.
    - base_power: Positive integer skill/attack power (never omit).
    - element: the damage type. Gear bonuses and an enemy's stored weakness (x1.5) apply
      automatically, so never include them in base_power or elemental_multiplier.
    - elemental_multiplier: only for resistance (below 1.0) or a party member's weakness.
    - target_defense: only for party-member targets (raise it for Brace/Parry). Enemies use
      their stored defense.
    - Deducts MP (skill cost + extra_mp_cost), calculates crits from LUK + tactical_conditions,
      applies HP damage, chips enemy Guard on a crit or weakness hit, and removes enemies at 0 HP.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        attacker = _find_combatant(state, attacker_name)
        target = _find_combatant(state, target_name)
        unknown = [n for n, c in ((attacker_name, attacker), (target_name, target)) if c is None]
        if unknown:
            return (
                f"Tool error: {unknown} not in the saved state. Nothing was rolled. "
                f"Tracked: {_tracked_names(state)}. Add new enemies with spawn_enemies."
            )

        mode_note = ""
        if state.mode != "Combat":
            state.mode = "Combat"
            mode_note = " | Mode -> Combat"
        state.combat_round = state.combat_round or 1

        mp_note = ""
        gear_note = ""
        gear_mult = 1.0
        skill_label = ""
        total_cost = max(0, extra_mp_cost)
        if isinstance(attacker, Enemy):
            stat_val = attacker.stats.get(stat_used, 10)
            luk_val = attacker.stats.get("LUK", 10)
            if not attacker.max_mp:  # enemies without an MP pool don't pay
                total_cost = 0
        else:
            bonus, damage = gear_bonuses(state, attacker)
            stat_val = attacker.stats.get(stat_used, 10) + bonus[stat_used]
            luk_val = attacker.stats.get("LUK", 10) + bonus["LUK"]
            pct = damage.get("all", 0) + damage.get(element, 0)
            gear_mult = max(0.0, 1 + pct / 100)
            applied = [f"{bonus[k]:+d} {k}" for k in (stat_used, "LUK") if bonus[k]]
            if pct:
                applied.append(f"{pct:+d}% {element} damage")
            if applied:
                gear_note = f" | Gear: {', '.join(applied)}"

            if skill_name:
                skill = next(
                    (s for s in attacker.skills if s.name.lower() == skill_name.strip().lower()),
                    None,
                )
                if not skill:
                    return f"Tool error: {attacker.name} does not possess skill '{skill_name}'."
                total_cost += 0 if skill.category == "Passive" else skill.mp_cost
                skill_label = f"'{skill.name}'"

        if total_cost > 0:
            if attacker.mp < total_cost:
                reason = skill_label or "freeform mana use"
                return (
                    f"Action failed: {attacker.name} has {attacker.mp} MP, "
                    f"needs {total_cost} MP for {reason}."
                )
            attacker.mp -= total_cost
            mp_note = f" (-{total_cost} MP; {attacker.mp}/{effective_max(state, attacker)[1]} MP left)"

        # 1. Base Crit (LUK-driven, capped at 70%)
        base_crit = min(0.70, 0.05 + (luk_val * 0.01))

        # 2. Scenario / Tactical Crit Bonuses (deduplicated)
        applied_tags: set[str] = set(tactical_conditions or [])
        if any(s.lower() in INCAPACITATED_STATUSES for s in target.status_effects):
            applied_tags.add("Target Stunned")

        tactical_bonus = sum(TACTICAL_CRIT_BONUSES.get(tag, 0) for tag in applied_tags)
        total_crit_chance = min(1.0, base_crit + tactical_bonus)

        # 3. Roll & Damage Math
        variance = random.uniform(0.9, 1.1)
        is_crit = random.random() < total_crit_chance
        crit_mult = 1.5 if is_crit else 1.0

        weak_hit = False
        defense = target_defense
        if isinstance(target, Enemy):
            # The save decides weakness and defense, not the model
            weak_hit = target.weakness == element
            elemental_multiplier = 1.5 if weak_hit else min(elemental_multiplier, 1.0)
            defense = target.defense

        raw_damage = (base_power + (stat_val * 1.5) - defense) * elemental_multiplier * crit_mult * variance * gear_mult
        final_damage = max(1, int(round(raw_damage)))

        target.hp = max(0, target.hp - final_damage)
        target_note = f" | {target.name} HP: {target.hp}/{effective_max(state, target)[0]}"
        if isinstance(target, Enemy):
            if weak_hit:
                target.weakness_discovered = True
                target_note += f" | WEAKNESS HIT ({element} x1.5)"
            if target.hp == 0:
                target_note += " | " + _remove_enemy(state, target, "defeated")
            else:
                guard_note = _chip_guard(target, int(weak_hit) + int(is_crit))
                if guard_note:
                    target_note += f" | {guard_note}"
        elif isinstance(target, Companion) and target.hp == 0 and target.status == "Active":
            target.status = "Unconscious"
            due_total = _to_total_minutes(state.day, state.time_hhmm) + 90
            due_day, due_time = _from_total_minutes(due_total)
            target.rescue_deadline = f"Day {due_day}, {due_time}"
            target_note += f" (UNCONSCIOUS! Rescue window until {target.rescue_deadline})"
        elif isinstance(target, Protagonist) and target.hp == 0:
            target_note += f" (PROTAGONIST AT 0 HP! Resolve defeat or respawn at '{state.last_safe_checkpoint}'.)"

        save_state(state, save_path)

        crit_tag = " [CRITICAL HIT!]" if is_crit else ""
        skill_tag = f" using '{skill_name}'" if skill_name else ""
        tactics_note = f" | Tactics: {', '.join(sorted(applied_tags))}" if applied_tags else ""
        return (
            f"[Combat Roll] {attacker_name} attacks {target_name}{skill_tag}{mp_note} -> "
            f"{final_damage} DMG{crit_tag} "
            f"(Crit Chance: {int(round(total_crit_chance * 100))}%{tactics_note}).{target_note}{gear_note}{mode_note}"
        )

def roll_stat_check(
    save_path: SavePathArg,
    target_name: str,
    stat_used: Literal["STR", "AGI", "VIT", "INT", "LUK"],
    dc: int,
    action_label: str,
    check_type: Literal["Check", "Save"] = "Check",
    skill_name: str | None = None,
    context_bonus: int = 0,
    roll_mode: Literal["normal", "advantage", "disadvantage"] = "normal",
) -> str:
    """
    Deterministically resolves an RPG stat check or saving throw (1d20 + Stat Mod
    + Skill Bonus + Context Bonus vs. DC) using the character's live stats.
    - Works for both out-of-combat DC checks (Stealth, Appraise, Persuade, Lockpick)
      and in-combat maneuvers/saves (Inspect, Feint, Dodge, Parry, VIT/INT/AGI/LUK saves).
    - Returns a formatted [System: ...] roll line to echo verbatim in narration.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        char = _find_character(state, target_name)
        if not char:
            return f"Character '{target_name}' not found."

        dc = max(1, dc)
        gear_stat = gear_bonuses(state, char)[0][stat_used]
        stat_val = char.stats.get(stat_used, 10) + gear_stat
        stat_mod = stat_val // 2

        # Skill bonus aligned to Skill.level (0 = Unique/Unlevelable -> +10)
        skill_bonus = 0
        skill_note = ""
        if skill_name and skill_name.strip().lower() != "none":
            skill = next(
                (s for s in char.skills if s.name.lower() == skill_name.strip().lower()),
                None,
            )
            if skill:
                if skill.level == 0:
                    skill_bonus = 10
                else:
                    skill_bonus = skill.level
                skill_note = f" + {skill_bonus} ({skill.name})"
            else:
                skill_note = f" + 0 ('{skill_name}' not owned)"

        # Roll 1d20 (or 2d20 for advantage/disadvantage)
        if roll_mode == "advantage":
            r1, r2 = random.randint(1, 20), random.randint(1, 20)
            raw_roll = max(r1, r2)
            roll_display = f"{raw_roll} [Adv: {r1}, {r2}]"
        elif roll_mode == "disadvantage":
            r1, r2 = random.randint(1, 20), random.randint(1, 20)
            raw_roll = min(r1, r2)
            roll_display = f"{raw_roll} [Dis: {r1}, {r2}]"
        else:
            raw_roll = random.randint(1, 20)
            roll_display = str(raw_roll)

        if raw_roll == 20:
            roll_display += " (Nat 20)"
        elif raw_roll == 1:
            roll_display += " (Nat 1)"

        total = raw_roll + stat_mod + skill_bonus + context_bonus
        margin = total - dc

        if raw_roll == 20 or (raw_roll != 1 and margin >= 10):
            outcome = "CRITICAL SUCCESS"
        elif raw_roll == 1 or margin < 0:
            outcome = "FAILURE"
        elif margin >= 5:
            outcome = "SUCCESS"
        else:
            outcome = "NEAR Success (Success at a Cost)"

        stat_sign = "+" if stat_mod >= 0 else "-"
        stat_part = f" {stat_sign} {abs(stat_mod)} ({stat_used}{f' {stat_val}, gear {gear_stat:+d}' if gear_stat else ''})"

        ctx_part = ""
        if context_bonus != 0:
            ctx_sign = "+" if context_bonus > 0 else "-"
            ctx_part = f" {ctx_sign} {abs(context_bonus)} (Context)"

        return (
            f"[System: {char.name} | {stat_used} {check_type} ({action_label}) — "
            f"Rolled {roll_display}{stat_part}{skill_note}{ctx_part} = "
            f"{total} vs. DC {dc} -> {outcome}]"
        )    


# ==============================================================================
# 7. ENEMY & STAT POINT TOOLS
# ==============================================================================

def spawn_enemies(save_path: SavePathArg, enemies: list[Enemy]) -> str:
    """
    Puts enemies into the fight and switches to Combat. Call it the moment a fight, ambush
    or duel begins, BEFORE the first attack roll, and again for summons or reinforcements.
    - Give each enemy a unique name ("Goblin A", "Goblin B").
    - A swarm is one entry with `count` and a shared HP pool.
    - Set level, rank, tier, max_hp, stats, defense, weakness, range and the telegraphed intent.
    """
    if not enemies:
        return "Tool error: pass at least one enemy."
    with _STATE_LOCK:
        state = load_state(save_path)
        party = {"protagonist", "player", state.protagonist.name.lower(),
                 *(c.name.lower() for c in state.recruited_roster)}
        present = {e.name.lower() for e in state.enemies}
        taken = party | present
        added, skipped = [], []
        for enemy in enemies:
            name = enemy.name.strip()
            if not name or name.lower() in party or name.lower() in present:
                skipped.append(enemy.name)
                continue
            unique, number = name, 2
            while unique.lower() in taken:  # same name twice in one call
                unique = f"{name} {number}"
                number += 1
            taken.add(unique.lower())
            state.enemies.append(enemy.model_copy(update={"name": unique}))
            added.append(f"{unique} (HP {enemy.hp}/{enemy.max_hp})")
        if not added:
            return f"Tool error: nothing spawned; already in the fight or a party name: {skipped}."
        state.mode = "Combat"
        state.combat_round = state.combat_round or 1
        save_state(state, save_path)
        note = f"Spawned: {', '.join(added)}. Use these exact names. Mode: Combat."
        if skipped:
            note += f" Skipped (already present or a party name): {skipped}."
        return note


def update_enemy(save_path: SavePathArg, updates: list[EnemyUpdate]) -> str:
    """
    Changes enemies that are in the fight. One call can cover all of them.
    - Set intent and range each round.
    - guard_damage: 1-2 after a successful stagger, trip, bash or bind check.
    - weakness_discovered: when an Inspect check or lore reveals it.
    - outcome: removes an enemy that is captured, fled, surrendered, or slain without an
      attack roll.
    HP and status changes go through update_character_vitals instead.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        notes: list[str] = []
        found = False
        for update in updates:
            enemy = _find_enemy(state, update.name)
            if not enemy:
                notes.append(f"'{update.name}' is not in the fight")
                continue
            found = True
            if update.outcome:
                notes.append(_remove_enemy(state, enemy, update.outcome))
                continue
            changed = []
            for field in ("range", "defense", "phase", "count", "intent"):
                value = getattr(update, field)
                if value is not None:
                    setattr(enemy, field, value)
                    changed.append(f"{field} {value}")
            if update.weakness_discovered:
                enemy.weakness_discovered = enemy.weakness is not None
                changed.append(f"weakness: {enemy.weakness or 'none'}")
            guard_note = _chip_guard(enemy, update.guard_damage)  # after intent: a break cancels it
            if guard_note:
                changed.append(guard_note)
            notes.append(f"{enemy.name}: {', '.join(changed) or 'no change'}")
        if not found:
            return f"Tool error: {'; '.join(notes) or 'no updates given'}. Tracked: {_tracked_names(state)}."
        save_state(state, save_path)
        return " | ".join(notes)


def _spend_stat_points(state: GameState, char: Character, spend: dict[str, int]) -> tuple[bool, str]:
    """Moves unspent points into stats. Returns (changed, message)."""
    total = sum(spend.values())
    if min(spend.values()) < 0 or total <= 0:
        return False, "Tool error: give a positive number of points to add to at least one stat."
    if total > char.stat_points:
        return False, (f"Action failed: {char.name} has {char.stat_points} unspent point(s), "
                       f"tried to spend {total}. Nothing was changed.")
    for stat, points in spend.items():
        if points:
            _change_base_stat(char, stat, points)
    char.stat_points -= total
    max_hp, max_mp = effective_max(state, char)
    added = ", ".join(f"+{v} {k}" for k, v in spend.items() if v)
    return True, (f"{char.name} allocated {added}. Unspent: {char.stat_points} | "
                  f"HP {char.hp}/{max_hp}, MP {char.mp}/{max_mp}")


def allocate_stat_points(
    save_path: str,
    STR: int = 0,
    AGI: int = 0,
    VIT: int = 0,
    INT: int = 0,
    LUK: int = 0,
) -> str:
    """
    Spends the PROTAGONIST's points. Called by the app's sidebar only; it is deliberately
    left out of GAMEPLAY_TOOLS so the model cannot call it.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        spend = {"STR": STR, "AGI": AGI, "VIT": VIT, "INT": INT, "LUK": LUK}
        changed, message = _spend_stat_points(state, state.protagonist, spend)
        if changed:
            save_state(state, save_path)
        return message


def allocate_companion_stats(
    save_path: SavePathArg,
    companion_name: str,
    STR: int = 0,
    AGI: int = 0,
    VIT: int = 0,
    INT: int = 0,
    LUK: int = 0,
) -> str:
    """
    Spends a COMPANION's unspent level-up stat points. You choose where they go, to fit
    the companion's combat style and personality. Each value is the number of points to ADD;
    spend all of them. Each VIT point adds max HP and each INT point adds max MP.
    The protagonist's points can only be assigned by the player, in the app.
    """
    with _STATE_LOCK:
        state = load_state(save_path)
        query = companion_name.strip().lower()
        companion = next((c for c in state.recruited_roster if c.name.lower() == query), None)
        if not companion:
            names = ", ".join(c.name for c in state.recruited_roster) or "none"
            return f"Tool error: '{companion_name}' is not a companion. Companions: {names}."
        spend = {"STR": STR, "AGI": AGI, "VIT": VIT, "INT": INT, "LUK": LUK}
        changed, message = _spend_stat_points(state, companion, spend)
        if changed:
            save_state(state, save_path)
        return message


def get_details(
    save_path: SavePathArg,
    topic: Literal["character", "gear", "quests", "chronicle"],
    name: str | None = None,
) -> str:
    """
    Read-only. Returns details left out of the Current Game State block. Call it before you
    use or describe one of them; never guess.
    - character: appearance, backstory, personality and skill descriptions of `name`.
    - gear: what each item with bonuses grants (`name` for one item).
    - quests: completed and failed quests (`name` for one quest).
    - chronicle: the story log, including older entries.
    """
    with _STATE_LOCK:
        state = load_state(save_path)

    if topic == "character":
        char = _find_character(state, name or "protagonist")
        if not char:
            return f"Tool error: '{name}' is not a party member. Enemies are already shown in the state block."
        data = char.model_dump(mode="json", include={
            "name", "age", "gender", "race", "appearance", "origin_backstory",
            "personality_goal", "combat_style", "skills",
        })
    elif topic == "gear":
        catalog = state.gear_catalog
        if name:
            key = find_key(catalog, clean_item_name(name))
            if key not in catalog:
                return f"'{name}' grants no bonuses."
            catalog = {key: catalog[key]}
        data = {item: describe_gear(gear) for item, gear in catalog.items()}
    elif topic == "quests":
        if name:
            wanted = [q for q in state.quests if q.title.lower() == name.strip().lower()]
        else:
            wanted = [q for q in state.quests if q.status != "Active"]
        data = [q.model_dump(mode="json") for q in wanted]
    else:
        data = state.chronicle_log[-40:]

    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


# ==============================================================================
# 8. TOOL REGISTRIES FOR AGENT BINDING (Phase 3)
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
    manage_equipment,
    recruit_companion,
    update_companion_status,
    manage_quest,
    roll_combat_action,
    roll_stat_check,
    spawn_enemies,
    update_enemy,
    allocate_companion_stats,
    get_details,
]
