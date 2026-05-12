"""
game/physics.py — Movement, wall collision, and obstacle collision with sliding.

Coordinate system:
  - (0, 0) = top-left corner
  - x increases to the right
  - y increases downward
  - Heading 0° = facing up (north, -y), increasing clockwise
    => dx = sin(θ),  dy = -cos(θ)

Collision model:
  - Agents are circles of radius agent_radius (default 1.0).
  - Wall/obstacle collisions use sliding (tangential component preserved).
  - Agent-agent collisions use both-stop: if two agents would overlap,
    both revert to their positions before the move.
"""

from __future__ import annotations
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from game.config import GameConfig


# ---------------------------------------------------------------------------
# Heading / vector helpers
# ---------------------------------------------------------------------------

def heading_to_vector(heading_deg: float) -> tuple[float, float]:
    """
    Convert a heading in degrees (0=north/up, CW positive) to a unit (dx, dy).

    North is the -y direction on screen, so:
        dx = sin(heading_rad)
        dy = -cos(heading_rad)
    """
    rad = math.radians(heading_deg)
    return math.sin(rad), -math.cos(rad)


def normalize(dx: float, dy: float) -> tuple[float, float]:
    """Return a normalized (unit length) vector, or (0,0) if zero-length."""
    length = math.hypot(dx, dy)
    if length < 1e-12:
        return 0.0, 0.0
    return dx / length, dy / length


# ---------------------------------------------------------------------------
# Wall collision (AABB sliding)
# ---------------------------------------------------------------------------

def apply_wall_sliding(
    x: float, y: float,
    dx: float, dy: float,
    world_width: float,
    world_height: float,
    agent_radius: float,
) -> tuple[float, float]:
    """
    Move agent from (x, y) by (dx, dy), sliding along hard walls.

    The valid center region is [r, W-r] × [r, H-r].
    Clamping to this region IS the sliding.

    Returns the new (x, y) position.
    """
    r = agent_radius
    nx = x + dx
    ny = y + dy
    nx = max(r, min(world_width - r, nx))
    ny = max(r, min(world_height - r, ny))
    return nx, ny


# ---------------------------------------------------------------------------
# Circular obstacle collision (sweep + tangential slide)
# ---------------------------------------------------------------------------

def _segment_vs_circle_t(
    ox: float, oy: float,
    dx: float, dy: float,
    cx: float, cy: float,
    R: float,
) -> float | None:
    """
    Find the earliest t ∈ [0, 1] at which the ray (ox+t*dx, oy+t*dy) first
    intersects the circle of radius R centered at (cx, cy).

    Returns the smallest non-negative t ≤ 1, or None if no intersection.
    """
    fx = ox - cx
    fy = oy - cy

    a = dx * dx + dy * dy
    if a < 1e-12:
        return None  # zero-length move

    b = 2.0 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - R * R

    disc = b * b - 4.0 * a * c
    if disc <= 0.0:
        return None  # no real intersection (or tangent — treat as no hit)

    sqrt_disc = math.sqrt(disc)
    t1 = (-b - sqrt_disc) / (2.0 * a)
    t2 = (-b + sqrt_disc) / (2.0 * a)

    epsilon = 1e-6
    for t in (t1, t2):
        if t >= -epsilon and t <= 1.0 + epsilon:
            return max(0.0, t)

    return None


def apply_obstacle_sliding(
    x: float, y: float,
    dx: float, dy: float,
    obstacles: list,         # list[Obstacle]
    agent_radius: float,
) -> tuple[float, float]:
    """
    Move agent from (x, y) by (dx, dy), sliding along any circular obstacles.

    Two-pass algorithm to handle chained collisions.

    Returns the final (x, y) position.
    """
    for _pass in range(2):
        for obs in obstacles:
            cx, cy = obs.center
            R = obs.radius + agent_radius

            # --- Handle agent already inside obstacle ---
            dist_sq = (x - cx) ** 2 + (y - cy) ** 2
            if dist_sq < R * R:
                dist = math.sqrt(dist_sq) if dist_sq > 1e-20 else 0.0
                if dist < 1e-10:
                    x = cx + R
                else:
                    scale = R / dist
                    x = cx + (x - cx) * scale
                    y = cy + (y - cy) * scale
                continue

            # --- Sweep test ---
            t_hit = _segment_vs_circle_t(x, y, dx, dy, cx, cy, R)
            if t_hit is None:
                continue

            contact_x = x + t_hit * dx
            contact_y = y + t_hit * dy

            nx_norm, ny_norm = normalize(contact_x - cx, contact_y - cy)

            remaining_dx = dx * (1.0 - t_hit)
            remaining_dy = dy * (1.0 - t_hit)

            dot = remaining_dx * nx_norm + remaining_dy * ny_norm
            slide_dx = remaining_dx - dot * nx_norm
            slide_dy = remaining_dy - dot * ny_norm

            x, y = contact_x, contact_y
            dx, dy = slide_dx, slide_dy

    nx = x + dx
    ny = y + dy
    return nx, ny


# ---------------------------------------------------------------------------
# Public API: apply a full movement action (absolute heading)
# ---------------------------------------------------------------------------

def apply_movement_absolute(
    position: tuple[float, float],
    distance: float,
    heading_deg: float,
    config: "GameConfig",
    obstacles: list,  # list[Obstacle]
) -> tuple[float, float]:
    """
    Move from position by distance in heading_deg direction (absolute),
    applying wall and obstacle collision sliding.

    Returns the new (x, y) position.
    """
    ax, ay = position
    ddx, ddy = heading_to_vector(heading_deg)
    dx = ddx * distance
    dy = ddy * distance

    nx, ny = apply_wall_sliding(
        ax, ay, dx, dy,
        config.world_width, config.world_height, config.agent_radius,
    )

    eff_dx = nx - ax
    eff_dy = ny - ay

    nx, ny = apply_obstacle_sliding(ax, ay, eff_dx, eff_dy, obstacles, config.agent_radius)

    # Safety clamp
    r = config.agent_radius
    nx = max(r, min(config.world_width - r, nx))
    ny = max(r, min(config.world_height - r, ny))

    return nx, ny


# ---------------------------------------------------------------------------
# Agent-agent collision resolution (both-stop)
# ---------------------------------------------------------------------------

def resolve_agent_collisions(
    agent_ids: list[str],
    desired_positions: dict[str, tuple[float, float]],
    current_positions: dict[str, tuple[float, float]],
    agent_radius: float,
) -> dict[str, tuple[float, float]]:
    """
    Both-stop agent collision resolution.

    For any pair of agents whose desired positions would overlap
    (distance < 2 * agent_radius), revert BOTH to their current positions.

    Returns a dict of final positions for all agents.
    """
    final: dict[str, tuple[float, float]] = dict(desired_positions)
    n = len(agent_ids)

    for i in range(n):
        for j in range(i + 1, n):
            aid_i = agent_ids[i]
            aid_j = agent_ids[j]
            pi = final[aid_i]
            pj = final[aid_j]
            dist = math.hypot(pi[0] - pj[0], pi[1] - pj[1])
            if dist < 2.0 * agent_radius:
                final[aid_i] = current_positions[aid_i]
                final[aid_j] = current_positions[aid_j]

    return final
