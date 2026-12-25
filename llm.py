import os
from collections.abc import Sequence

from dotenv import load_dotenv
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI

load_dotenv()

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
_KEY_ENV_VARS = ("GEMINI_API_KEY_1", "GEMINI_API_KEY_2")
_BOUND_CACHE: dict[tuple[str, ...], Runnable] = {}
_STRUCTURED_CACHE: dict[type, Runnable] = {}

def _load_api_keys() -> list[str]:
    """Reads configured Gemini API keys from .env, ignoring blanks and duplicates."""
    keys: list[str] = []
    for var in _KEY_ENV_VARS:
        value = os.getenv(var, "").strip()
        if value and value not in keys:
            keys.append(value)
    return keys


def _build_gemini_client(api_key: str, model_name: str) -> ChatGoogleGenerativeAI:
    """Creates one ChatGoogleGenerativeAI client tuned for RPG narration and tool calls."""
    temperature = float(os.getenv("GEMINI_TEMPERATURE", "0.7"))
    timeout = float(os.getenv("GEMINI_TIMEOUT", "45"))
    max_retries = int(os.getenv("GEMINI_MAX_RETRIES", "1"))

    return ChatGoogleGenerativeAI(
        model=model_name,
        api_key=api_key,
        temperature=temperature,
        timeout=timeout,
        max_retries=max_retries,
    )


def get_bound_llm(tools: Sequence[BaseTool]) -> Runnable:
    """
    Returns a cached Gemini runnable bound to the supplied tools.
    Uses GEMINI_API_KEY_1 as primary and falls back to GEMINI_API_KEY_2 on errors
    (such as rate limits or timeouts). Tools are bound before attaching fallbacks.
    """
    cache_key = tuple(sorted(t.name for t in tools))
    if cache_key in _BOUND_CACHE:
        return _BOUND_CACHE[cache_key]

    api_keys = _load_api_keys()
    if not api_keys:
        raise ValueError(
            "No Gemini API keys found. Set GEMINI_API_KEY_1 (and optionally GEMINI_API_KEY_2) in .env."
        )

    model_name = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    clients = [_build_gemini_client(key, model_name) for key in api_keys]
    bound_clients = [c.bind_tools(tools) for c in clients] if tools else clients

    runnable: Runnable = (
        bound_clients[0]
        if len(bound_clients) == 1
        else bound_clients[0].with_fallbacks(bound_clients[1:])
    )

    _BOUND_CACHE[cache_key] = runnable
    return runnable

def get_structured_turn_llm(schema: type) -> Runnable:
    """
    Returns a cached Gemini runnable configured for structured output with
    the same API-key fallback chain used by get_bound_llm.
    """
    if schema in _STRUCTURED_CACHE:
        return _STRUCTURED_CACHE[schema]

    api_keys = _load_api_keys()
    if not api_keys:
        raise ValueError(
            "No Gemini API keys found. Set GEMINI_API_KEY_1 (and optionally GEMINI_API_KEY_2) in .env."
        )

    model_name = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    clients = [
        _build_gemini_client(key, model_name).with_structured_output(schema)
        for key in api_keys
    ]

    runnable: Runnable = (
        clients[0] if len(clients) == 1 else clients[0].with_fallbacks(clients[1:])
    )
    _STRUCTURED_CACHE[schema] = runnable
    return runnable

def clear_llm_cache() -> None:
    """Clears cached bound runnables (useful if env vars change at runtime)."""
    _BOUND_CACHE.clear()
    _STRUCTURED_CACHE.clear()