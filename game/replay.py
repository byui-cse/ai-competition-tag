"""
game/replay.py — Replay log accumulation and JSON serialization.

Every turn's full world state and public message log is recorded so the
web viewer can scrub to any point in the game and display the chat history.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from game.models import AgentState, Flag, TurnEvent
    from game.config import GameConfig


class ReplayLogger:
    """
    Accumulates per-turn snapshots during a game, then serialises the
    complete record to a JSON file.

    Usage
    -----
    logger = ReplayLogger()
    # ... inside game loop ..
    logger.log_turn(turn_number, agents, flag, messages, events)
    # ... after game ends ..
    logger.save("replay.json", config, agent_specs, obstacles, initial_flag_pos)
    """

    def __init__(self) -> None:
        self._turns: list[dict] = []

    # ------------------------------------------------------------------
    # Per-turn logging
    # ------------------------------------------------------------------

    def log_turn(
        self,
        turn_number: int,
        agents: list,        # list[AgentState]
        flag: "Flag",
        messages: list,      # list[dict] — public messages for this turn
        events: list,        # list[TurnEvent]
    ) -> None:
        """Append a snapshot of the world after this turn's resolution."""
        self._turns.append({
            "turn_number": turn_number,
            "agents": [a.to_log_dict() for a in agents],
            "flag": {
                "position": list(flag.position),
                "is_carried": flag.is_carried,
                "carrier_id": flag.carrier_id,
            },
            "messages": list(messages),  # public chat messages this turn
            "events": [e.to_dict() for e in events],
        })

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(
        self,
        config: "GameConfig",
        agent_specs: list,                        # [(agent_id, name, module), ...]
        obstacles: list,                          # list[Obstacle]
        initial_flag_position: tuple[float, float],
        final_scores: dict,                       # {agent_id: score}
        sprites: dict | None = None,              # {agent_id: sprite_url}
        tints: dict | None = None,                 # {agent_id: tint_color_hex}
    ) -> dict:
        """Build the complete replay dictionary."""
        sprites = sprites or {}
        tints   = tints   or {}
        # Build agent list with numeric IDs (from the first turn's agent data)
        agents_section = []
        first_turn_agents: dict[str, dict] = {}
        if self._turns:
            for a in self._turns[0]["agents"]:
                first_turn_agents[a["agent_id"]] = a
        for aid, name, _module in agent_specs:
            entry: dict = {
                "agent_id":   aid,
                "name":       name,
                "sprite":     sprites.get(aid, ""),
                "tint_color": tints.get(aid, ""),
            }
            if aid in first_turn_agents:
                entry["numeric_id"] = first_turn_agents[aid].get("numeric_id", 0)
            agents_section.append(entry)

        return {
            "version": "2.0",
            "config": {
                "world_width": config.world_width,
                "world_height": config.world_height,
                "num_agents": config.num_agents,
                "max_turns": config.max_turns,
                "tag_distance": config.tag_distance,
                "max_move": config.max_move,
                "carrier_speed_multiplier": config.carrier_speed_multiplier,
                "grace_period_turns": config.grace_period_turns,
                "action_timeout_seconds": config.action_timeout_seconds,
                "obstacle_count": config.obstacle_count,
                "obstacle_radius": config.obstacle_radius,
            },
            "agents": agents_section,
            "obstacles": [obs.to_dict() for obs in obstacles],
            "initial_flag_position": list(initial_flag_position),
            "turns": self._turns,
            "final_scores": final_scores,
        }

    def save(
        self,
        filepath: str,
        config: "GameConfig",
        agent_specs: list,
        obstacles: list,
        initial_flag_position: tuple[float, float],
        final_scores: dict,
        sprites: dict | None = None,
        tints: dict | None = None,
    ) -> None:
        """Serialise the full replay to a JSON file."""
        data = self.to_dict(
            config=config,
            agent_specs=agent_specs,
            obstacles=obstacles,
            initial_flag_position=initial_flag_position,
            final_scores=final_scores,
            sprites=sprites,
            tints=tints,
        )
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        print(f"Replay saved to {filepath!r}  ({len(self._turns)} turns)")

    # ------------------------------------------------------------------
    # Convenience access
    # ------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._turns)

    def get_turn(self, turn_number: int) -> dict | None:
        """Return the snapshot for a specific 1-based turn number, or None."""
        idx = turn_number - 1
        if 0 <= idx < len(self._turns):
            return self._turns[idx]
        return None
