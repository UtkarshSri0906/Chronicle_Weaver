from pathlib import Path
from typing import Annotated, Literal, TypedDict
from uuid import uuid4
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from llm import get_bound_llm, get_structured_turn_llm
from models import TurnResponse
from prompt_builder import build_system_prompt
from tools import (
    GAMEPLAY_TOOLS,
    SETUP_TOOLS,
    _STATE_LOCK,
    SAVE_CREATED_PREFIX,
    load_state,
    save_state,
    tick_status_effects,
)

SETUP_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in SETUP_TOOLS]
GAMEPLAY_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in GAMEPLAY_TOOLS]
TOOL_MAP = {t.name: t for t in SETUP_TOOL_OBJS + GAMEPLAY_TOOL_OBJS}


def _message_text(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content.strip()
    return "".join(
        b if isinstance(b, str) else str(b.get("text", "")) for b in content
    ).strip()


def _turn_counts_as_round(messages: list[AnyMessage], mode: str) -> bool:
    """OOC turns never count. In combat, only turns that rolled dice count."""
    rolled = False
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            if _message_text(msg).upper().startswith("OOC:"):
                return False
            break
        if isinstance(msg, ToolMessage) and msg.name in ("roll_combat_action", "roll_stat_check"):
            # Only rolls that happened count; refused calls don't advance the round
            rolled = rolled or str(msg.content).startswith(("[Combat Roll]", "[System:"))
    return rolled or mode != "Combat"


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    save_path: str | None
    finalized_turn: bool
    sync_note: str


PAST_TURNS_SENT = 6


def _trim_messages(messages: list[AnyMessage], past_turns: int = PAST_TURNS_SENT) -> list[AnyMessage]:
    """
    Builds the history the model sees: the last few finished turns as player message +
    final reply only, then the whole current turn with its tool calls. It always starts
    on a HumanMessage, and the stored messages are not changed.
    """
    starts = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not starts:
        return list(messages)

    history: list[AnyMessage] = []
    for begin, end in list(zip(starts, starts[1:]))[-past_turns:]:
        reply = next(
            (
                m for m in reversed(messages[begin + 1:end])
                if isinstance(m, AIMessage) and not m.tool_calls and _message_text(m)
            ),
            None,
        )
        if reply:
            history += [messages[begin], reply]
    return history + list(messages[starts[-1]:])


def _opening_scene_pending(messages: list[AnyMessage]) -> bool:
    """True from the moment the save is created until the GM has replied with Turn 1."""
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and not msg.tool_calls and _message_text(msg):
            return False
        if isinstance(msg, ToolMessage) and msg.name == "initialize_campaign_save":
            if str(msg.content).startswith(SAVE_CREATED_PREFIX):
                return True
    return False


def gm_node(state: AgentState) -> dict:
    save_path = state.get("save_path")
    system_prompt = build_system_prompt(save_path, _opening_scene_pending(state["messages"]))
    tools = GAMEPLAY_TOOL_OBJS if save_path else SETUP_TOOL_OBJS
    prompt_messages = [SystemMessage(content=system_prompt)] + _trim_messages(state["messages"])
    response = get_bound_llm(tools).invoke(prompt_messages)
    return {"messages": [response]}


def custom_tool_node(state: AgentState) -> dict:
    """Executes tool calls sequentially, injects save_path, and handles setup handoff."""
    last_msg = state["messages"][-1]
    tool_calls = getattr(last_msg, "tool_calls", None) or []
    current_save_path = state.get("save_path")
    tool_messages: list[ToolMessage] = []

    for call in tool_calls:
        name = call["name"]
        args = {k: v for k, v in (call.get("args") or {}).items() if v is not None}
        call_id = call["id"]

        # 1. Phase-aware allowlist (prevents setup resets & premature gameplay calls)
        active_tools = GAMEPLAY_TOOL_OBJS if current_save_path else SETUP_TOOL_OBJS
        active_names = {t.name for t in active_tools}
        if name not in active_names:
            allowed = ", ".join(sorted(active_names))
            tool_messages.append(
                ToolMessage(
                    content=(
                        f"Tool error: '{name}' is not available in the current phase. "
                        f"Allowed tools: {allowed}."
                    ),
                    name=name,
                    tool_call_id=call_id,
                )
            )
            continue

        # 2. Inject save_path for gameplay tools (hidden from the LLM schema)
        if name != "initialize_campaign_save":
            args["save_path"] = current_save_path

        # 2b. Prevent duplicate campaign initialization from overwriting an active save
        if name == "initialize_campaign_save" and current_save_path is not None:
            tool_messages.append(
                ToolMessage(
                    content="Skipped duplicate initialize_campaign_save (campaign already initialized).",
                    name=name,
                    tool_call_id=call_id,
                )
            )
            continue

        # 2c. Normalize common manage_quest argument placements
        if name == "manage_quest":
            if args.get("action") == "add" and isinstance(args.get("quest"), dict):
                if not args["quest"].get("title") and args.get("title"):
                    args["quest"]["title"] = args.pop("title")
            elif args.get("action") == "update" and isinstance(args.get("quest"), dict):
                q_obj = args.pop("quest")
                if not args.get("title") and q_obj.get("title"):
                    args["title"] = q_obj["title"]
            if isinstance(args.get("objectives"), str):
                args["objectives"] = [args["objectives"]]

        # 3. Validate & execute sequentially; return errors with targeted retry hints
        try:
            result = TOOL_MAP[name].invoke(args)
            content = str(result)

            # Switch phase from Setup -> Gameplay immediately after Step 1B save succeeds
            if name == "initialize_campaign_save":
                current_save_path = content.removeprefix(SAVE_CREATED_PREFIX)
        except Exception as exc:
            hint = ""
            if name == "initialize_campaign_save":
                hint = (
                    " Retry with ALL required keys: campaign_title, primary_subgenre, "
                    "difficulty_tone, starting_location, and protagonist."
                )
            elif name == "roll_combat_action":
                hint = (
                    " Retry roll_combat_action with ALL required fields: "
                    "attacker_name, target_name, base_power (int), and stat_used "
                    "('STR', 'AGI', or 'INT')."
                )
            elif name == "spawn_enemies":
                hint = " Retry with enemies=[{name, level, max_hp, ...}]; every enemy needs a name."
            elif name == "update_enemy":
                hint = " Retry with updates=[{name, ...changed fields}]."
            elif name == "manage_quest":
                hint = (
                    " Retry manage_quest: use action='add' with quest={title, ...} "
                    "or action='update' with top-level title='<exact title>'."
                )
            content = f"Tool error in '{name}': {exc}{hint}"

        tool_messages.append(
            ToolMessage(
                content=content,
                name=name,
                tool_call_id=call_id,
            )
        )

    return {
        "messages": tool_messages,
        "save_path": current_save_path,
    }


def finalize_turn_node(state: AgentState) -> dict:
    """
    Bookkeeping pass after the GM replies. Everything comes from the saved state: it ends
    combat when no enemies are left, counts down timed effects and advances the round.
    The model is only called again if the GM reply was empty.
    """
    save_path = state.get("save_path")
    messages = state.get("messages") or []
    draft = messages[-1]
    sync_notes: list[str] = []
    update: dict = {"finalized_turn": True}

    if not _message_text(draft):
        history = list(_trim_messages(messages))
        history.pop()
        instruction = "Return a TurnResponse JSON object with the missing GM reply in `narration`."
        prompt_messages = [
            SystemMessage(content=f"{build_system_prompt(save_path, _opening_scene_pending(messages))}\n\n{instruction}"),
            *history,
            HumanMessage(content="The GM reply for this turn is empty. Write it now."),
        ]
        try:
            parsed = get_structured_turn_llm(TurnResponse).invoke(prompt_messages)
        except Exception as exc:
            parsed = None
            sync_notes.append(f"Reply retry failed: {exc}")
        if parsed and parsed.narration:
            # Same id, so this replaces the empty reply instead of adding a second one
            update["messages"] = [AIMessage(content=parsed.narration, id=draft.id)]

    if save_path:
        with _STATE_LOCK:
            game_state = load_state(save_path)
            if game_state.mode == "Combat" and not game_state.enemies:
                game_state.mode = "Exploration"
                game_state.combat_round = 0
                save_state(game_state, save_path)
                sync_notes.append("Mode -> Exploration (no enemies left)")
            mode = game_state.mode

        if _turn_counts_as_round(messages, mode):
            expired = tick_status_effects(save_path)
            if expired.startswith("Expired"):
                sync_notes.append(expired)
            if mode == "Combat":
                with _STATE_LOCK:
                    game_state = load_state(save_path)
                    game_state.combat_round += 1
                    save_state(game_state, save_path)

    update["sync_note"] = " | ".join(sync_notes)
    return update


def should_continue(
    state: AgentState,
) -> Literal["tools", "finalize", "__end__"]:
    messages = state.get("messages") or []
    if not messages:
        return END

    last_msg = messages[-1]
    tool_calls = getattr(last_msg, "tool_calls", None) or []
    if tool_calls:
        return "tools"

    save_path = state.get("save_path")
    if not save_path:
        return END

    if not state.get("finalized_turn"):
        return "finalize"

    return END


def build_graph(checkpointer=None):
    """Compiles the Chronicle Weaver LangGraph orchestration loop."""
    workflow = StateGraph(AgentState)
    workflow.add_node("gm", gm_node)
    workflow.add_node("tools", custom_tool_node)
    workflow.add_node("finalize", finalize_turn_node)

    workflow.add_edge(START, "gm")
    workflow.add_conditional_edges(
        "gm",
        should_continue,
        {
            "tools": "tools",
            "finalize": "finalize",
            END: END,
        },
    )
    workflow.add_edge("tools", "gm")
    workflow.add_edge("finalize", END)

    return workflow.compile(checkpointer=checkpointer)

def run_turn(graph, user_text: str, save_path: str | None, config: dict) -> dict:
    """Runs one player turn. If it fails, undoes its changes to the save and chat memory."""
    before = graph.get_state(config).values
    turn_input = {
        "messages": [HumanMessage(content=user_text, id=str(uuid4()))],
        "finalized_turn": False,
        "sync_note": "",
    }
    if save_path:  # never overwrite a remembered save_path with None
        turn_input["save_path"] = save_path
    path = save_path or before.get("save_path")
    snapshot = Path(path).read_bytes() if path and Path(path).exists() else None
    try:
        return graph.invoke(turn_input, config=config)
    except Exception:
        if snapshot is not None:
            with _STATE_LOCK:
                Path(path).write_bytes(snapshot)
            old_ids = {m.id for m in before.get("messages", [])}
            added = [
                RemoveMessage(id=m.id)
                for m in graph.get_state(config).values.get("messages", [])
                if m.id not in old_ids
            ]
            if added:
                graph.update_state(config, {"messages": added}, as_node="finalize")
        raise
