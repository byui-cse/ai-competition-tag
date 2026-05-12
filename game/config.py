"""
game/config.py — GameConfig dataclass with all configurable parameters.
"""

from __future__ import annotations
from dataclasses import dataclass


@dataclass
class GameConfig:
    # World
    world_width: float = 150.0
    world_height: float = 150.0

    # Agents
    num_agents: int = 4
    max_move: float = 5.0
    agent_radius: float = 1.0
    carrier_speed_multiplier: float = 0.75

    # Game length
    max_turns: int = 500

    # Flag & tagging
    tag_distance: float = 2.0
    grace_period_turns: int = 3

    # Timing
    action_timeout_seconds: float = 10.0

    # Obstacles
    obstacle_count: int = 10
    obstacle_radius: float = 4.0

    # Chat broadcast probabilities (checked once per turn for ALL agents/obstacles)
    location_broadcast_probability: float = 0.25
    flag_carrier_broadcast_probability: float = 0.25

    # Numeric ID pool shared between agents and obstacles (100–999)
    id_pool_min: int = 100
    id_pool_max: int = 999

    def __post_init__(self) -> None:
        if not (2 <= self.num_agents <= 9):
            raise ValueError(f"num_agents must be between 2 and 9, got {self.num_agents}")
        if self.max_turns < 1:
            raise ValueError("max_turns must be at least 1")

    @property
    def carrier_max_move(self) -> float:
        """Maximum movement per turn for the flag carrier."""
        return self.max_move * self.carrier_speed_multiplier
