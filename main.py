"""
main.py — CLI entry point for the BYU-I Capture the Flag competition game engine.

Usage
-----
Free-for-all (one agent file per participant):
    python main.py agents/starter_agent.py my_agent.py

3v3 tournament (two agent files, three copies each):
    python main.py alice.py bob.py --team-size 3

3v3v3 tournament (three agent files, three copies each):
    python main.py alice.py bob.py carol.py --team-size 3

In team mode the reported score per team is the MAX score among that team's
three agents.  A fixed seed is recommended for fair comparisons:
    python main.py alice.py bob.py --team-size 3 --seed 42

All options
-----------
    agent_files         Agent .py file(s) — one per team (or 2–8 for free-for-all)
    --team-size INT     Spawn this many copies of each file [default: 1]
    --output PATH       Where to save the JSON replay  [default: replay.json]
    --seed INT          Random seed for reproducibility  [default: random]
    --turns INT         Number of turns  [default: 500]
    --width FLOAT       World width  [default: 150]
    --height FLOAT      World height  [default: 150]
    --obstacles INT     Number of obstacles  [default: 10]
    --timeout FLOAT     Agent action timeout in seconds  [default: 10]
    --quiet             Suppress per-turn progress output
"""

import argparse
import random
import sys
import os

from game.config import GameConfig
from game.engine import GameEngine, load_agent_module

# System character sprites — one is chosen at random for each agent.
_SYSTEM_SPRITES = [f"sprites/characters/agent{i}.png" for i in range(1, 7)]

# Tint colors — one per agent file (hash-stable so same file → same hue).
_TINT_COLORS = [
    '#ff9999',  # red
    '#99aaff',  # blue
    '#99ffbb',  # green
    '#ffdd88',  # orange
    '#dd99ff',  # purple
    '#ff99dd',  # pink
    '#88eeff',  # cyan
    '#eeff99',  # lime
]


def _team_tint(team_index: int) -> str:
    """Return the tint color for the Nth team (0-based)."""
    return _TINT_COLORS[team_index % len(_TINT_COLORS)]


# ---------------------------------------------------------------------------
# CLI argument parsing
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Run a BYU-I Capture the Flag competition game.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "agent_files",
        nargs="+",
        metavar="AGENT_FILE",
        help="Path(s) to agent Python files. One per team in tournament mode.",
    )
    p.add_argument(
        "--team-size",
        type=int,
        default=1,
        metavar="INT",
        help="Spawn this many copies of each agent file (e.g. 3 for 3v3 or 3v3v3). "
             "Team score = max of the team's individual agent scores. (default: 1)",
    )
    p.add_argument(
        "--output", "-o",
        default="replay.json",
        metavar="PATH",
        help="Output file for the JSON replay log (default: replay.json).",
    )
    p.add_argument(
        "--seed",
        type=int,
        default=None,
        metavar="INT",
        help="Random seed for reproducibility.",
    )
    p.add_argument(
        "--turns",
        type=int,
        default=500,
        metavar="INT",
        help="Number of game turns (default: 500).",
    )
    p.add_argument(
        "--width",
        type=float,
        default=150.0,
        metavar="FLOAT",
        help="World width in units (default: 150).",
    )
    p.add_argument(
        "--height",
        type=float,
        default=150.0,
        metavar="FLOAT",
        help="World height in units (default: 150).",
    )
    p.add_argument(
        "--obstacles",
        type=int,
        default=10,
        metavar="INT",
        help="Number of circular obstacles (default: 10).",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        metavar="FLOAT",
        help="Per-agent action timeout in seconds (default: 10).",
    )
    p.add_argument(
        "--quiet", "-q",
        action="store_true",
        help="Suppress progress output (still prints final scores).",
    )
    return p


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    team_size   = args.team_size
    n_files     = len(args.agent_files)
    n_total     = n_files * team_size

    # --- Validate ---
    if team_size < 1:
        print("ERROR: --team-size must be at least 1.", file=sys.stderr)
        return 1
    if team_size == 1:
        if not (2 <= n_total <= 9):
            print(f"ERROR: Expected 2–9 agent files, got {n_files}.", file=sys.stderr)
            return 1
    else:
        if not (2 <= n_files <= 3):
            print(f"ERROR: --team-size {team_size} requires 2 or 3 agent files "
                  f"(got {n_files}).", file=sys.stderr)
            return 1

    # Unique files in original order (for team grouping)
    unique_filepaths: list[str] = list(dict.fromkeys(args.agent_files))

    # Expand: [a.py, b.py] with team_size=3 → [a,a,a, b,b,b]
    expanded_files: list[str] = []
    for fp in args.agent_files:
        expanded_files.extend([fp] * team_size)

    # --- Load agent modules ---
    agent_specs:   list[tuple[str, str, object]] = []
    agent_sprites: dict[str, str] = {}
    agent_tints:   dict[str, str] = {}
    agent_file:    dict[str, str] = {}   # agent_id → source filepath
    module_cache:  dict[str, object] = {}  # filepath → module (reuse across copies)

    for i, filepath in enumerate(expanded_files):
        if not os.path.isfile(filepath):
            print(f"ERROR: Agent file not found: {filepath!r}", file=sys.stderr)
            return 1
        agent_id  = f"agent_{i}"
        base_name = os.path.splitext(os.path.basename(filepath))[0]
        if team_size > 1:
            copy_num = expanded_files[:i].count(filepath) + 1
            name = f"{base_name}_{copy_num}"
        else:
            name = base_name if expanded_files[:i].count(filepath) == 0 else f"{base_name}_{i}"

        if filepath not in module_cache:
            try:
                module_cache[filepath] = load_agent_module(filepath, agent_id)
            except Exception as exc:
                print(f"ERROR loading agent {filepath!r}: {exc}", file=sys.stderr)
                return 1
        module = module_cache[filepath]

        agent_specs.append((agent_id, name, module))
        agent_sprites[agent_id] = random.choice(_SYSTEM_SPRITES)
        agent_tints[agent_id]   = (
            _team_tint(unique_filepaths.index(filepath)) if team_size > 1 else ""
        )
        agent_file[agent_id]    = filepath
        if not args.quiet:
            print(f"  Loaded agent [{agent_id}] {name!r}  ({filepath})")

    # --- Build config ---
    config = GameConfig(
        world_width=args.width,
        world_height=args.height,
        num_agents=n_total,
        max_turns=args.turns,
        obstacle_count=args.obstacles,
        action_timeout_seconds=args.timeout,
    )

    # --- Run game ---
    engine = GameEngine(config=config, agent_specs=agent_specs)

    if not args.quiet:
        mode = (f"{n_files}v" * n_files).rstrip("v") if team_size > 1 else "free-for-all"
        print(f"\nStarting game: {n_total} agents ({mode}, team size {team_size}), "
              f"{args.turns} turns, world {args.width}×{args.height}"
              if team_size > 1 else
              f"\nStarting game: {n_total} agents, {args.turns} turns, "
              f"world {args.width}×{args.height}")
        if args.seed is not None:
            print(f"  Random seed: {args.seed}")

    results = engine.run_game(seed=args.seed)

    # --- Print results ---
    print("\n=== Final Scores ===")
    for rank, agent_id, score in results["rankings"]:
        name = next(name for aid, name, _ in agent_specs if aid == agent_id)
        print(f"  #{rank:>2}  [{agent_id}] {name:<30}  {score} pts")

    if team_size > 1:
        print("\n--- Team Scores (max individual score per team) ---")
        team_results = []
        for fp in unique_filepaths:
            team_name = os.path.splitext(os.path.basename(fp))[0]
            team_ids  = [aid for aid, src in agent_file.items() if src == fp]
            max_score = max(results["final_scores"][aid] for aid in team_ids)
            team_results.append((team_name, max_score))
        team_results.sort(key=lambda x: -x[1])
        for rank, (name, score) in enumerate(team_results, 1):
            print(f"  #{rank}  {name:<30}  {score} pts")

    # --- Save replay ---
    engine.replay.save(
        filepath=args.output,
        config=config,
        agent_specs=agent_specs,
        obstacles=engine.obstacles,
        initial_flag_position=engine.initial_flag_position,
        final_scores=results["final_scores"],
        sprites=agent_sprites,
        tints=agent_tints,
    )

    return 0


if __name__ == "__main__":
    sys.exit(main())
