"""
game/models.py — Core data model classes for the Capture the Flag game.

All internal state is represented with dataclasses.  The agent-facing API
is a list of plain dicts (chat messages) so students never need to import
anything from this package.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# World objects
# ---------------------------------------------------------------------------

@dataclass
class Obstacle:
    """A circular obstacle in the world."""
    center: tuple[float, float]
    radius: float
    obstacle_id: int = 0

    def to_dict(self) -> dict:
        return {
            "center": list(self.center),
            "radius": self.radius,
            "obstacle_id": self.obstacle_id,
        }


@dataclass
class Flag:
    """The single flag in the game."""
    position: tuple[float, float]
    carrier_id: Optional[str] = None  # None when on the ground

    @property
    def is_carried(self) -> bool:
        return self.carrier_id is not None


# ---------------------------------------------------------------------------
# Agent state
# ---------------------------------------------------------------------------

@dataclass
class AgentState:
    """Full internal state of one agent."""
    agent_id: str
    name: str
    position: tuple[float, float]
    display_heading: float = 180.0   # degrees: 0=north CW; derived from last move (visualization only)
    numeric_id: int = 0
    score: int = 0
    has_flag: bool = False
    grace_turns_remaining: int = 0
    memory: dict = field(default_factory=dict)

    def to_log_dict(self) -> dict:
        """Snapshot dict written to the replay log each turn."""
        return {
            "agent_id": self.agent_id,
            "numeric_id": self.numeric_id,
            "position": list(self.position),
            "heading": self.display_heading,
            "score": self.score,
            "has_flag": self.has_flag,
            "grace_turns_remaining": self.grace_turns_remaining,
        }


# ---------------------------------------------------------------------------
# Turn events (for replay log)
# ---------------------------------------------------------------------------

@dataclass
class TurnEvent:
    """
    Records a notable event that occurred during a turn.
    Stored in the replay log for playback and debugging.
    """
    event_type: str  # "flag_pickup" | "tag" | "respawn" | "timeout" | "error"
    data: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"type": self.event_type, **self.data}


# ---------------------------------------------------------------------------
# Convenience constructors for TurnEvent
# ---------------------------------------------------------------------------

def event_flag_pickup(agent_id: str) -> TurnEvent:
    return TurnEvent("flag_pickup", {"agent_id": agent_id})

def event_tag(tagger_id: str, tagged_id: str) -> TurnEvent:
    return TurnEvent("tag", {"tagger_id": tagger_id, "tagged_id": tagged_id})

def event_respawn(agent_id: str, new_position: tuple[float, float]) -> TurnEvent:
    return TurnEvent("respawn", {"agent_id": agent_id, "new_position": list(new_position)})

def event_timeout(agent_id: str) -> TurnEvent:
    return TurnEvent("timeout", {"agent_id": agent_id})

def event_error(agent_id: str, message: str) -> TurnEvent:
    return TurnEvent("error", {"agent_id": agent_id, "message": message})
