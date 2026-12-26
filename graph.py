from typing import Annotated, Literal, TypedDict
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
    tick_status_effects,
)

SETUP_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in SETUP_TOOLS]
GAMEPLAY_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in GAMEPLAY_TOOLS]
TOOL_MAP = {t.name: t for t in SETUP_TOOL_OBJS + GAMEPLAY_TOOL_OBJS}


def _turn_called_currency_tool(messages: list[AnyMessage]) -> bool:
    markers = {
        "manage_inventory_and_currency": "Currencies:",
        "manage_quest": "Credited currencies:",
    }
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        if isinstance(msg, ToolMessage) and msg.name in markers:
            if markers[msg.name] in str(msg.content):
                return True
    return False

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
            rolled = rolled or not str(msg.content).startswith("Tool error")
    return rolled or mode != "Combat"


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    save_path: str | None
    finalized_turn: bool
    sync_note: str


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
    Bookkeeping pass after the GM replies. The GM reply stays as the narration;
    this records missed currency/mode changes and counts down timed effects.
    """
    save_path = state.get("save_path")
    messages = state.get("messages") or []
    already_used_currency_tool = _turn_called_currency_tool(messages)

    draft = messages[-1]
    draft_missing = not _message_text(draft)
    history = list(_trim_messages(messages))
    if draft_missing:
        history.pop()

    system_prompt = build_system_prompt(save_path)
    finalize_instruction = (
        "Return a TurnResponse JSON object with this turn's bookkeeping. Do not rewrite the GM reply. "
        "Put any NEW unrecorded currency gains/losses from this turn in `currency_deltas` "
        "(canonical keys like {'System Coins': 15}); leave `currency_deltas` empty {} "
        "if a tool already handled them. Never include quest rewards in `currency_deltas` (they are handled by manage_quest). "
        "Only set `mode_override` if the turn explicitly enters Combat or returns to Exploration."
    )
    request = "Record the bookkeeping for this turn now."
    if draft_missing:
        request = "The GM reply for this turn is empty. Write it in `narration`, and record the bookkeeping."
    prompt_messages = [
        SystemMessage(content=f"{system_prompt}\n\n{finalize_instruction}"),
        *history,
        HumanMessage(content=request),
    ]

    parsed: TurnResponse = get_structured_turn_llm(TurnResponse).invoke(prompt_messages)

    sync_notes: list[str] = []

    if save_path:
        if parsed.currency_deltas and not already_used_currency_tool:
            currency_summary = apply_currency_deltas_to_save(save_path, parsed.currency_deltas)
            if currency_summary:
                sync_notes.append(currency_summary)

        if parsed.mode_override in ("Exploration", "Combat"):
            with _STATE_LOCK:
                game_state = load_state(save_path)
                if game_state.mode != parsed.mode_override:
                    game_state.mode = parsed.mode_override
                    save_state(game_state)
                    sync_notes.append(f"Mode -> {parsed.mode_override}")

        if _turn_counts_as_round(messages, load_state(save_path).mode):
            expired = tick_status_effects(save_path)
            if expired.startswith("Expired"):
                sync_notes.append(expired)

    update = {"sync_note": " | ".join(sync_notes), "finalized_turn": True}
    if draft_missing:
        # Same id, so this replaces the empty reply instead of adding a second one
        update["messages"] = [AIMessage(content=parsed.narration, id=draft.id)]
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