from typing import Annotated, Literal, TypedDict
import re
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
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
    _safe_save_path,
    apply_currency_deltas_to_save,
    load_state,
    save_state,
)

SETUP_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in SETUP_TOOLS]
GAMEPLAY_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in GAMEPLAY_TOOLS]
TOOL_MAP = {t.name: t for t in SETUP_TOOL_OBJS + GAMEPLAY_TOOL_OBJS}

_COMBAT_END_RE = re.compile(
    r"(?:\[System:\s*VICTORY!|\bvictory\b|\bdefeated\b|\bslain\b|\bvanquished\b"
    r"|\bfled\b|\bretreated\b|\bescaped\b|\bstandoff\s+ended\b|\bbattle\s+ended\b)",
    re.IGNORECASE,
)


def _message_text(msg: AnyMessage) -> str:
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("text"):
                parts.append(str(block["text"]))
        return "\n".join(parts)
    return str(content or "")


def _turn_called_scene_exit(messages: list[AnyMessage]) -> bool:
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        if isinstance(msg, ToolMessage) and msg.name == "update_scene_state":
            text = _message_text(msg)
            if "Mode -> Exploration" in text:
                return True
    return False


def _turn_called_currency_tool(messages: list[AnyMessage]) -> bool:
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        if isinstance(msg, ToolMessage) and msg.name == "manage_inventory_and_currency":
            return True
    return False


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    save_path: str | None
    finalized_turn: bool


def combat_exit_nudge_node(state: AgentState) -> dict:
    return {
        "messages": [
            HumanMessage(
                content=(
                    "[System Enforcement: Combat Exit] The fight has ended in your narration, "
                    "but GameState.mode is still Combat. Call "
                    'update_scene_state(mode="Exploration") now, then output the final scene cleanly.'
                )
            )
        ]
    }


def _trim_messages(messages: list[AnyMessage], max_messages: int = 20) -> list[AnyMessage]:
    """
    Trims message history to the most recent `max_messages` while ensuring
    the slice starts on a HumanMessage so no ToolMessage is ever orphaned.
    """
    if len(messages) <= max_messages:
        return messages

    trimmed = messages[-max_messages:]

    # Step forward until we hit a clean HumanMessage boundary
    for idx, msg in enumerate(trimmed):
        if isinstance(msg, HumanMessage):
            return trimmed[idx:]

    # Fallback: if the last `max_messages` contained no HumanMessage
    # (e.g., an unusually long tool-call loop), walk back to the nearest one.
    for idx in range(len(messages) - max_messages - 1, -1, -1):
        if isinstance(messages[idx], HumanMessage):
            return messages[idx:]

    return trimmed


def gm_node(state: AgentState) -> dict:
    save_path = state.get("save_path")
    system_prompt = build_system_prompt(save_path)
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
                current_save_path = str(_safe_save_path(args["campaign_title"]))
        except Exception as exc:
            hint = ""
            if name == "initialize_campaign_save":
                hint = (
                    " Retry with ALL required keys: campaign_title, primary_subgenre, "
                    "imported_mechanisms, difficulty_tone, starting_location, and protagonist."
                )
            elif name == "roll_combat_action":
                hint = (
                    " Retry roll_combat_action with ALL required fields: "
                    "attacker_name, target_name, base_power (int), and stat_used "
                    "('STR', 'AGI', or 'INT')."
                )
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
    Single structured-output pass (no tools bound) that emits final narration
    plus deterministic currency_deltas and optional mode_override.
    """
    save_path = state.get("save_path")
    messages = state.get("messages") or []
    already_used_currency_tool = _turn_called_currency_tool(messages)

    history = list(_trim_messages(messages))
    while history and isinstance(history[-1], AIMessage) and not getattr(history[-1], "tool_calls", None):
        history.pop()

    system_prompt = build_system_prompt(save_path)
    finalize_instruction = (
        "Return a TurnResponse JSON object. Put the exact final scene narration in `narration`. "
        "Put any NEW unrecorded currency gains/losses from this turn in `currency_deltas` "
        "(canonical keys like {'System Coins': 15}); leave `currency_deltas` empty {} if "
        "`manage_inventory_and_currency` already handled them in this turn. "
        "Only set `mode_override` if the turn explicitly enters Combat or returns to Exploration."
    )
    prompt_messages = [
        SystemMessage(content=f"{system_prompt}\n\n{finalize_instruction}"),
        *history,
        HumanMessage(content="Produce the final TurnResponse for this turn now."),
    ]

    parsed: TurnResponse = get_structured_turn_llm(TurnResponse).invoke(prompt_messages)

    if save_path:
        if parsed.currency_deltas and not already_used_currency_tool:
            apply_currency_deltas_to_save(save_path, parsed.currency_deltas)

        if parsed.mode_override in ("Exploration", "Combat"):
            with _STATE_LOCK:
                game_state = load_state(save_path)
                if game_state.mode != parsed.mode_override:
                    game_state.mode = parsed.mode_override
                    save_state(game_state)

    return {
        "messages": [AIMessage(content=parsed.narration)],
        "finalized_turn": True,
    }

def should_continue(
    state: AgentState,
) -> Literal["tools", "combat_exit_nudge", "finalize", "__end__"]:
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

    last_human_idx = max(
        (i for i, m in enumerate(messages) if isinstance(m, HumanMessage)),
        default=-1,
    )
    turn_slice = messages[last_human_idx + 1 :] if last_human_idx >= 0 else messages

    already_combat_nudged = any(
        isinstance(m, HumanMessage)
        and _message_text(m).startswith("[System Enforcement: Combat Exit]")
        for m in turn_slice
    )
    if not already_combat_nudged and not _turn_called_scene_exit(messages):
        try:
            live_mode = load_state(save_path).mode
        except Exception:
            live_mode = None
        if live_mode == "Combat" and _COMBAT_END_RE.search(_message_text(last_msg)):
            return "combat_exit_nudge"

    if not state.get("finalized_turn"):
        return "finalize"

    return END


def build_graph(checkpointer=None):
    """Compiles the Chronicle Weaver LangGraph orchestration loop."""
    workflow = StateGraph(AgentState)
    workflow.add_node("gm", gm_node)
    workflow.add_node("tools", custom_tool_node)
    workflow.add_node("combat_exit_nudge", combat_exit_nudge_node)
    workflow.add_node("finalize", finalize_turn_node)

    workflow.add_edge(START, "gm")
    workflow.add_conditional_edges(
        "gm",
        should_continue,
        {
            "tools": "tools",
            "combat_exit_nudge": "combat_exit_nudge",
            "finalize": "finalize",
            END: END,
        },
    )
    workflow.add_edge("tools", "gm")
    workflow.add_edge("combat_exit_nudge", "gm")
    workflow.add_edge("finalize", END)

    return workflow.compile(checkpointer=checkpointer)