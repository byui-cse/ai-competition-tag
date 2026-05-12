"""
viewer/live_server.py — Real-time game server for human-vs-AI BYU-I Capture the Flag.

Runs a game in real-time with one human player and N AI agents.
The browser sends keyboard state + optional chat text via POST /live/action.
The server streams game state after each tick via SSE at GET /live/stream.

Movement controls (browser)
----------------------------
    W / ↑   — move up
    S / ↓   — move down
    A / ←   — move left
    D / →   — move right
    Chat input + Enter — send an arbitrary chat message

Usage
-----
    # One AI opponent:
    python3 viewer/live_server.py agents/starter_agent.py

    # Three AI opponents at 10 ticks/s:
    python3 viewer/live_server.py agents/starter_agent.py agents/starter_agent.py \\
        agents/starter_agent.py --tick-rate 10 --seed 42

    python3 viewer/live_server.py agents/starter_agent.py --no-browser

Press Ctrl-C to stop.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import random
import socketserver
import sys
import threading
import time
import traceback
import webbrowser

# ── Project root on sys.path so "game.*" imports work ────────────────────────
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)

VIEWER_DIR = os.path.dirname(os.path.abspath(__file__))

from game.config import GameConfig
from game.engine import GameEngine, load_agent_module

import agents.human_agent as _human_agent


# ---------------------------------------------------------------------------
# Shared state (game loop → SSE handlers)
# ---------------------------------------------------------------------------

_state_cond    = threading.Condition()
_current_state: dict = {}
_state_version: int  = 0
_game_over:     bool = False


# ---------------------------------------------------------------------------
# Human player movement
# ---------------------------------------------------------------------------

_MAX_MOVE = 5.0

# Cardinal headings (degrees, clockwise from north)
_HEADING_UP    =   0.0
_HEADING_RIGHT =  90.0
_HEADING_DOWN  = 180.0
_HEADING_LEFT  = 270.0

# Diagonal headings
_HEADING_UP_RIGHT   =  45.0
_HEADING_DOWN_RIGHT = 135.0
_HEADING_DOWN_LEFT  = 225.0
_HEADING_UP_LEFT    = 315.0


def _process_action(keys: dict, chat: str | None) -> None:
    """
    Map arrow-key / WASD state to a cardinal (or diagonal) move message
    and build the human player's message list for this tick.
    """
    up    = bool(keys.get("ArrowUp")    or keys.get("w") or keys.get("W"))
    down  = bool(keys.get("ArrowDown")  or keys.get("s") or keys.get("S"))
    left  = bool(keys.get("ArrowLeft")  or keys.get("a") or keys.get("A"))
    right = bool(keys.get("ArrowRight") or keys.get("d") or keys.get("D"))

    heading: float | None = None
    if up and right:
        heading = _HEADING_UP_RIGHT
    elif down and right:
        heading = _HEADING_DOWN_RIGHT
    elif down and left:
        heading = _HEADING_DOWN_LEFT
    elif up and left:
        heading = _HEADING_UP_LEFT
    elif up:
        heading = _HEADING_UP
    elif down:
        heading = _HEADING_DOWN
    elif left:
        heading = _HEADING_LEFT
    elif right:
        heading = _HEADING_RIGHT

    messages: list[str] = []
    if heading is not None:
        messages.append(f"Move: {_MAX_MOVE} at {heading:.1f}")
    if chat and len(messages) < 2:
        messages.append(chat)

    _human_agent._set_messages(messages)


# ---------------------------------------------------------------------------
# State serialization
# ---------------------------------------------------------------------------

def _serialize(
    engine: GameEngine,
    events: list,
    human_id: str,
    agent_meta: list[dict],
    turn_messages: list[dict],
) -> dict:
    """Build the SSE payload from the current engine state."""
    cfg = engine.config
    _name_map = {m["agent_id"]: m["name"] for m in agent_meta}

    agents_data = [
        {
            "agent_id":              a.agent_id,
            "name":                  _name_map.get(a.agent_id, a.agent_id),
            "position":              list(a.position),
            "heading":               a.display_heading,
            "score":                 a.score,
            "has_flag":              a.has_flag,
            "grace_turns_remaining": a.grace_turns_remaining,
            "is_human":              a.agent_id == human_id,
        }
        for a in engine.agents
    ]

    flag = engine.flag
    flag_data = {
        "position":   list(flag.position),
        "is_carried": flag.is_carried,
        "carrier_id": flag.carrier_id,
    }

    obstacles_data = [
        {"center": list(obs.center), "radius": obs.radius}
        for obs in engine.obstacles
    ]

    return {
        "turn_number":    engine.turn_number,
        "max_turns":      cfg.max_turns,
        "game_over":      engine.turns_remaining <= 0,
        "human_agent_id": human_id,
        "config": {
            "world_width":  cfg.world_width,
            "world_height": cfg.world_height,
            "max_turns":    cfg.max_turns,
            "tag_distance": cfg.tag_distance,
        },
        "agents_meta": agent_meta,
        "obstacles":   obstacles_data,
        "agents":      agents_data,
        "flag":        flag_data,
        "events":      [ev.to_dict() for ev in events],
        "messages":    turn_messages,
    }


# ---------------------------------------------------------------------------
# Game loop (background daemon thread)
# ---------------------------------------------------------------------------

def _game_loop(
    engine: GameEngine,
    tick_interval: float,
    human_id: str,
    agent_meta: list[dict],
) -> None:
    global _current_state, _state_version, _game_over

    _human_agent._set_messages([])

    # Publish initial pre-turn state so the browser has something to draw
    initial = _serialize(engine, [], human_id, agent_meta, [])
    with _state_cond:
        _current_state = initial
        _state_version += 1
        _state_cond.notify_all()

    while engine.turns_remaining > 0:
        t0 = time.monotonic()

        try:
            events = engine.run_turn()
        except Exception:
            traceback.print_exc()
            break

        # Pull public messages from the last logged turn
        turn_messages: list[dict] = []
        if engine.replay._turns:
            turn_messages = engine.replay._turns[-1].get("messages", [])

        state = _serialize(engine, events, human_id, agent_meta, turn_messages)
        with _state_cond:
            _current_state = state
            _state_version += 1
            _state_cond.notify_all()

        elapsed = time.monotonic() - t0
        if elapsed < tick_interval:
            time.sleep(tick_interval - elapsed)

    with _state_cond:
        _game_over = True
        _state_cond.notify_all()

    print("Game over.")


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js":   "application/javascript; charset=utf-8",
    ".css":  "text/css; charset=utf-8",
    ".svg":  "image/svg+xml",
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
}

# System character sprites — live play is FFA, so no tint overlays are used.
_SYSTEM_SPRITES = [f"sprites/characters/agent{i}.png" for i in range(1, 7)]


def _sprite_for(filepath: str, module: object) -> str:
    custom = getattr(module, "AGENT_SPRITE", None)
    if custom:
        return f"sprites/characters/user-submitted/{custom}"
    return random.choice(_SYSTEM_SPRITES)


class _LiveHandler(http.server.BaseHTTPRequestHandler):

    def do_GET(self) -> None:
        if self.path == "/live/stream":
            self._sse()
        elif self.path in ("/", "/live.html"):
            self._static("live.html")
        else:
            self._static(self.path.lstrip("/"))

    def do_POST(self) -> None:
        if self.path == "/live/action":
            self._action()
        else:
            self.send_error(404)

    # -- Server-Sent Events ------------------------------------------------

    def _sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type",      "text/event-stream")
        self.send_header("Cache-Control",     "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        last_ver = -1

        with _state_cond:
            ver   = _state_version
            state = dict(_current_state)

        if state:
            try:
                self._write_sse(state)
                last_ver = ver
            except OSError:
                return

        while True:
            with _state_cond:
                if _state_version == last_ver and not _game_over:
                    _state_cond.wait(timeout=1.0)
                ver   = _state_version
                state = dict(_current_state)

            if ver > last_ver and state:
                try:
                    self._write_sse(state)
                    last_ver = ver
                except OSError:
                    return

            if _game_over and ver >= last_ver:
                return

    def _write_sse(self, data: dict) -> None:
        payload = f"data: {json.dumps(data)}\n\n"
        self.wfile.write(payload.encode("utf-8"))
        self.wfile.flush()

    # -- Human action POST -------------------------------------------------

    def _action(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", 0))
            body   = self.rfile.read(length)
            data   = json.loads(body)
            keys   = data.get("keys", {})
            chat   = data.get("chat", None) or None
            _process_action(keys, chat)
            self.send_response(204)
            self.end_headers()
        except Exception:
            self.send_error(400)

    # -- Static file serving -----------------------------------------------

    def _static(self, filename: str) -> None:
        path = os.path.join(VIEWER_DIR, filename)
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except FileNotFoundError:
            self.send_error(404, f"Not found: {filename}")
            return
        except OSError as exc:
            self.send_error(500, str(exc))
            return

        ext  = os.path.splitext(filename)[1].lower()
        mime = _MIME.get(ext, "application/octet-stream")

        self.send_response(200)
        self.send_header("Content-Type",   mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control",  "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args: object) -> None:
        pass


class _ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Threaded HTTP server so SSE connections don't block POST requests."""
    daemon_threads = True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve a live BYU-I Capture the Flag game (human vs AI).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "agents", nargs="*", metavar="AGENT_FILE",
        help="Python agent file(s) for AI opponents (1–7 files).",
    )
    parser.add_argument(
        "--human-name", default="You", metavar="NAME",
        help="Display name for the human player (default: You).",
    )
    parser.add_argument(
        "--turns", "-t", type=int, default=500, metavar="N",
        help="Number of turns to play (default: 500).",
    )
    parser.add_argument(
        "--tick-rate", type=float, default=5.0, metavar="HZ",
        help="Game ticks per second (default: 5).",
    )
    parser.add_argument(
        "--seed", type=int, default=None, metavar="INT",
        help="Random seed for world generation.",
    )
    parser.add_argument(
        "--port", "-p", type=int,
        default=int(os.environ.get("PORT", 8081)), metavar="INT",
        help="TCP port to listen on (default: $PORT env or 8081).",
    )
    parser.add_argument(
        "--no-browser", action="store_true",
        help="Do not open a browser window automatically.",
    )
    args = parser.parse_args(argv)

    # ── Validate agent count ──────────────────────────────────────────────
    num_ai    = len(args.agents)
    num_total = num_ai + 1
    if not (2 <= num_total <= 8):
        parser.error(
            f"Provide 1–7 AI agent files. Got {num_ai} "
            f"(human is always added, total would be {num_total})."
        )

    # ── Load AI agent modules ─────────────────────────────────────────────
    ai_specs: list[tuple[str, str, object]] = []
    for i, filepath in enumerate(args.agents):
        abs_path = os.path.abspath(filepath)
        if not os.path.isfile(abs_path):
            print(f"ERROR: Agent file not found: {abs_path}", file=sys.stderr)
            return 1
        agent_id = f"ai_{i}"
        try:
            module = load_agent_module(abs_path, agent_id)
        except (ImportError, AttributeError) as exc:
            print(f"ERROR loading {abs_path}: {exc}", file=sys.stderr)
            return 1
        name = getattr(
            module, "AGENT_NAME",
            os.path.splitext(os.path.basename(filepath))[0],
        )
        ai_specs.append((agent_id, name, module))

    # ── Build full agent spec list (human always last) ────────────────────
    human_id    = "human"
    agent_specs = ai_specs + [(human_id, args.human_name, _human_agent)]

    # ── Assign sprites (no tints — live play is FFA) ──────────────────────
    sprites: dict[str, str] = {}
    for i, filepath in enumerate(args.agents):
        agent_id = f"ai_{i}"
        module = ai_specs[i][2]
        sprites[agent_id] = _sprite_for(filepath, module)
    sprites[human_id] = random.choice(_SYSTEM_SPRITES)

    agent_meta = [
        {
            "agent_id":   aid,
            "name":       name,
            "is_human":   aid == human_id,
            "sprite":     sprites.get(aid, ""),
            "tint_color": "",
        }
        for aid, name, _ in agent_specs
    ]

    # ── Create engine ─────────────────────────────────────────────────────
    config = GameConfig(
        num_agents=num_total,
        max_turns=args.turns,
        action_timeout_seconds=0.05,
    )
    engine = GameEngine(config, agent_specs)
    engine.initialize_game(seed=args.seed)

    print(f"Live game: {num_total} agents, {args.turns} turns, "
          f"{args.tick_rate:.1f} ticks/s")

    # ── Start game loop ───────────────────────────────────────────────────
    tick_interval = 1.0 / args.tick_rate
    loop = threading.Thread(
        target=_game_loop,
        args=(engine, tick_interval, human_id, agent_meta),
        daemon=True,
    )
    loop.start()

    # ── Start HTTP server ─────────────────────────────────────────────────
    url    = f"http://localhost:{args.port}"
    server = _ThreadedServer(("localhost", args.port), _LiveHandler)

    print(f"Live viewer at {url}")
    print("Controls: W/↑ move forward  A/← turn left  D/→ turn right")
    print("Press Ctrl-C to stop.\n")

    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
