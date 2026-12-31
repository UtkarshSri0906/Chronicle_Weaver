import json
import uuid
from pathlib import Path
from typing import Any

import streamlit as st
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from graph import build_graph, run_turn
from hud import build_combat_hud
from models import Companion, GameState, Protagonist, Quest
from tools import (
    HP_PER_VIT,
    MP_PER_INT,
    SAVES_DIR,
    STAT_KEYS,
    _STATE_LOCK,
    allocate_stat_points,
    describe_gear,
    effective_max,
    find_key,
    gear_bonuses,
    list_saves,
    load_state,
)

# ==============================================================================
# 1. PAGE CONFIG & HELPERS
# ==============================================================================

st.set_page_config(
    page_title="Chronicle Weaver",
    page_icon="📜",
    layout="wide",
    initial_sidebar_state="expanded",
)

STATUS_ICONS: dict[str, str] = {
    "Active": "🟢",
    "Unconscious": "🟠",
    "Captured": "⛓️",
    "Corrupted": "🟣",
    "Deceased": "💀",
}


def _safe_ratio(current: int, maximum: int) -> float:
    if maximum <= 0:
        return 0.0
    return max(0.0, min(1.0, current / maximum))


def _format_skill_level(level: int | None) -> str:
    if level is None or level == 0:
        return "Unique"
    return f"Lv. {level}"


def _format_save_label(save_path: str) -> str:
    path = Path(save_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        title = raw.get("campaign_title") or path.stem
        day = raw.get("day", "?")
        time_hhmm = raw.get("time_hhmm", "")
        return f"{title} (Day {day}, {time_hhmm})" if time_hhmm else str(title)
    except Exception:
        return path.stem.replace("_", " ").title()

def _delete_save(save_path: str) -> bool:
    """Safely deletes a JSON save file inside SAVES_DIR under _STATE_LOCK."""
    target = Path(save_path).resolve()
    saves_root = SAVES_DIR.resolve()
    if saves_root not in target.parents or target.suffix.lower() != ".json":
        raise ValueError(f"Refusing to delete path outside {saves_root}: {save_path}")

    with _STATE_LOCK:
        if not target.exists():
            return False
        target.unlink()
        return True
    
def _extract_text(content: Any) -> str:
    """Normalizes plain strings or Gemini content-block lists into Markdown text."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("text"):
                parts.append(str(block["text"]))
        return "\n".join(parts).strip()
    return str(content).strip() if content is not None else ""


def _extract_turn_output(messages: list[Any]) -> tuple[str, list[dict[str, str]]]:
    """
    Walks backwards through messages from the latest graph result until the
    triggering HumanMessage to collect the final narration and tool outputs.
    """
    turn_messages: list[Any] = []
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        turn_messages.append(msg)
    turn_messages.reverse()

    tool_logs: list[dict[str, str]] = []
    narration = ""

    for msg in turn_messages:
        if isinstance(msg, ToolMessage):
            tool_name = msg.name or "tool"
            tool_result = _extract_text(msg.content)

            # If a previous call to the same tool errored on this turn and
            # this retry succeeded, drop the earlier error from System Actions.
            if not tool_result.startswith("Tool error"):
                tool_logs = [
                    log
                    for log in tool_logs
                    if not (
                        log["name"] == tool_name
                        and log["result"].startswith("Tool error")
                    )
                ]

            tool_logs.append(
                {
                    "name": tool_name,
                    "result": tool_result,
                }
            )
        elif isinstance(msg, AIMessage):
            text = _extract_text(msg.content)
            if text:
                narration = text

    if not narration:
        narration = "(No narrative reply returned—expand tool logs or try again.)"
    return narration, tool_logs


def _init_session_state() -> None:
    if "graph" not in st.session_state:
        st.session_state.graph = build_graph(checkpointer=MemorySaver())
    if "thread_id" not in st.session_state:
        st.session_state.thread_id = str(uuid.uuid4())
    if "save_path" not in st.session_state:
        st.session_state.save_path = None
    if "chat_history" not in st.session_state:
        st.session_state.chat_history = []
    if "queued_prompt" not in st.session_state:
        st.session_state.queued_prompt = None
    if "pending_delete_path" not in st.session_state:
        st.session_state.pending_delete_path = None


def _reset_session(save_path: str | None = None) -> None:
    st.session_state.thread_id = str(uuid.uuid4())
    st.session_state.save_path = save_path
    st.session_state.chat_history = []
    st.session_state.queued_prompt = None
    st.session_state.pending_delete_path = None

# ==============================================================================
# 2. SIDEBAR RENDERERS (Campaign Controls + Live GameState Sheet)
# ==============================================================================


def _gear_label(state: GameState, name: str) -> str:
    gear = state.gear_catalog.get(find_key(state.gear_catalog, name))
    return f"{name} ({describe_gear(gear)})" if gear else name


def _stat_metric(col, key: str, base: int, bonus: int) -> None:
    col.metric(key, base + bonus, delta=f"{bonus:+d} gear" if bonus else None)


def _apply_stat_points(save_path: str, widget_keys: dict[str, str]) -> None:
    """Button callback: runs before the page redraws, so the sheet shows the new numbers."""
    spend = {stat: int(st.session_state.get(key) or 0) for stat, key in widget_keys.items()}
    st.session_state.stat_notice = allocate_stat_points(save_path, **spend)


def _render_stat_allocation(p: Protagonist, save_path: str) -> None:
    st.markdown(f"**Unspent stat points: {p.stat_points}**")
    # The keys change after every level-up or assignment, so the inputs start at 0 again
    keys = {s: f"alloc_{s}_{Path(save_path).stem}_{p.level}_{p.stat_points}" for s in STAT_KEYS}
    with st.form("stat_allocation"):
        columns = [*st.columns(3), *st.columns(3)]
        for column, stat in zip(columns, STAT_KEYS):
            column.number_input(stat, min_value=0, max_value=p.stat_points, step=1, key=keys[stat])
        st.caption(f"Each VIT point adds {HP_PER_VIT} max HP. Each INT point adds {MP_PER_INT} max MP.")
        st.form_submit_button("Assign points", on_click=_apply_stat_points, args=(save_path, keys))


def _show_hud(hud: str) -> None:
    """One wrapped, monospaced line per combatant."""
    st.markdown("  \n".join(f"`{line.replace('`', '')}`" for line in hud.splitlines()))


def _render_companion_card(comp: Companion, state: GameState) -> None:
    icon = STATUS_ICONS.get(comp.status, "⚪")
    label = f"{icon} {comp.name} (Lv. {comp.level}) — {comp.status}"
    with st.expander(label, expanded=(comp.status == "Unconscious")):
        if comp.rescue_deadline:
            st.warning(f"Rescue deadline: {comp.rescue_deadline}")

        st.caption(f"{comp.race} • {comp.combat_style}")
        max_hp, max_mp = effective_max(state, comp)
        st.write(f"HP: **{comp.hp}/{max_hp}**")
        st.progress(_safe_ratio(comp.hp, max_hp))
        st.write(f"MP: **{comp.mp}/{max_mp}**")
        st.progress(_safe_ratio(comp.mp, max_mp))
        if comp.stat_points:
            st.caption(f"Unspent stat points: {comp.stat_points} (the GM assigns these)")
        st.write(f"Bond / Trust: **{comp.bond_trust}/100**")
        st.progress(_safe_ratio(comp.bond_trust, 100))

        if comp.equipped_items:
            st.caption("Equipped: " + ", ".join(_gear_label(state, n) for n in comp.equipped_items))

        if comp.status_effects:
            st.caption("Status: " + ", ".join(comp.status_effects))

        stat_cols = st.columns(5)
        for col, key in zip(stat_cols, ("STR", "AGI", "VIT", "INT", "LUK")):
            _stat_metric(col, key, comp.stats.get(key, 10), gear_bonuses(state, comp)[0][key])

        if comp.skills:
            st.markdown("**Skills**")
            for s in comp.skills:
                cost = f" • {s.mp_cost} MP" if s.category == "Active" else ""
                st.caption(
                    f"- **{s.name}** ({s.category}, {_format_skill_level(s.level)}{cost}): {s.description}"
                )


def _render_quest_card(quest: Quest, expanded: bool = False) -> None:
    with st.expander(f"[{quest.category}] {quest.title}", expanded=expanded):
        if quest.deadline:
            st.warning(f"Deadline: {quest.deadline}")
        st.caption(quest.description)
        if quest.assigned_members:
            st.write("**Assigned:** " + ", ".join(quest.assigned_members))
        if quest.objectives:
            st.markdown("**Objectives**")
            for obj in quest.objectives:
                st.markdown(f"- {obj}")
        if quest.currency_rewards:
            reward_str = ", ".join(f"{k}: {v}" for k, v in quest.currency_rewards.items())
            st.caption(f"Rewards: {reward_str}")
        if quest.item_rewards:
            item_str = ", ".join(f"{k} x{v}" for k, v in quest.item_rewards.items())
            st.caption(f"Item rewards: {item_str}")


def _render_live_sheet(state: GameState, save_path: str) -> None:
    st.markdown(f"### {state.campaign_title}")
    st.caption(f"{state.primary_subgenre} • {state.difficulty_tone}")

    if state.mode == "Combat":
        st.error("⚔️ Mode: Combat")
    else:
        st.info("🧭 Mode: Exploration")

    clock_col, loc_col = st.columns(2)
    clock_col.markdown(f"**World Clock**  \nDay {state.day}, {state.time_hhmm}")
    loc_col.markdown(f"**Location**  \n{state.current_location}")
    st.caption(f"Last Safe Checkpoint: {state.last_safe_checkpoint}")

    hero_tab, party_tab, quest_tab, log_tab = st.tabs(
        ["Hero", "Party", "Quests", "Log"]
    )

    # ---- Hero Tab ----
    with hero_tab:
        p = state.protagonist
        st.markdown(f"**{p.name}** — Lv. {p.level}")
        st.caption(f"{p.rank_title} • {p.race} • {p.gender} • Age {p.age}")
        if p.job_class:
            st.caption(f"Class: {p.job_class}")
        if p.titles:
            st.caption("Titles: " + ", ".join(p.titles))

        max_hp, max_mp = effective_max(state, p)
        st.write(f"HP: **{p.hp}/{max_hp}**")
        st.progress(_safe_ratio(p.hp, max_hp))
        st.write(f"MP: **{p.mp}/{max_mp}**")
        st.progress(_safe_ratio(p.mp, max_mp))
        st.write(f"XP: **{p.xp}/{p.max_xp}**")
        st.progress(_safe_ratio(p.xp, p.max_xp))
        if p.status_effects:
            st.markdown("**Active Effects:** " + ", ".join(p.status_effects))
        
        row1 = st.columns(3)
        row2 = st.columns(2)
        for col, key in zip(row1, ("STR", "AGI", "VIT")):
            _stat_metric(col, key, p.stats.get(key, 10), gear_bonuses(state, p)[0][key])
        for col, key in zip(row2, ("INT", "LUK")):
            _stat_metric(col, key, p.stats.get(key, 10), gear_bonuses(state, p)[0][key])

        if p.stat_points > 0:
            _render_stat_allocation(p, save_path)
        notice = st.session_state.pop("stat_notice", None)
        if notice:
            st.caption(notice)

        

        if p.currencies:
            st.markdown("**Currencies**")
            for currency, amount in p.currencies.items():
                st.write(f"- {currency}: **{amount}**")

        with st.expander(f"Skills ({len(p.skills)})", expanded=False):
            if not p.skills:
                st.caption("No skills recorded yet.")
            for s in p.skills:
                cost = f" • {s.mp_cost} MP" if s.category == "Active" else ""
                st.markdown(
                    f"**{s.name}** `{s.category}` `{_format_skill_level(s.level)}`{cost}"
                )
                st.caption(s.description)
                if s.restriction_or_trigger and s.restriction_or_trigger != "None":
                    st.caption(f"Trigger / Restriction: {s.restriction_or_trigger}")
                st.divider()

        worn = [name for name, item in p.inventory.items() if item.equipped]
        if worn:
            st.markdown("**Equipped:** " + ", ".join(_gear_label(state, n) for n in worn))

        with st.expander(f"Inventory ({sum(i.quantity for i in p.inventory.values())})", expanded=False):
            if not p.inventory:
                st.caption("Inventory empty.")
            for name, item in p.inventory.items():
                tag = " • *equipped*" if item.equipped else ""
                st.markdown(f"- {name} x{item.quantity}{tag}")

        with st.expander("Character Profile", expanded=False):
            st.markdown(f"**Style:** {p.combat_style}")
            st.markdown(f"**Appearance:** {p.appearance}")
            st.markdown(f"**Origin:** {p.origin_backstory}")
            st.markdown(f"**Goal / Personality:** {p.personality_goal}")

    # ---- Party Tab ----
    with party_tab:
        active = [
            c
            for c in state.recruited_roster
            if c.active_party and c.status == "Active"
        ]
        others = [c for c in state.recruited_roster if c not in active]

        st.markdown(f"**Active Party ({len(active)}/4)**")
        if not active:
            st.caption("Solo run — no active companions yet.")
        for comp in active:
            _render_companion_card(comp, state)

        if others:
            st.markdown(f"**Idle / Other Status ({len(others)})**")
            for comp in others:
                _render_companion_card(comp, state)

    # ---- Quests Tab ----
    with quest_tab:
        active_q = [q for q in state.quests if q.status == "Active"]
        closed_q = [q for q in state.quests if q.status != "Active"]

        st.markdown(f"**Active Quests ({len(active_q)})**")
        if not active_q:
            st.caption("No active quests.")
        for q in active_q:
            _render_quest_card(q, expanded=True)

        if closed_q:
            st.markdown(f"**Completed / Failed ({len(closed_q)})**")
            for q in closed_q:
                _render_quest_card(q, expanded=False)

    # ---- Log Tab ----
    with log_tab:
        if not state.chronicle_log:
            st.caption("No chronicle entries yet.")
        for entry in reversed(state.chronicle_log):
            st.caption(f"• {entry}")

    # ---- Save Download ----
    st.divider()
    try:
        raw_json = Path(save_path).read_text(encoding="utf-8")
        st.download_button(
            label="Download Save JSON",
            data=raw_json,
            file_name=Path(save_path).name,
            mime="application/json",
        )
    except OSError:
        pass


def _render_sidebar() -> GameState | None:
    loaded_state: GameState | None = None

    with st.sidebar:
        st.title("📜 Chronicle Weaver")

        col_new, col_recap = st.columns(2)
        if col_new.button("New Campaign"):
            _reset_session(save_path=None)
            st.rerun()

        if st.session_state.save_path:
            if col_recap.button("Recap Scene"):
                st.session_state.queued_prompt = (
                    "OOC: Briefly recap our current location, time, active situation, "
                    "and what choices lie ahead right now."
                )
                st.rerun()

        saves = list_saves()
        if saves:
            with st.expander("Load Saved Campaign", expanded=not bool(st.session_state.save_path)):
                labels = {f"{_format_save_label(p)} · {Path(p).stem}": p for p in saves}
                selected_label = st.selectbox(
                    "Saved Chronicles",
                    options=list(labels.keys()),
                    label_visibility="collapsed",
                )
                selected_path = labels[selected_label]

                # Clear stale confirmation if the user switches dropdown selection.
                if (
                    st.session_state.pending_delete_path
                    and st.session_state.pending_delete_path != selected_path
                ):
                    st.session_state.pending_delete_path = None

                col_load, col_del = st.columns(2)

                if col_load.button("Load Save", key="load_save_btn", use_container_width=True):
                    _reset_session(save_path=selected_path)
                    try:
                        preview = load_state(selected_path)
                        recent = "\n".join(f"- {e}" for e in preview.chronicle_log[-3:])
                        max_hp, max_mp = effective_max(preview, preview.protagonist)
                        st.session_state.chat_history.append(
                            {
                                "role": "assistant",
                                "content": (
                                    f"**[System: Loaded Chronicle — {preview.campaign_title}]**\n\n"
                                    f"- **Clock:** Day {preview.day}, {preview.time_hhmm}\n"
                                    f"- **Location:** {preview.current_location}\n"
                                    f"- **Protagonist:** {preview.protagonist.name} "
                                    f"(Lv. {preview.protagonist.level} • "
                                    f"HP {preview.protagonist.hp}/{max_hp} • "
                                    f"MP {preview.protagonist.mp}/{max_mp})\n\n"
                                    f"{'**Recent Beats:**' + chr(10) + recent if recent else ''}\n\n"
                                    "Type your next action below or click **Recap Scene** to resume with narration."
                                ),
                                "tools": [],
                                "hud": build_combat_hud(preview),
                            }
                        )
                    except Exception as exc:
                        st.error(f"Could not read save file: {exc}")
                    st.rerun()

                if col_del.button("Delete Save", key="delete_save_btn", use_container_width=True):
                    st.session_state.pending_delete_path = selected_path
                    st.rerun()

                if st.session_state.pending_delete_path == selected_path:
                    st.warning(f"Permanently delete **{selected_label}**?")
                    confirm_col, cancel_col = st.columns(2)

                    if confirm_col.button(
                        "Confirm Delete",
                        key="confirm_delete_btn",
                        type="primary",
                        use_container_width=True,
                    ):
                        try:
                            deleted = _delete_save(selected_path)
                        except Exception as exc:
                            st.session_state.pending_delete_path = None
                            st.error(f"Could not delete save: {exc}")
                        else:
                            active_path = st.session_state.save_path
                            is_active = bool(
                                active_path
                                and Path(active_path).resolve() == Path(selected_path).resolve()
                            )
                            if deleted and is_active:
                                _reset_session(save_path=None)
                            else:
                                st.session_state.pending_delete_path = None
                            st.rerun()

                    if cancel_col.button("Cancel", key="cancel_delete_btn", use_container_width=True):
                        st.session_state.pending_delete_path = None
                        st.rerun()

        st.divider()

        save_path = st.session_state.save_path
        if save_path:
            try:
                loaded_state = load_state(save_path)
                _render_live_sheet(loaded_state, save_path)
            except FileNotFoundError:
                st.warning(f"Save file missing: `{save_path}`. Returning to setup view.")
                _reset_session(save_path=None)
            except Exception as exc:
                st.error(f"Failed to load save state: {exc}")
        else:
            st.info(
                "**Setup Phase (Step 1A / 1B)**\n\n"
                "Choose your setting, tone, and starting character in the chat. "
                "Your live Character Sheet and World Clock will appear here automatically "
                "once the chronicle initializes."
            )

    return loaded_state


# ==============================================================================
# 3. MAIN CHAT LOOP & TURN EXECUTION
# ==============================================================================


def _execute_turn(user_text: str) -> None:
    st.session_state.chat_history.append(
        {"role": "user", "content": user_text, "tools": []}
    )
    with st.chat_message("user"):
        st.markdown(user_text)

    with st.chat_message("assistant"):
        with st.spinner("Weaving the chronicle..."):
            try:
                config = {
                    "configurable": {"thread_id": st.session_state.thread_id},
                    "recursion_limit": 24,
                }
                result = run_turn(
                    st.session_state.graph, user_text, st.session_state.save_path, config
                )

                new_save_path = result.get("save_path")
                if new_save_path:
                    st.session_state.save_path = new_save_path

                narration, tool_logs = _extract_turn_output(result.get("messages", []))
                if result.get("sync_note"):
                    tool_logs.append({"name": "state_sync", "result": result["sync_note"]})
                # Kept in the UI only, so old HP values never reach the model
                path = st.session_state.save_path
                hud = build_combat_hud(load_state(path)) if path else ""
                st.session_state.chat_history.append(
                    {
                        "role": "assistant",
                        "content": narration,
                        "tools": tool_logs,
                        "hud": hud,
                    }
                )
            except Exception as exc:
                # Keep the user's message visible and avoid rerunning so the error stays on screen.
                saved = st.session_state.graph.get_state(config).values.get("save_path")
                if st.session_state.save_path:
                    st.session_state.chat_history.pop()
                    st.error(f"Turn failed and was undone: {exc}. Send your action again.")
                elif saved:
                    st.session_state.save_path = saved
                    st.error(f"Your campaign was saved, but the reply failed: {exc}")
                else:
                    st.error(f"Turn failed: {exc}")
                return

    # Rerun immediately so the live sidebar reflects new HP/MP, Clock, Mode, or newly created save.
    st.rerun()


def main() -> None:
    _init_session_state()
    state = _render_sidebar()

    if state:
        st.caption(
            f"**{state.campaign_title}** • Day {state.day}, {state.time_hhmm} • "
            f"{state.current_location} • Mode: **{state.mode}**"
        )
    else:
        st.markdown("## Chronicle Weaver")
        st.caption("Standalone LitRPG / Fantasy System GM")

    if not st.session_state.chat_history and not st.session_state.save_path:
        st.markdown(
            "Start a new campaign below, or load an existing save from the sidebar."
        )
        if st.button("Begin Campaign Setup"):
            st.session_state.queued_prompt = (
                "Begin campaign setup. Pitch the available genres (or recreating a named work) "
                "and the difficulty/tone choices."
            )
            st.rerun()

    for entry in st.session_state.chat_history:
        with st.chat_message(entry["role"]):
            if entry.get("hud"):
                _show_hud(entry["hud"])
            st.markdown(entry["content"])
            tools_used = entry.get("tools") or []
            if tools_used:
                with st.expander(f"System Actions ({len(tools_used)})", expanded=False):
                    for t in tools_used:
                        st.caption(f"**{t['name']}** → {t['result']}")

    queued = st.session_state.queued_prompt
    if queued:
        st.session_state.queued_prompt = None

    user_input = st.chat_input("Speak, act, or answer setup questions...")
    prompt_to_run = queued or user_input

    if prompt_to_run:
        _execute_turn(prompt_to_run)


if __name__ == "__main__":
    main()
