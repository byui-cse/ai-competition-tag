"""
agents/human_agent.py — Human-controlled agent for live play mode.

The live server calls _set_messages() each tick with keyboard-derived
move messages plus any chat text the player typed.
agent_action() returns those messages to the game engine.

DO NOT modify _set_messages() or agent_action() — they are the interface
between the live HTTP server and the game engine.
"""

from __future__ import annotations

import threading

_lock: threading.Lock = threading.Lock()
_messages: list[str] = []


# ---------------------------------------------------------------------------
# Internal API (called by viewer/live_server.py)
# ---------------------------------------------------------------------------

def _set_messages(messages: list[str]) -> None:
    """
    Inject the current human player's messages for this tick.
    Called from live_server before each game tick.
    """
    global _messages
    with _lock:
        _messages = list(messages)


# ---------------------------------------------------------------------------
# Agent API (called by game/engine.py)
# ---------------------------------------------------------------------------

def agent_action(messages: list[dict], memory: dict) -> list[str]:
    """Return the most recently set human messages."""
    with _lock:
        return list(_messages)
