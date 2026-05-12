"""
game/engine.py — GameEngine: world initialization, turn resolution, game loop.

Agent interface
--------------
Each agent module must expose:

    def agent_action(messages: list[dict], memory: dict) -> list[str]:
        ...

`messages` is a list of {"id": int, "message": str} dicts received this turn.
  - id = 0  → system message (always trusted)
  - id = N  → another agent or obstacle with that numeric ID

`memory` is a mutable dict that persists between turns.  Agents may store
anything in it; the engine never reads or writes it.

`agent_action` must return a list of 0–2 strings.  At most one of those
strings may begin with "Move:" (case-insensitive) and sets the agent's
movement for this turn.  All returned strings are broadcast to every
agent next turn.

Move message format (case-insensitive):
    "Move: <distance> at <heading>"
    "Move: <distance> at <heading> degrees"

`distance` is clamped to [0, max_move] (or carrier_max_move if carrying).
`heading` is absolute (0 = north, clockwise), wrapped to [0, 360).

Turn resolution (per turn)
--------------------------
1.  Build private system messages for each agent (not visible to others).
2.  Build public system messages (shared with everyone).
3.  Combine public sys msgs + prior-turn agent messages, shuffle, and
    append to each agent's private messages to form their full inbox.
4.  Call all agents concurrently.  Timeout / error → empty response.
5.  Parse first "Move:" from each response; clamp distance.
6.  Compute desired positions (absolute heading + obstacle sliding).
7.  Pre-detect tag: check desired positions for tagger within tag_distance
    of carrier.  Recorded now, applied after positions are finalised so
    that the collision revert in step 8 cannot suppress the tag.
8.  Resolve agent-agent collisions (both-stop).
9.  Apply final positions; update display_heading from move direction.
10. Flag pickup check.
11. Apply pre-detected tag (flag transfer + carrier respawn).
12. Decrement grace period counter.
13. Score carrier +1.
14. Broadcast agent messages to all; store for next turn.
15. Log turn snapshot.
"""

from __future__ import annotations

import math
import random
import re
import concurrent.futures
import traceback
from typing import Any, Optional

from game.config import GameConfig
from game.models import (
    AgentState, Flag, Obstacle, TurnEvent,
    event_flag_pickup, event_tag, event_respawn,
    event_timeout, event_error,
)
from game.physics import apply_movement_absolute, resolve_agent_collisions
from game.replay import ReplayLogger


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _fmt_pos(x: float, y: float) -> str:
    """Format a position as 'X, Y' with integer rounding."""
    return f"{int(round(x))}, {int(round(y))}"


# Regex for parsing move messages (case-insensitive)
_MOVE_RE = re.compile(
    r'(?i)move:\s*(\d+(?:\.\d+)?)\s+at\s+(\d+(?:\.\d+)?)\s*(?:degrees)?'
)


def load_agent_module(filepath: str, agent_id: str) -> Any:
    """
    Load an agent Python file through the two-tier security sandbox.

    Tier 1 (AST): static analysis — banned imports, banned built-ins, raw
    dunder attribute access.
    Tier 2 (RestrictedPython): runtime enforcement — restricted bytecode,
    import whitelist, attribute-access guards.

    Returns a namespace object with a callable ``agent_action`` attribute.
    Raises SecurityError / SyntaxError / AttributeError on failure.
    """
    from game.sandbox import load_agent_restricted
    return load_agent_restricted(filepath, agent_id)


# ---------------------------------------------------------------------------
# GameEngine
# ---------------------------------------------------------------------------

class GameEngine:
    """
    Manages a single game session: world setup, turn loop, and replay logging.

    Parameters
    ----------
    config : GameConfig
        All game parameters.
    agent_specs : list[tuple[str, str, Any]]
        One entry per agent: (agent_id, display_name, module).
        ``module`` must expose ``agent_action(messages, memory) -> list[str]``.
    """

    def __init__(
        self,
        config: GameConfig,
        agent_specs: list[tuple[str, str, Any]],
    ) -> None:
        if len(agent_specs) != config.num_agents:
            raise ValueError(
                f"Expected {config.num_agents} agents, got {len(agent_specs)}"
            )
        self.config = config
        self.agent_specs = agent_specs  # [(agent_id, name, module), ...]

        # Mutable game state (populated by initialize_game)
        self.agents: list[AgentState] = []
        self.obstacles: list[Obstacle] = []
        self.flag: Optional[Flag] = None
        self.turn_number: int = 0
        self.turns_remaining: int = config.max_turns
        self.initial_flag_position: tuple[float, float] = (0.0, 0.0)

        self.replay = ReplayLogger()
        self._rng = random.Random()

        # Inter-turn state
        self._pending_messages: list[dict] = []       # agent msgs from previous turn
        self._tagged_last_turn: set[str] = set()       # agent_ids tagged last turn
        self._flag_picked_up_last_turn: bool = False   # flag was just picked up last turn

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    def initialize_game(self, seed: Optional[int] = None) -> None:
        """
        Set up obstacles, agent starting positions, flag position, and IDs.
        Call this once before run_game() / run_turn().
        """
        self._rng = random.Random(seed)
        self.turn_number = 0
        self.turns_remaining = self.config.max_turns

        self.obstacles = self._place_obstacles()
        self.agents = self._place_agents()
        self.flag = self._place_flag()
        self.initial_flag_position = self.flag.position

        # Assign numeric IDs from shared pool
        self._assign_numeric_ids()

        self.replay = ReplayLogger()
        self._pending_messages = []
        self._tagged_last_turn = set()
        self._flag_picked_up_last_turn = False

    def _assign_numeric_ids(self) -> None:
        """
        Draw unique IDs from [id_pool_min, id_pool_max] for all agents
        and obstacles.  Agents and obstacles share the same pool so their
        IDs are indistinguishable to other agents.
        """
        cfg = self.config
        pool_size = cfg.id_pool_max - cfg.id_pool_min + 1
        needed = len(self.agents) + len(self.obstacles)
        if needed > pool_size:
            raise RuntimeError(
                f"ID pool [{cfg.id_pool_min}, {cfg.id_pool_max}] too small "
                f"for {needed} entities."
            )
        ids = self._rng.sample(range(cfg.id_pool_min, cfg.id_pool_max + 1), needed)
        for agent, nid in zip(self.agents, ids[:len(self.agents)]):
            agent.numeric_id = nid
        for obs, nid in zip(self.obstacles, ids[len(self.agents):]):
            obs.obstacle_id = nid

    def _place_obstacles(self) -> list[Obstacle]:
        """Place circular obstacles with no overlap and clearance from walls."""
        cfg = self.config
        r = cfg.obstacle_radius
        obstacles: list[Obstacle] = []
        for _ in range(cfg.obstacle_count):
            for _attempt in range(500):
                margin = r + cfg.agent_radius + 1.0
                cx = self._rng.uniform(margin, cfg.world_width - margin)
                cy = self._rng.uniform(margin, cfg.world_height - margin)

                if all(
                    _dist((cx, cy), obs.center) >= r + obs.radius + 1.0
                    for obs in obstacles
                ):
                    obstacles.append(Obstacle(center=(cx, cy), radius=r))
                    break
        return obstacles

    def _random_valid_position(
        self,
        exclude_positions: list[tuple[float, float]],
        min_clearance: float,
    ) -> tuple[float, float]:
        """
        Return a random (x, y) that is within bounds, not inside any obstacle,
        and at least min_clearance from every excluded position.
        Raises RuntimeError after 1000 failed attempts.
        """
        cfg = self.config
        r = cfg.agent_radius
        for _ in range(1000):
            x = self._rng.uniform(r, cfg.world_width - r)
            y = self._rng.uniform(r, cfg.world_height - r)

            if any(_dist((x, y), obs.center) < obs.radius + r for obs in self.obstacles):
                continue

            if any(_dist((x, y), pos) < min_clearance for pos in exclude_positions):
                continue

            return x, y

        raise RuntimeError(
            "Could not find a valid spawn position after 1000 attempts. "
            "Consider reducing obstacle count or agent count."
        )

    def _place_agents(self) -> list[AgentState]:
        """Assign random starting positions to all agents."""
        cfg = self.config
        agents: list[AgentState] = []
        occupied: list[tuple[float, float]] = []
        min_clearance = cfg.agent_radius * 2 + 1.0

        for agent_id, name, _module in self.agent_specs:
            x, y = self._random_valid_position(occupied, min_clearance)
            agents.append(AgentState(
                agent_id=agent_id,
                name=name,
                position=(x, y),
                display_heading=180.0,  # default: facing south
            ))
            occupied.append((x, y))

        return agents

    def _place_flag(self) -> Flag:
        """Place the flag at a random valid position."""
        agent_positions = [a.position for a in self.agents]
        min_clearance = self.config.tag_distance + self.config.agent_radius + 1.0
        x, y = self._random_valid_position(agent_positions, min_clearance)
        return Flag(position=(x, y))

    # ------------------------------------------------------------------
    # Agent calling
    # ------------------------------------------------------------------

    def _call_agent(
        self,
        agent_id: str,
        module: Any,
        messages: list[dict],
        memory: dict,
    ) -> tuple[list[str], list[TurnEvent]]:
        """
        Call module.agent_action(messages, memory) with a timeout.

        Returns (response_list, events).  On timeout or error the response
        is [] and an appropriate event is logged.
        """
        events: list[TurnEvent] = []
        timeout = self.config.action_timeout_seconds

        def call() -> list[str]:
            return module.agent_action(messages, memory)

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(call)
        result: list[str] | None = None
        try:
            result = future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            events.append(event_timeout(agent_id))
        except Exception:
            msg = traceback.format_exc(limit=3)
            events.append(event_error(agent_id, msg))
        finally:
            executor.shutdown(wait=False)

        if result is None:
            return [], events

        if not isinstance(result, list):
            events.append(event_error(agent_id, "agent_action did not return a list"))
            return [], events

        # Enforce type and cap at 2 messages
        cleaned: list[str] = []
        for item in result:
            if isinstance(item, str):
                cleaned.append(item)
            if len(cleaned) == 2:
                break

        return cleaned, events

    # ------------------------------------------------------------------
    # Respawn helper
    # ------------------------------------------------------------------

    def _respawn_agent(self, agent: AgentState) -> TurnEvent:
        """
        Teleport agent to a new random valid position.
        Returns a respawn TurnEvent.
        """
        other_positions = [
            a.position for a in self.agents if a.agent_id != agent.agent_id
        ]
        min_clearance = self.config.agent_radius * 2 + 1.0
        new_x, new_y = self._random_valid_position(other_positions, min_clearance)
        agent.position = (new_x, new_y)
        agent.display_heading = self._rng.uniform(0.0, 360.0)
        return event_respawn(agent.agent_id, agent.position)

    # ------------------------------------------------------------------
    # Message building helpers
    # ------------------------------------------------------------------

    def _build_private_messages(self, agent: AgentState) -> list[dict]:
        """Build private system messages for one agent (sent first, not broadcast)."""
        msgs = [
            {"id": 0, "message": f"You are id: {agent.numeric_id}"},
            {"id": 0, "message": f"You are at: {_fmt_pos(*agent.position)}"},
        ]
        if agent.has_flag:
            msgs.append({"id": 0, "message": "You have the flag."})
        if agent.grace_turns_remaining > 0:
            msgs.append({"id": 0, "message": f"You have {agent.grace_turns_remaining} grace turns remaining."})
        if agent.agent_id in self._tagged_last_turn:
            msgs.append({"id": 0, "message": "You have been tagged, and have respawned."})
        return msgs

    def _build_public_system_messages(self) -> list[dict]:
        """Build public system messages broadcast to all agents this turn."""
        cfg = self.config
        msgs: list[dict] = []

        msgs.append({"id": 0, "message": f"Turns remaining: {self.turns_remaining}"})

        # Turn 1 extras (turn_number is 0 before first increment)
        if self.turn_number == 0:
            msgs.append({"id": 0, "message": f"World size: {int(cfg.world_width)} x {int(cfg.world_height)}"})
            msgs.append({"id": 0, "message": f"Agent count: {cfg.num_agents}"})
            msgs.append({"id": 0, "message": f"Obstacle count: {len(self.obstacles)}"})

        # Flag status
        if self._flag_picked_up_last_turn:
            msgs.append({"id": 0, "message": "The flag has been picked up."})
        elif not self.flag.is_carried:  # type: ignore[union-attr]
            fx, fy = self.flag.position  # type: ignore[union-attr]
            msgs.append({"id": 0, "message": f"The flag is at: {_fmt_pos(fx, fy)}"})

        # Location broadcast — each entity independently rolls the probability
        for agent in self.agents:
            if self._rng.random() < cfg.location_broadcast_probability:
                x, y = agent.position
                msgs.append({"id": agent.numeric_id, "message": f"I am at: {_fmt_pos(x, y)}"})
        for obs in self.obstacles:
            if self._rng.random() < cfg.location_broadcast_probability:
                x, y = obs.center
                msgs.append({"id": obs.obstacle_id, "message": f"I am at: {_fmt_pos(x, y)}"})

        # Flag carrier broadcast (25% chance)
        if self.flag.is_carried:  # type: ignore[union-attr]
            agent_map = {a.agent_id: a for a in self.agents}
            carrier = agent_map[self.flag.carrier_id]  # type: ignore[index]
            if self._rng.random() < cfg.flag_carrier_broadcast_probability:
                msgs.append({"id": carrier.numeric_id, "message": "I have the flag."})

        return msgs

    # ------------------------------------------------------------------
    # Turn resolution
    # ------------------------------------------------------------------

    def run_turn(self) -> list[TurnEvent]:
        """
        Execute one full game turn.  Returns the list of TurnEvents that
        occurred (for replay logging).

        Must call initialize_game() first.
        """
        assert self.flag is not None, "Call initialize_game() before run_turn()"
        cfg = self.config
        events: list[TurnEvent] = []
        agent_map = {a.agent_id: a for a in self.agents}

        # -----------------------------------------------------------------
        # Step 1 & 2: Build message lists for all agents
        # -----------------------------------------------------------------
        pub_sys = self._build_public_system_messages()

        # Mix public system msgs with prior-turn agent messages (shuffled)
        combined_public = pub_sys + self._pending_messages
        self._rng.shuffle(combined_public)

        # Per-agent inbox: private msgs first, then shuffled public msgs
        agent_inboxes: dict[str, list[dict]] = {
            a.agent_id: self._build_private_messages(a) + combined_public
            for a in self.agents
        }

        # -----------------------------------------------------------------
        # Step 3: Call all agents concurrently
        # -----------------------------------------------------------------
        raw_responses: dict[str, list[str]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(self.agents)) as pool:
            future_map = {
                pool.submit(
                    self._call_agent,
                    aid, module,
                    agent_inboxes[aid],
                    agent_map[aid].memory,
                ): aid
                for aid, _name, module in self.agent_specs
            }
            for future in concurrent.futures.as_completed(future_map):
                aid = future_map[future]
                try:
                    response, sub_events = future.result()
                except Exception:
                    response = []
                    sub_events = [event_error(aid, traceback.format_exc(limit=3))]
                raw_responses[aid] = response
                events.extend(sub_events)

        # -----------------------------------------------------------------
        # Step 4: Parse move from each agent's response
        # -----------------------------------------------------------------
        moves: dict[str, tuple[float, float] | None] = {}
        for agent in self.agents:
            aid = agent.agent_id
            move: tuple[float, float] | None = None
            for msg_str in raw_responses.get(aid, []):
                m = _MOVE_RE.search(msg_str)
                if m:
                    distance = float(m.group(1))
                    heading = float(m.group(2)) % 360.0
                    max_move = cfg.carrier_max_move if agent.has_flag else cfg.max_move
                    distance = min(distance, max_move)
                    move = (distance, heading)
                    break
            moves[aid] = move

        # -----------------------------------------------------------------
        # Step 5: Compute desired positions (obstacle + wall sliding)
        # -----------------------------------------------------------------
        current_positions = {a.agent_id: a.position for a in self.agents}
        desired_positions: dict[str, tuple[float, float]] = {}
        move_headings: dict[str, float] = {}

        for agent in self.agents:
            aid = agent.agent_id
            move = moves[aid]
            if move is not None and move[0] > 0.0:
                distance, heading = move
                new_pos = apply_movement_absolute(
                    agent.position, distance, heading, cfg, self.obstacles
                )
                desired_positions[aid] = new_pos
                move_headings[aid] = heading
            else:
                desired_positions[aid] = agent.position

        # -----------------------------------------------------------------
        # Step 7: Pre-detect tag using DESIRED positions (before collision
        # revert).  This prevents the both-stop collision system from
        # suppressing a tag: if a tagger's intended move brings them within
        # tag_distance of the carrier, the tag is recorded here and applied
        # after positions are finalised.
        # -----------------------------------------------------------------
        pending_tag: tuple[str, str] | None = None   # (tagger_id, carrier_id)
        if self.flag.is_carried:
            pre_carrier = agent_map[self.flag.carrier_id]  # type: ignore[index]
            if pre_carrier.grace_turns_remaining == 0:
                carrier_desired = desired_positions[pre_carrier.agent_id]
                pre_taggers = [
                    a for a in self.agents
                    if a.agent_id != pre_carrier.agent_id
                    and _dist(desired_positions[a.agent_id], carrier_desired) <= cfg.tag_distance
                ]
                if pre_taggers:
                    pending_tag = (
                        self._rng.choice(pre_taggers).agent_id,
                        pre_carrier.agent_id,
                    )

        # -----------------------------------------------------------------
        # Step 8: Resolve agent-agent collisions (both-stop)
        # -----------------------------------------------------------------
        agent_ids = [a.agent_id for a in self.agents]
        final_positions = resolve_agent_collisions(
            agent_ids, desired_positions, current_positions, cfg.agent_radius
        )

        # -----------------------------------------------------------------
        # Step 9: Apply final positions and update display headings
        # -----------------------------------------------------------------
        for agent in self.agents:
            aid = agent.agent_id
            new_pos = final_positions[aid]
            agent.position = new_pos
            if new_pos != current_positions[aid] and aid in move_headings:
                agent.display_heading = move_headings[aid]

        # -----------------------------------------------------------------
        # Step 10: Flag pickup (flag on the ground)
        # -----------------------------------------------------------------
        self._flag_picked_up_last_turn = False
        if not self.flag.is_carried:
            eligible = [
                a for a in self.agents
                if _dist(a.position, self.flag.position) <= cfg.tag_distance
            ]
            if eligible:
                winner = self._rng.choice(eligible)
                self.flag.carrier_id = winner.agent_id
                winner.has_flag = True
                winner.grace_turns_remaining = cfg.grace_period_turns
                self._flag_picked_up_last_turn = True
                events.append(event_flag_pickup(winner.agent_id))

        # Update flag position to carrier position (carrier may have moved)
        if self.flag.is_carried:
            self.flag.position = agent_map[self.flag.carrier_id].position  # type: ignore[index]

        # -----------------------------------------------------------------
        # Step 11: Apply pre-detected tag (carrier with expired grace period)
        # -----------------------------------------------------------------
        self._tagged_last_turn = set()
        if pending_tag is not None:
            tagger_id, carrier_id = pending_tag
            carrier = agent_map[carrier_id]
            tagger = agent_map[tagger_id]

            events.append(event_tag(tagger_id, carrier_id))

            # Transfer flag
            carrier.has_flag = False
            self.flag.carrier_id = tagger_id
            tagger.has_flag = True
            tagger.grace_turns_remaining = cfg.grace_period_turns

            # Respawn the tagged agent
            respawn_event = self._respawn_agent(carrier)
            events.append(respawn_event)
            self._tagged_last_turn.add(carrier_id)

        # -----------------------------------------------------------------
        # Step 12: Decrement grace period for current carrier
        # -----------------------------------------------------------------
        if self.flag.is_carried:
            carrier = agent_map[self.flag.carrier_id]  # type: ignore[index]
            if carrier.grace_turns_remaining > 0:
                carrier.grace_turns_remaining -= 1

        # -----------------------------------------------------------------
        # Step 13: Score update (+1 to flag carrier)
        # -----------------------------------------------------------------
        if self.flag.is_carried:
            agent_map[self.flag.carrier_id].score += 1  # type: ignore[index]

        # -----------------------------------------------------------------
        # Step 14: Store agent messages for broadcast next turn
        # -----------------------------------------------------------------
        new_pending: list[dict] = []
        for agent in self.agents:
            aid = agent.agent_id
            for msg_str in raw_responses.get(aid, []):
                new_pending.append({"id": agent.numeric_id, "message": msg_str})
        self._pending_messages = new_pending

        # -----------------------------------------------------------------
        # Step 15: Log snapshot
        # -----------------------------------------------------------------
        self.turn_number += 1
        self.turns_remaining -= 1

        # Public messages for this turn = system msgs + agent broadcasts
        all_public_messages = pub_sys + new_pending

        self.replay.log_turn(
            turn_number=self.turn_number,
            agents=self.agents,
            flag=self.flag,
            messages=all_public_messages,
            events=events,
        )

        return events

    # ------------------------------------------------------------------
    # Full game loop
    # ------------------------------------------------------------------

    def run_game(self, seed: Optional[int] = None) -> dict:
        """
        Initialize and run a complete game.

        Returns a results dict:
            {
                "final_scores": {agent_id: score, ...},
                "rankings": [(rank, agent_id, score), ...],
                "replay": <ReplayLogger>,
            }
        """
        self.initialize_game(seed=seed)

        while self.turns_remaining > 0:
            self.run_turn()

        sorted_agents = sorted(self.agents, key=lambda a: a.score, reverse=True)
        rankings: list[tuple[int, str, int]] = []
        rank = 1
        for i, agent in enumerate(sorted_agents):
            if i > 0 and agent.score < sorted_agents[i - 1].score:
                rank = i + 1
            rankings.append((rank, agent.agent_id, agent.score))

        return {
            "final_scores": {a.agent_id: a.score for a in self.agents},
            "rankings": rankings,
            "replay": self.replay,
        }
