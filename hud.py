"""Builds the combat HUD from the saved state, so its numbers never come from the model."""
from models import Character, Enemy, GameState
from tools import effective_max

BAR_WIDTH = 10


def _hp_bar(current: int, maximum: int) -> str:
    filled = round(BAR_WIDTH * current / maximum) if maximum > 0 else 0
    if current > 0:
        filled = max(1, filled)  # anything alive shows at least one block
    filled = max(0, min(BAR_WIDTH, filled))
    return f"HP: {'█' * filled}{'░' * (BAR_WIDTH - filled)} {current}/{maximum}"


def _enemy_line(enemy: Enemy) -> str:
    rank = " ".join(x for x in (enemy.rank, "" if enemy.tier == "Regular" else enemy.tier) if x)
    info = " | ".join(x for x in (f"Lv. {enemy.level}", rank, enemy.range) if x)
    count = f" x{enemy.count}" if enemy.count > 1 else ""
    parts = [f"[{enemy.name}{count} ({info})] {_hp_bar(enemy.hp, enemy.max_hp)}"]
    if enemy.max_guard:
        parts.append(f"Guard: {enemy.guard}/{enemy.max_guard}")
    if enemy.weakness and enemy.weakness_discovered:
        parts.append(f"Weak: {enemy.weakness.title()}")
    if enemy.tier == "Boss":
        parts.append(f"Phase {enemy.phase}")
    if enemy.status_effects:
        parts.append(f"Status: {', '.join(enemy.status_effects)}")
    if enemy.intent:
        parts.append(f"Intent: {enemy.intent}")
    return " | ".join(parts)


def _party_line(state: GameState, char: Character, prefix: str = "") -> str:
    max_hp, max_mp = effective_max(state, char)
    status = ", ".join(char.status_effects) or "None"
    return (f"[{prefix}{char.name} (Lv. {char.level})] {_hp_bar(char.hp, max_hp)} "
            f"| MP: {char.mp}/{max_mp} | Status: {status}")


def build_combat_hud(state: GameState) -> str:
    """One line per enemy, then the protagonist and companions. Empty outside combat."""
    if state.mode != "Combat" or not state.enemies:
        return ""
    lines = [_enemy_line(enemy) for enemy in state.enemies]
    lines.append(_party_line(state, state.protagonist))
    for comp in state.recruited_roster:
        if comp.status == "Unconscious":
            deadline = f" | Unconscious, rescue by {comp.rescue_deadline}" if comp.rescue_deadline else ""
            lines.append(_party_line(state, comp, "Ally: ") + deadline)
        elif comp.status == "Active" and comp.active_party:
            lines.append(_party_line(state, comp, "Ally: "))
    return "\n".join(lines)
