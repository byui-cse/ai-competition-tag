"""
viewer/server.py — Minimal HTTP server for the Capture the Flag replay viewer.

Serves the static viewer files (index.html, style.css, viewer.js) and
exposes the replay JSON at GET /api/replay.

Usage
-----
    python3 viewer/server.py --replay replay.json
    python3 viewer/server.py --replay replay.json --port 8080
    python3 viewer/server.py --replay replay.json --no-browser

Demo mode (loops through multiple replays automatically):
    python3 viewer/server.py --demo playlist.txt
    python3 viewer/server.py --demo playlist.txt --port 8080

    playlist.txt — one replay JSON path per line; lines starting with # are
    ignored (comments), blank lines are skipped.

The browser opens automatically unless --no-browser is passed.
Press Ctrl-C to stop the server.
"""

import argparse
import http.server
import json
import os
import sys
import threading
import webbrowser
from urllib.parse import urlparse, parse_qs

# Directory containing this file — used as the static file root
VIEWER_DIR = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# Request handler
# ---------------------------------------------------------------------------

class ViewerHandler(http.server.SimpleHTTPRequestHandler):
    """
    Serves:
      GET /api/demo        →  {"demo": bool, "count": int} — demo mode info
      GET /api/replay?idx=N →  replay JSON for the Nth file in demo playlist
      GET /api/replay       →  replay JSON (single-file mode, or idx=0 in demo)
      GET *                →  static files from VIEWER_DIR
    """

    # Set by main() before the server starts
    replay_path: str = ""         # single-replay mode
    demo_files: list  = []        # demo mode: ordered list of absolute paths

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/demo":
            self._serve_demo_info()
        elif path == "/api/replay":
            self._serve_replay()
        else:
            super().do_GET()

    def end_headers(self) -> None:
        """Add no-cache headers to every response so edits are always picked up."""
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _serve_demo_info(self) -> None:
        payload = json.dumps({
            "demo": bool(self.demo_files),
            "count": len(self.demo_files),
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(payload)

    def _serve_replay(self) -> None:
        if self.demo_files:
            params = parse_qs(urlparse(self.path).query)
            try:
                idx = int(params.get("idx", ["0"])[0])
            except (ValueError, IndexError):
                idx = 0
            idx = max(0, min(idx, len(self.demo_files) - 1))
            path = self.demo_files[idx]
        else:
            path = self.replay_path

        try:
            with open(path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            self.send_error(404, f"Replay file not found: {path}")
            return
        except OSError as exc:
            self.send_error(500, str(exc))
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    # Silence the per-request log lines
    def log_message(self, fmt: str, *args: object) -> None:
        pass


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _load_playlist(playlist_path: str) -> list[str]:
    """Read a playlist file; return a list of absolute replay paths."""
    files = []
    base = os.path.dirname(os.path.abspath(playlist_path))
    with open(playlist_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            p = line if os.path.isabs(line) else os.path.join(base, line)
            files.append(os.path.abspath(p))
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve the Capture the Flag replay viewer.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--replay", "-r",
        metavar="PATH",
        help="Path to a single replay JSON file produced by main.py.",
    )
    mode.add_argument(
        "--demo",
        metavar="PLAYLIST",
        help=(
            "Demo mode: path to a playlist text file with one replay JSON path "
            "per line.  Lines starting with # are treated as comments."
        ),
    )
    parser.add_argument(
        "--port", "-p",
        type=int,
        default=int(os.environ.get("PORT", 8080)),
        metavar="INT",
        help="TCP port to listen on (default: $PORT env var or 8080).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open a browser window automatically.",
    )
    args = parser.parse_args(argv)

    # ── Single-replay mode ────────────────────────────────────────────────────
    if args.replay:
        replay_path = os.path.abspath(args.replay)
        if not os.path.isfile(replay_path):
            print(f"ERROR: Replay file not found: {replay_path}", file=sys.stderr)
            return 1
        try:
            with open(replay_path) as f:
                replay = json.load(f)
            num_turns  = len(replay.get("turns", []))
            num_agents = len(replay.get("agents", []))
            print(f"Replay: {replay_path}")
            print(f"  {num_agents} agents, {num_turns} turns, "
                  f"version {replay.get('version', '?')}")
        except json.JSONDecodeError as exc:
            print(f"ERROR: Replay file is not valid JSON: {exc}", file=sys.stderr)
            return 1
        ViewerHandler.replay_path = replay_path
        ViewerHandler.demo_files  = []

    # ── Demo mode ─────────────────────────────────────────────────────────────
    else:
        playlist_path = os.path.abspath(args.demo)
        if not os.path.isfile(playlist_path):
            print(f"ERROR: Playlist file not found: {playlist_path}", file=sys.stderr)
            return 1
        demo_files = _load_playlist(playlist_path)
        if not demo_files:
            print("ERROR: Playlist is empty (no valid paths found).", file=sys.stderr)
            return 1
        errors = [p for p in demo_files if not os.path.isfile(p)]
        if errors:
            for p in errors:
                print(f"ERROR: Replay file not found: {p}", file=sys.stderr)
            return 1
        print(f"Demo mode: {len(demo_files)} replays from {playlist_path}")
        for i, p in enumerate(demo_files):
            print(f"  [{i+1}] {p}")
        ViewerHandler.demo_files  = demo_files
        ViewerHandler.replay_path = demo_files[0]  # fallback

    # Point handler at VIEWER_DIR for static files
    os.chdir(VIEWER_DIR)

    url = f"http://localhost:{args.port}"
    server = http.server.HTTPServer(("localhost", args.port), ViewerHandler)

    print(f"Viewer at {url}")
    print("Press Ctrl-C to stop.\n")

    if not args.no_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
