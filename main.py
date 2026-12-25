import sys
import uuid
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from graph import build_graph
from tools import list_saves, load_state

# Prevent rare Windows terminal crashes on em-dashes or curly quotes from LLM output
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

RECURSION_LIMIT = 12


def _extract_text(content: Any) -> str:
    """Normalizes string or block-list AIMessage content into plain text."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif (
                isinstance(block, dict)
                and block.get("type") in (None, "text")
                and "text" in block
            ):
                parts.append(str(block["text"]))
        return "\n".join(p for p in parts if p).strip()
    return str(content).strip()


def _select_campaign() -> str | None:
    """Prompts the user to start a new campaign or resume an existing JSON save."""
    saves = list_saves()

    print("\n=== Chronicle Weaver CLI ===")
    print("[0] Start a New Chronicle")

    for idx, path in enumerate(saves, start=1):
        try:
            s = load_state(path)
            print(
                f"[{idx}] {s.campaign_title} "
                f"({s.primary_subgenre} | Day {s.day}, {s.time_hhmm} | "
                f"{s.protagonist.name} Lv.{s.protagonist.level})"
            )
        except Exception as exc:
            print(f"[{idx}] {path} (unreadable save: {exc})")

    while True:
        choice = input("\nSelect an option [0]: ").strip()
        if choice == "" or choice == "0":
            return None
        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(saves):
                return saves[num - 1]
        print("Invalid selection. Enter a number from the list.")


def _print_status(save_path: str | None) -> None:
    """Prints a compact readout of the persisted GameState JSON."""
    if not save_path:
        print("\n[System: No save file yet — finish Step 1B character lock-in to initialize.]\n")
        return

    try:
        state = load_state(save_path)
    except Exception as exc:
        print(f"\n[System: Could not load save '{save_path}': {exc}]\n")
        return

    p = state.protagonist
    hybrid = (
        f" + {', '.join(state.imported_mechanisms)}"
        if state.imported_mechanisms
        else ""
    )

    print("\n--- Character & World Status ---")
    print(f"Chronicle : {state.campaign_title} ({state.primary_subgenre}{hybrid})")
    print(f"Tone/Mode : {state.difficulty_tone} | {state.mode}")
    print(
        f"Clock     : Day {state.day}, {state.time_hhmm} | "
        f"Location: {state.current_location} (Safe: {state.last_safe_checkpoint})"
    )
    print(
        f"Hero      : {p.name} [{p.rank_title}] — Lv.{p.level} "
        f"| XP {p.xp}/{p.max_xp} | HP {p.hp}/{p.max_hp} | MP {p.mp}/{p.max_mp}"
    )
    stats_str = " ".join(f"{k}:{v}" for k, v in p.stats.items())
    print(f"Stats     : {stats_str}")

    if p.status_effects:
        print(f"Effects   : {', '.join(p.status_effects)}")
    if p.currencies:
        cur_str = ", ".join(f"{k}: {v}" for k, v in p.currencies.items())
        print(f"Currencies: {cur_str}")
    if p.skills:
        skill_parts = [
            f"{sk.name} ({'Unique' if sk.level == 0 else f'Lv.{sk.level}'}, "
            f"{sk.category}, {sk.mp_cost} MP)"
            for sk in p.skills
        ]
        print(f"Skills    : {' | '.join(skill_parts)}")
    if p.inventory:
        print(f"Inventory : {', '.join(p.inventory)}")

    active_party = [c for c in state.recruited_roster if c.active_party and c.status == "Active"]
    other_roster = [c for c in state.recruited_roster if c not in active_party]
    if active_party:
        party_str = "; ".join(
            f"{c.name} (Lv.{c.level}, HP {c.hp}/{c.max_hp}, Bond {c.bond_trust})"
            for c in active_party
        )
        print(f"Party ({len(active_party)}/4): {party_str}")
    if other_roster:
        other_str = "; ".join(
            f"{c.name} [{c.status}"
            f"{f', Rescue: {c.rescue_deadline}' if c.rescue_deadline else ''}]"
            for c in other_roster
        )
        print(f"Roster    : {other_str}")

    active_quests = [q for q in state.quests if q.status == "Active"]
    if active_quests:
        print("Quests    :")
        for q in active_quests:
            due = f" | Due: {q.deadline}" if q.deadline else ""
            assigned = f" | Assigned: {', '.join(q.assigned_members)}" if q.assigned_members else ""
            print(f"  - [{q.category}] {q.title}{due}{assigned}")

    if state.chronicle_log:
        print("Recent Log:")
        for entry in state.chronicle_log[-3:]:
            print(f"  * {entry}")
    print("--------------------------------\n")


def _print_help() -> None:
    print(
        "\nCommands:\n"
        "  /status  Show live character sheet, clock, party, and active quests\n"
        "  /debug   Toggle printing tool calls and tool outputs per turn\n"
        "  /help    Show this command list\n"
        "  /quit    Exit the CLI session\n"
    )


def _run_turn(
    app: Any,
    config: dict[str, Any],
    user_text: str,
    save_path: str | None,
    first_turn: bool,
    seen_count: int,
    show_debug: bool,
) -> tuple[str | None, int, bool]:
    """Invokes the LangGraph agent for one turn and prints narration (plus optional tool traces)."""
    inputs: dict[str, Any] = {"messages": [HumanMessage(content=user_text)]}
    if first_turn:
        inputs["save_path"] = save_path

    try:
        result = app.invoke(inputs, config=config)
    except Exception as exc:
        print(f"\n[Error during GM turn: {exc}]\n")
        return save_path, seen_count, False

    messages = result.get("messages", [])
    new_messages = messages[seen_count:] if len(messages) >= seen_count else messages
    new_seen_count = len(messages)

    if show_debug:
        for msg in new_messages:
            if isinstance(msg, AIMessage) and msg.tool_calls:
                for call in msg.tool_calls:
                    print(f"[Tool Call -> {call['name']}] {call['args']}")
            elif isinstance(msg, ToolMessage):
                print(f"[Tool Result <- {msg.name}] {msg.content}")

    reply = ""
    for msg in reversed(new_messages):
        if isinstance(msg, AIMessage):
            text = _extract_text(msg.content)
            if text:
                reply = text
                break

    print(f"\n{reply or '[No narrative output returned.]'}\n")

    updated_save_path = result.get("save_path", save_path)
    if updated_save_path and updated_save_path != save_path:
        print(f"[System: Active save linked -> {updated_save_path}]\n")

    return updated_save_path, new_seen_count, True


def main() -> None:
    save_path = _select_campaign()
    app = build_graph(checkpointer=MemorySaver())
    thread_id = f"cli-{uuid.uuid4().hex[:8]}"
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": RECURSION_LIMIT,
    }

    show_debug = False
    first_turn = True
    seen_count = 0

    print("\nType /help for commands, /status to inspect your save, or /quit to exit.")

    if save_path:
        _print_status(save_path)
        opening_prompt = (
            "I am resuming my saved campaign. Briefly recap where we left off using "
            "the current saved state and prompt me for my next action without advancing "
            "time or mutating state."
        )
    else:
        opening_prompt = "Start a new Chronicle Weaver campaign with Step 1A setup."

    save_path, seen_count, ok = _run_turn(
        app, config, opening_prompt, save_path, first_turn, seen_count, show_debug
    )
    if ok:
        first_turn = False

    while True:
        try:
            user_input = input("You > ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nExiting Chronicle Weaver.")
            break

        if not user_input:
            continue

        cmd = user_input.lower()
        if cmd in ("/quit", "/exit"):
            print("Exiting Chronicle Weaver.")
            break
        if cmd == "/help":
            _print_help()
            continue
        if cmd == "/status":
            _print_status(save_path)
            continue
        if cmd == "/debug":
            show_debug = not show_debug
            print(f"\n[System: Debug tool trace {'ON' if show_debug else 'OFF'}]\n")
            continue

        save_path, seen_count, ok = _run_turn(
            app, config, user_input, save_path, first_turn, seen_count, show_debug
        )
        if ok:
            first_turn = False

    if save_path:
        print(f"Latest state saved at: {save_path}")


if __name__ == "__main__":
    main()