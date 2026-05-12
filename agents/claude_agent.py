"""
agents/claude_agent.py — Example agent created by Claude AI.

This agent was written by Claude (Anthropic's AI assistant) as an example of
what a competitive agent might look like.  Feel free to read it, learn from it,
borrow ideas, or use it as a sparring partner when testing your own agent.
It uses only the Python standard library — no API key or external packages needed.

Strategy
--------
Three copies of this agent coordinate via a shared broadcast prefix ("CLAUDE:").
Each agent dynamically adopts one of five roles every turn:

  CAR – Flag carrier: evade enemies, use wall-repulsion to stay mobile
  GRD – Guard: man-mark the nearest enemy threat to the carrier to block their advance
  ATK – Attacker: sprint directly to the flag when it is on the ground
  HNT – Hunter: converge on the enemy carrier; fall back to nearest known enemy
  SCT – Scout: sweep toward last known flag area or world center

Coordination
------------
Every turn each agent broadcasts "CLAUDE:<ROLE>:<x>,<y>" so teammates know
each other's role and current position.  Any entity sending this prefix is
classified as a teammate; all others are tracked as potential threats.

Because team score = max(individual scores), protecting the carrier as long
as possible is the primary objective.  GRD takes priority over HNT whenever
a teammate is carrying — two guards can intercept enemies before they get
within tagging range, buying the carrier crucial extra turns.

Obstacle filtering
------------------
Agents and obstacles share the same ID pool.  We identify likely obstacles
by tracking positional stability: an entity whose broadcast position changes
less than 2.0 units across 3 or more consecutive observations is flagged as
a probable obstacle and excluded from threat calculations.
"""

import math
import re

AGENT_NAME = "Claude Agent"  # Change this if you use this file as a starting point!

# ── Game constants (match GameConfig defaults) ────────────────────────────────
_MAX_MOVE = 5.0
_CAR_MOVE = 3.75   # carrier's speed is 75 % of normal
_WORLD_W  = 150.0
_WORLD_H  = 150.0

# Wall-repulsion kicks in within this distance of any edge
_WALL_MARGIN = 22.0

# Obstacle filtering: N stable broadcasts within STABLE_THRESH units → obstacle
_STABLE_THRESH = 2.0
_STABLE_COUNT  = 3

# ── Compiled regex patterns ────────────────────────────────────────────────────
_RE_MY_ID    = re.compile(r'You are id:\s*(\d+)')
_RE_MY_POS   = re.compile(r'You are at:\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)')
_RE_AT       = re.compile(r'I am at:\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)')
_RE_FLAG_POS = re.compile(r'The flag is at:\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)')
_RE_GRACE    = re.compile(r'You have (\d+) grace turns remaining')
_RE_TEAM     = re.compile(
    r'^CLAUDE:([A-Z]+):(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)$'
)


# ── Geometry helpers ──────────────────────────────────────────────────────────

def _dist(a: tuple, b: tuple) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _heading_to(src: tuple, dst: tuple) -> float:
    """Bearing (0 = north, clockwise) from src toward dst."""
    dx, dy = dst[0] - src[0], dst[1] - src[1]
    return math.degrees(math.atan2(dx, -dy)) % 360.0


def _wall_repulsion(pos: tuple, margin: float = _WALL_MARGIN) -> tuple:
    """
    Return an (dx, dy) influence vector that pushes away from nearby walls.
    Strength scales from 0 at the margin boundary to 1.0 at the wall.
    """
    x, y = pos
    dx = dy = 0.0
    if x < margin:              dx =  (margin - x) / margin
    elif x > _WORLD_W - margin: dx = -(x - (_WORLD_W - margin)) / margin
    if y < margin:              dy =  (margin - y) / margin
    elif y > _WORLD_H - margin: dy = -(y - (_WORLD_H - margin)) / margin
    return dx, dy


def _blend_heading(base_h: float, dx: float, dy: float, w: float = 0.55) -> float:
    """Blend a base heading (degrees) with a (dx,dy) influence vector."""
    bx =  math.sin(math.radians(base_h))
    by = -math.cos(math.radians(base_h))
    nx, ny = bx + dx * w, by + dy * w
    mag = math.hypot(nx, ny)
    return math.degrees(math.atan2(nx, -ny)) % 360.0 if mag > 1e-6 else base_h


def _move_cmd(src: tuple, dst: tuple, speed: float):
    """Return (move_str, heading) toward dst, or (None, None) if already there."""
    d = _dist(src, dst)
    if d < 0.01:
        return None, None
    h = _heading_to(src, dst)
    return f"Move: {min(speed, d):.2f} at {h:.1f}", h


def _real_enemies(enemies: dict, obstacle_ids: set) -> dict:
    """Filter the enemies dict to exclude confirmed obstacles."""
    return {k: v for k, v in enemies.items() if k not in obstacle_ids}


# ── Role-specific movement ────────────────────────────────────────────────────

def _do_carrier(my_pos: tuple, heading: float, enemies: dict,
                obstacle_ids: set, grace_turns: int) -> tuple:
    """
    Evade all known non-obstacle enemies.
    Blend the away-from-nearest-threat heading with wall-repulsion
    so the carrier stays mobile in open space.
    """
    threats = _real_enemies(enemies, obstacle_ids)
    wx, wy  = _wall_repulsion(my_pos)
    center  = (_WORLD_W / 2, _WORLD_H / 2)

    if threats:
        nearest = min(threats.values(), key=lambda p: _dist(my_pos, p))
        away_h  = (_heading_to(my_pos, nearest) + 180.0) % 360.0
        h       = _blend_heading(away_h, wx, wy, w=0.5)
    else:
        # No visible threats — drift toward center (maximises escape routes)
        base_h = _heading_to(my_pos, center)
        h      = _blend_heading(base_h, wx, wy, w=0.25)

    return f"Move: {_CAR_MOVE:.2f} at {h:.1f}", h


def _do_guard(my_pos: tuple, heading: float,
              carrier_pos: tuple, enemies: dict, obstacle_ids: set,
              my_id: int, teammate_ids: list) -> tuple:
    """
    Man-mark the enemy closest to our carrier.

    Strategy: move directly toward the nearest threat to the carrier.
    Getting within 2 * agent_radius of an enemy causes a both-stop
    collision: the enemy cannot advance this turn, buying the carrier time.

    When two guards are active, the second guard targets the second-closest
    enemy (based on numeric ID rank to avoid both guards locking the same one).
    """
    threats = _real_enemies(enemies, obstacle_ids)
    if not threats:
        # No visible threats — shadow the carrier
        cmd, h = _move_cmd(my_pos, carrier_pos, _MAX_MOVE)
        return (cmd or f"Move: {_MAX_MOVE:.2f} at {heading:.1f}",
                h if h is not None else heading)

    # Sort enemies by distance to carrier
    sorted_threats = sorted(threats.items(), key=lambda kv: _dist(carrier_pos, kv[1]))

    # Rank among all known teammates: lower numeric IDs guard the closer threats.
    guard_rank = sum(1 for tid in teammate_ids if tid is not None and tid < my_id)
    target_idx = min(guard_rank, len(sorted_threats) - 1)
    _, target_pos = sorted_threats[target_idx]

    # Move toward the threat to intercept / block them
    cmd, h = _move_cmd(my_pos, target_pos, _MAX_MOVE)
    return (cmd or f"Move: {_MAX_MOVE:.2f} at {heading:.1f}",
            h if h is not None else heading)


def _do_attacker(my_pos: tuple, heading: float, flag_pos: tuple) -> tuple:
    """Sprint directly to the flag at maximum speed."""
    cmd, h = _move_cmd(my_pos, flag_pos, _MAX_MOVE)
    return (cmd or f"Move: {_MAX_MOVE:.2f} at {heading:.1f}",
            h if h is not None else heading)


def _do_hunter(my_pos: tuple, heading: float,
               target: tuple) -> tuple:
    """Converge on the target (enemy carrier or best estimate) at max speed."""
    cmd, h = _move_cmd(my_pos, target, _MAX_MOVE)
    return (cmd or f"Move: {_MAX_MOVE:.2f} at {heading:.1f}",
            h if h is not None else heading)


def _do_scout(my_pos: tuple, heading: float, flag_pos) -> tuple:
    """Move toward last known flag area, or world center when unknown."""
    target = flag_pos if flag_pos is not None else (_WORLD_W / 2, _WORLD_H / 2)
    cmd, h = _move_cmd(my_pos, target, _MAX_MOVE)
    if cmd is None:
        new_h = (heading + 7.0) % 360.0
        return f"Move: {_MAX_MOVE:.2f} at {new_h:.1f}", new_h
    return cmd, h


# ── Main entry point ──────────────────────────────────────────────────────────

def agent_action(messages: list[dict], memory: dict) -> list[str]:
    """
    Called every turn by the game engine.

    Parameters
    ----------
    messages : list[dict]
        {"id": int, "message": str} dicts.  id=0 → system; id=N → broadcast.
    memory : dict
        Mutable dict that persists across all turns for this agent instance.

    Returns
    -------
    list[str]
        0–2 strings; first "Move: ..." drives movement,
        second string is broadcast to all agents next turn.
    """

    # ── Restore state from memory ─────────────────────────────────────────────
    my_id            = memory.get("my_id")
    my_pos           = memory.get("my_pos")
    heading          = memory.get("heading", 180.0)
    have_flag        = False
    grace_turns      = 0
    flag_pos         = memory.get("flag_pos")          # (x,y) or None
    flag_on_ground   = memory.get("flag_on_ground", True)
    # teammates: numeric_id → {"pos": (x,y), "role": str}
    teammates        = memory.get("teammates", {})
    # enemies:  numeric_id → (x,y)  — non-teammates, potential threats
    enemies          = memory.get("enemies", {})
    # obstacle_ids: set of numeric_ids confirmed as stationary (obstacles)
    obstacle_ids     = memory.get("obstacle_ids", set())
    # For obstacle detection: id → [last_pos, stable_count]
    entity_track     = memory.get("entity_track", {})
    team_carrier_id  = memory.get("team_carrier_id")  # teammate numeric_id carrying flag
    enemy_carrier_id = memory.get("enemy_carrier_id") # enemy numeric_id carrying flag
    my_turn          = memory.get("my_turn", 0)
    my_turn         += 1

    # ── Parse incoming messages ───────────────────────────────────────────────
    for msg in messages:
        mid  = msg["id"]
        text = msg["message"]

        if mid == 0:
            # ── System / private messages ─────────────────────────────────────
            m = _RE_MY_ID.search(text)
            if m:
                my_id = int(m.group(1))

            m = _RE_MY_POS.search(text)
            if m:
                my_pos = (float(m.group(1)), float(m.group(2)))

            if "You have the flag." in text:
                have_flag = True

            m = _RE_GRACE.search(text)
            if m:
                grace_turns = int(m.group(1))

            if "You have been tagged" in text:
                # Respawned — stale carrier data is unreliable
                team_carrier_id  = None
                enemy_carrier_id = None

            m = _RE_FLAG_POS.search(text)
            if m:
                flag_pos         = (float(m.group(1)), float(m.group(2)))
                flag_on_ground   = True
                enemy_carrier_id = None   # flag is on ground, no enemy carrier

            if "The flag has been picked up." in text:
                flag_on_ground = False
                # flag_pos retains the pickup-area position — useful HNT fallback

        else:
            # ── Broadcast from another entity ─────────────────────────────────
            if mid == my_id:
                continue   # ignore self-echo

            # ── Teammate detection via CLAUDE: prefix ─────────────────────────
            m = _RE_TEAM.match(text)
            if m:
                role_tag = m.group(1)
                t_pos    = (float(m.group(2)), float(m.group(3)))
                old_info = teammates.get(mid, {})
                teammates[mid] = {"pos": t_pos, "role": role_tag}
                enemies.pop(mid, None)      # confirmed teammate
                obstacle_ids.discard(mid)   # definitely not an obstacle
                entity_track.pop(mid, None)

                if role_tag == "CAR":
                    team_carrier_id  = mid
                    flag_pos         = t_pos   # carrier's position = flag position
                    flag_on_ground   = False
                    enemy_carrier_id = None
                elif old_info.get("role") == "CAR":
                    # Teammate was carrier but is no longer — they got tagged
                    # flag_pos still holds their last position (good HNT target)
                    if team_carrier_id == mid:
                        team_carrier_id = None
                continue

            # ── Unknown entity — track position, classify as enemy or obstacle ─
            pos_match = _RE_AT.search(text)
            if pos_match and mid not in teammates:
                pos = (float(pos_match.group(1)), float(pos_match.group(2)))

                # Obstacle detection: check if position is stable over broadcasts
                if mid in entity_track:
                    prev_pos, stable_count = entity_track[mid][0], entity_track[mid][1]
                    if _dist(prev_pos, pos) < _STABLE_THRESH:
                        stable_count += 1
                        if stable_count >= _STABLE_COUNT:
                            obstacle_ids.add(mid)
                            enemies.pop(mid, None)
                    else:
                        # Moving — definitely an agent, reset stability counter
                        stable_count = 0
                        obstacle_ids.discard(mid)
                    entity_track[mid] = [pos, stable_count, my_turn]
                else:
                    entity_track[mid] = [pos, 0, my_turn]

                if mid not in obstacle_ids:
                    enemies[mid] = pos

            # ── Enemy flag carrier detection ──────────────────────────────────
            if "I have the flag." in text and mid not in teammates:
                enemy_carrier_id = mid
                if mid in enemies:
                    flag_pos       = enemies[mid]
                    flag_on_ground = False

    # ── Validate team_carrier_id: clear if that teammate is no longer CAR ─────
    if team_carrier_id is not None:
        info = teammates.get(team_carrier_id, {})
        if info.get("role") not in ("CAR", None):
            team_carrier_id = None

    # ── I have the flag: I am the carrier, not a guard ───────────────────────
    if have_flag:
        team_carrier_id = None  # don't confuse guards (they learn from my broadcast)

    # ── Remove self from enemies (stale entries) ──────────────────────────────
    if my_id is not None:
        enemies.pop(my_id, None)
        obstacle_ids.discard(my_id)

    # ── Persist updated state ─────────────────────────────────────────────────
    memory.update({
        "my_id":            my_id,
        "my_pos":           my_pos,
        "heading":          heading,
        "flag_pos":         flag_pos,
        "flag_on_ground":   flag_on_ground,
        "teammates":        teammates,
        "enemies":          enemies,
        "obstacle_ids":     obstacle_ids,
        "entity_track":     entity_track,
        "team_carrier_id":  team_carrier_id,
        "enemy_carrier_id": enemy_carrier_id,
        "my_turn":          my_turn,
    })

    if my_pos is None:
        return []   # no position yet — wait one turn

    # ── Stuck detection ───────────────────────────────────────────────────────
    # Position identical to last turn means a collision stopped us.
    # Applied after role execution (below) for all roles except GRD, where
    # being locked against an enemy is intentional blocking behaviour.
    prev_pos = memory.get("prev_pos")
    stuck    = prev_pos is not None and my_pos == prev_pos
    memory["prev_pos"] = my_pos

    # ── Determine role ────────────────────────────────────────────────────────
    carrier_pos   = None
    teammate_ids  = list(teammates.keys())  # all known teammate numeric_ids

    if team_carrier_id is not None and team_carrier_id in teammates:
        carrier_pos = teammates[team_carrier_id].get("pos")

    if have_flag:
        role = "CAR"
    elif carrier_pos is not None:
        role = "GRD"
    elif flag_on_ground and flag_pos is not None:
        role = "ATK"
    elif not flag_on_ground or enemy_carrier_id is not None:
        role = "HNT"
    else:
        role = "SCT"

    # ── Execute role ──────────────────────────────────────────────────────────
    if role == "CAR":
        move_cmd, new_heading = _do_carrier(
            my_pos, heading, enemies, obstacle_ids, grace_turns
        )

    elif role == "GRD":
        move_cmd, new_heading = _do_guard(
            my_pos, heading, carrier_pos, enemies, obstacle_ids,
            my_id, teammate_ids
        )

    elif role == "ATK":
        move_cmd, new_heading = _do_attacker(my_pos, heading, flag_pos)

    elif role == "HNT":
        # Target priority:
        # 1. Known enemy carrier with a recently-seen position
        # 2. Freshest real enemy near last flag position (seen within 8 turns)
        # 3. Last known flag position (carrier started near here)
        # 4. Scout
        target       = None
        real_foes    = _real_enemies(enemies, obstacle_ids)
        cur_turn     = memory.get("my_turn", 0)

        if enemy_carrier_id is not None and enemy_carrier_id in real_foes:
            # Check freshness of this position
            ect_info = entity_track.get(enemy_carrier_id)
            age = cur_turn - (ect_info[2] if ect_info and len(ect_info) > 2 else 0)
            if age <= 12:  # position seen within 12 turns — still useful
                target = real_foes[enemy_carrier_id]

        if target is None and real_foes and flag_pos is not None:
            # Prefer recently-seen enemies near the flag's last position
            fresh_foes = {
                k: v for k, v in real_foes.items()
                if (cur_turn - (entity_track.get(k, [None, 0, 0])[2])) <= 8
            }
            pool = fresh_foes if fresh_foes else real_foes
            target = min(pool.values(), key=lambda p: _dist(flag_pos, p))

        if target is None and flag_pos is not None:
            target = flag_pos

        if target is not None:
            move_cmd, new_heading = _do_hunter(my_pos, heading, target)
        else:
            move_cmd, new_heading = _do_scout(my_pos, heading, flag_pos)

    else:  # SCT
        move_cmd, new_heading = _do_scout(my_pos, heading, flag_pos)

    # ── Stuck correction (non-guard roles only) ───────────────────────────────
    # Rotate 90° to angle around whatever blocked us last turn.
    # Guards are exempt: being locked against an enemy is their job.
    if stuck and role != "GRD":
        new_heading = (new_heading + 90.0) % 360.0
        speed       = _CAR_MOVE if role == "CAR" else _MAX_MOVE
        move_cmd    = f"Move: {speed:.2f} at {new_heading:.1f}"

    memory["heading"] = new_heading

    # ── Broadcast role + position to teammates ────────────────────────────────
    x, y      = my_pos
    broadcast = f"CLAUDE:{role}:{x:.0f},{y:.0f}"

    result = []
    if move_cmd:
        result.append(move_cmd)
    result.append(broadcast)
    return result[:2]
