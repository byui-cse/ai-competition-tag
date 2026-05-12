"""
agents/starter_agent.py — Starter / example agent for the BYU-I Capture the Flag competition.

This agent demonstrates the full agent API and serves as a template for
student submissions.

Agent interface
---------------
The engine calls:

    agent_action(messages: list[dict], memory: dict) -> list[str]

`messages` — list of {"id": int, "message": str} dicts received this turn.
    id = 0  → trusted system message
    id = N  → broadcast from another agent or obstacle with that numeric ID

`memory`   — mutable dict that persists between turns; store anything here.

Return a list of 0–2 strings.  Include "Move: <distance> at <heading>" to move:

    distance — units to travel, clamped to max_move (default 5)
    heading  — absolute degrees (0=north, 90=east, 180=south, 270=west)

Any returned strings are broadcast to all agents next turn.

Behaviour (in priority order)
------------------------------
1. If we have the flag: run away from the nearest known agent.
2. If the flag is on the ground and we know where it is: move toward it.
3. If the flag carrier has announced their position: chase them.
4. Otherwise: wander in the current heading direction.

LLM integration example (commented out at bottom)
"""

import math
import re

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_AT_RE       = re.compile(r'I am at:\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)')
_POS_RE      = re.compile(r'You are at:\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)')
_ID_RE       = re.compile(r'You are id:\s*(\d+)')
_FLAG_POS_RE = re.compile(r'The flag is at:\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)')
_CARRIER_RE  = re.compile(r'I have the flag\.')


def _heading_toward(my_pos: tuple, target: tuple) -> float:
    """Absolute heading (0=north, CW) from my_pos toward target."""
    dx = target[0] - my_pos[0]
    dy = target[1] - my_pos[1]
    return math.degrees(math.atan2(dx, -dy)) % 360.0


def _heading_away(my_pos: tuple, target: tuple) -> float:
    """Absolute heading to run away from target."""
    return (_heading_toward(my_pos, target) + 180.0) % 360.0


# ---------------------------------------------------------------------------
# Agent entry point
# ---------------------------------------------------------------------------

def agent_action(messages: list[dict], memory: dict) -> list[str]:
    """
    Decide what to do this turn.

    Parameters
    ----------
    messages : list[dict]
        List of {"id": int, "message": str}.  id=0 means system message.
    memory : dict
        Mutable persistent storage across turns.  Keys used:
          "my_pos"          — (x, y) own position
          "my_id"           — own numeric id
          "heading"         — current travel heading (degrees)
          "flag_pos"        — (x, y) last known flag position, or None
          "flag_carried_by" — numeric id of carrier, or None (ground)
          "known_agents"    — {numeric_id: (x, y)}

    Returns
    -------
    list[str]  — 0–2 strings; first "Move: ..." drives movement.
    """

    # --- Pull state from memory ---
    my_pos: tuple | None = memory.get("my_pos")
    my_id: int | None    = memory.get("my_id")
    heading: float       = memory.get("heading", 180.0)
    flag_pos: tuple | None      = memory.get("flag_pos")
    flag_carried_by: int | None = memory.get("flag_carried_by")
    known_agents: dict          = memory.get("known_agents", {})
    have_flag = False

    # --- Parse messages ---
    for msg in messages:
        mid  = msg["id"]
        text = msg["message"]

        if mid == 0:
            # System messages
            m = _ID_RE.search(text)
            if m:
                my_id = int(m.group(1))

            m = _POS_RE.search(text)
            if m:
                my_pos = (float(m.group(1)), float(m.group(2)))

            if "You have the flag." in text:
                have_flag = True

            if "You have been tagged" in text:
                flag_pos = None

            m = _FLAG_POS_RE.search(text)
            if m:
                flag_pos = (float(m.group(1)), float(m.group(2)))
                flag_carried_by = None

            if "The flag has been picked up." in text:
                flag_pos = None  # unknown where it went

        else:
            # Broadcast from another entity
            m = _AT_RE.search(text)
            if m:
                known_agents[mid] = (float(m.group(1)), float(m.group(2)))

            if _CARRIER_RE.search(text):
                flag_carried_by = mid
                if mid in known_agents:
                    flag_pos = known_agents[mid]

    # --- Update memory ---
    memory.update({
        "my_pos": my_pos,
        "my_id": my_id,
        "heading": heading,
        "flag_pos": flag_pos,
        "flag_carried_by": flag_carried_by,
        "known_agents": known_agents,
    })

    if my_pos is None:
        return []  # Don't know where we are yet — wait

    # Remove self from known_agents
    if my_id is not None:
        known_agents.pop(my_id, None)

    # --- Stuck detection ---
    # If our position is identical to last turn we were blocked by a collision.
    # Rotating 90° angles us around whatever is in the way.
    prev_pos = memory.get("prev_pos")
    stuck = prev_pos is not None and my_pos == prev_pos
    memory["prev_pos"] = my_pos

    MAX_MOVE = 5.0

    # --- Decision logic ---

    # Priority 1: We have the flag — run away from nearest known agent
    if have_flag:
        if known_agents:
            nearest = min(
                known_agents.values(),
                key=lambda p: math.hypot(p[0] - my_pos[0], p[1] - my_pos[1]),
            )
            heading = _heading_away(my_pos, nearest)

    # Priority 2: Flag is on the ground — chase it
    elif flag_pos is not None and flag_carried_by is None:
        heading = _heading_toward(my_pos, flag_pos)

    # Priority 3: Chase the flag carrier if we know their position
    elif flag_carried_by is not None and flag_carried_by in known_agents:
        heading = _heading_toward(my_pos, known_agents[flag_carried_by])

    # Priority 4: Wander — keep heading with a small drift
    else:
        heading = (heading + 5.0) % 360.0

    # If blocked last turn, rotate 90° to slide around the obstacle
    if stuck:
        heading = (heading + 90.0) % 360.0

    memory["heading"] = heading
    return [f"Move: {MAX_MOVE} at {heading:.1f}"]


# ---------------------------------------------------------------------------
# LLM integration example (commented out)
# ---------------------------------------------------------------------------
#
# To use an LLM as your agent brain, replace agent_action with:
#
# import anthropic
# client = anthropic.Anthropic()
#
# SYSTEM_PROMPT = """
# You are playing BYU-I Capture the Flag. Hold the flag as long as possible to score.
# Each turn you receive game messages and must reply with 1-2 messages.
# To move: "Move: X at Y" (X = distance up to 5, Y = heading in degrees,
# 0=north 90=east 180=south 270=west).
# """
#
# def agent_action(messages: list[dict], memory: dict) -> list[str]:
#     if "history" not in memory:
#         memory["history"] = []
#
#     game_context = "\n".join(f"[{m['id']}] {m['message']}" for m in messages)
#     memory["history"].append({
#         "role": "user",
#         "content": "Turn messages:\n" + game_context
#     })
#
#     response = anthropic.Anthropic().messages.create(
#         model="claude-haiku-4-5-20251001",
#         max_tokens=150,
#         system=SYSTEM_PROMPT,
#         messages=memory["history"][-10:],
#     )
#
#     reply = response.content[0].text.strip()
#     memory["history"].append({"role": "assistant", "content": reply})
#     lines = [l.strip() for l in reply.splitlines() if l.strip()]
#     return lines[:2]
