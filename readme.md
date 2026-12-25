# Chronicle Weaver

An AI-powered LitRPG and fantasy text RPG engine built with **LangGraph**, **Pydantic**, **Google Gemini**, and **Streamlit**—featuring deterministic combat and clock mechanics, modular subgenres, and persistent JSON saves.

## Overview

Chronicle Weaver pairs LLM-driven narrative generation with deterministic game logic. While Gemini handles world-building, dialogue, and unstructured reasoning, state management, combat calculations, and progression clocks are enforced through strict schemas and deterministic Python code.

## Features

- **LangGraph Orchestration:** Structured state graph managing turn loops, tool calls, and narrative flow (`graph.py`).
- **Deterministic Mechanics:** Rule-based combat and clock progression decoupled from LLM generation (`tools.py`).
- **Schema Validation:** Strong typing and state consistency enforced via Pydantic models (`models.py`).
- **Modular Subgenres:** Dynamic prompt assembly supporting multiple fantasy and LitRPG settings (`prompts/`, `prompt_builder.py`).
- **Persistent Saves:** Game state serialized and saved locally in JSON format.
- **Dual Interfaces:** Play through an interactive web UI with Streamlit (`StreamlitUI.py`) or run via the CLI entry point (`main.py`).

## Project Structure

```text
Chronicle_Weaver/
├── prompts/                 # Modular subgenre and system prompt templates
├── StreamlitUI.py           # Streamlit web interface
├── main.py                  # Application entry point
├── graph.py                 # LangGraph state machine and workflow orchestration
├── llm.py                   # Gemini API configuration and LLM client setup
├── models.py                # Pydantic schemas for game state, stats, and entities
├── prompt_builder.py        # Dynamic prompt assembly logic
├── tools.py                 # Deterministic combat, clock, and game-state tools
├── requirements.txt         # Python dependencies
└── .gitignore