from typing import Annotated, TypedDict, Literal
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph.message import add_messages
from langgraph.graph import END, START, StateGraph
from langchain_core.tools import StructuredTool
from prompt_builder import build_system_prompt
from tools import GAMEPLAY_TOOLS, SETUP_TOOLS, _safe_save_path
from llm import get_bound_llm

SETUP_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in SETUP_TOOLS]
GAMEPLAY_TOOL_OBJS = [StructuredTool.from_function(fn) for fn in GAMEPLAY_TOOLS]
TOOL_MAP = {t.name: t for t in SETUP_TOOL_OBJS + GAMEPLAY_TOOL_OBJS}

class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    save_path: str | None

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
        args = dict(call.get("args") or {})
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

        # 3. Validate & execute sequentially; return errors so the LLM can self-correct
        try:
            result = TOOL_MAP[name].invoke(args)
            content = str(result)

            # Switch phase from Setup -> Gameplay immediately after Step 1B save succeeds
            if name == "initialize_campaign_save":
                if  current_save_path is not None:
                    tool_messages.append(
                        ToolMessage(
                            content="Skipped duplicate initialize_campaign_save (campaign already initialized).",
                            name=name,
                            tool_call_id=call_id,
                            )
                    )
                    continue
                current_save_path = str(_safe_save_path(args["campaign_title"]))
        except Exception as exc:
            content = f"Tool error in '{name}': {exc}"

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
    
def should_continue(state: AgentState) -> Literal["tools", "__end__"]:
    """Routes to tool execution when the GM emits tool calls, otherwise ends the turn."""
    last_msg = state["messages"][-1]
    if getattr(last_msg, "tool_calls", None):
        return "tools"
    return END


def build_graph(checkpointer=None):
    """Compiles the Chronicle Weaver LangGraph orchestration loop."""
    workflow = StateGraph(AgentState)

    workflow.add_node("gm", gm_node)
    workflow.add_node("tools", custom_tool_node)

    workflow.add_edge(START, "gm")
    workflow.add_conditional_edges(
        "gm",
        should_continue,
        {
            "tools": "tools",
            END: END,
        },
    )
    workflow.add_edge("tools", "gm")

    return workflow.compile(checkpointer=checkpointer)
        