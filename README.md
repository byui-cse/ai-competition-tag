# BYU-I Capture the Flag — Multi-Agent Competition

A 2D competition game where autonomous agents communicate via **chat messages**
and compete to hold a flag as long as possible.
Written in pure Python (stdlib only, Python 3.10+).

---

## Table of Contents

1. [Tournament Format](#tournament-format)
2. [Competition Rules](#competition-rules)
3. [How to Submit](#how-to-submit)
4. [Game Rules](#game-rules)
5. [Requirements](#requirements)
6. [Project Layout](#project-layout)
7. [Writing an Agent](#writing-an-agent)
8. [Running a Game](#running-a-game)
9. [Watching the Replay](#watching-the-replay)
10. [Demo Mode](#demo-mode)
11. [Live Play Mode](#live-play-mode)
12. [Configuration Reference](#configuration-reference)
13. [Troubleshooting](#troubleshooting)

---

## Tournament Format

Tournaments are run as **3v3** or **3v3v3** matches.  Each student submits a
**single agent file**, and that file is run as **three separate agents** in the
same game.  Your agents share no memory with each other — each instance starts
fresh — but they will all receive the same public broadcasts and can coordinate
via the chat system if you design them to.

**Your tournament score is the highest score achieved by any one of your three
agents**, not the sum.  This means you should write an agent that is as strong
as possible individually; coordinating with teammates is a bonus strategy.

### How the tournament is run

The tournament uses a **round-robin** format: every submitted agent plays against
every other submitted agent.  Each head-to-head matchup is played across several
**random seeds** so that obstacle placement and starting positions don't determine
the outcome.  Final rankings are decided by **number of matchup wins**, with
**total points** as the tiebreaker.

### Quick start

```bash
# Test your agent in a 3v3 against the starter agent (recommended before submitting)
python3 main.py my_agent.py agents/starter_agent.py --team-size 3

# 3v3v3 across three different agents
python3 main.py alice.py bob.py carol.py --team-size 3

# Reproducible result with a fixed seed
python3 main.py my_agent.py agents/starter_agent.py --team-size 3 --seed 42
```

The output shows both individual agent scores and the **team summary**:

```
=== Final Scores ===
  # 1  [agent_0] my_agent_1              187 pts
  # 2  [agent_1] my_agent_2              164 pts
  # 3  [agent_3] starter_agent_1         143 pts
  # 4  [agent_2] my_agent_3              121 pts
  # 5  [agent_4] starter_agent_2          98 pts
  # 6  [agent_5] starter_agent_3          87 pts

--- Team Scores (max individual score per team) ---
  #1  my_agent                        187 pts
  #2  starter_agent                   143 pts
```

---

## Competition Rules

* **AI tools are welcome.** Use ChatGPT, Claude, Copilot, or any other tool you
  like to help write your agent — this is an AI competition after all.
* Your submission must be a **single `.py` file** that follows the agent rules
  in [Writing an Agent](#writing-an-agent).
* **Standard library only** — no third-party packages (`numpy`, `requests`, etc.).
  The tournament environment has none installed.
* Your agent must return within the **10-second per-turn timeout**.  Agents that
  exceed it produce no action for that turn — they won't crash the tournament,
  but they won't score either.
* Be a good sport: don't write agents designed to crash the game engine or
  exploit engine bugs.

---

## How to Submit

1. **Name your file** `lastname_agent.py` — e.g. `smith_agent.py`.
2. **Test locally** before submitting.  At minimum, run one game against the
   starter agent:
   ```bash
   python3 main.py my_agent.py agents/starter_agent.py --team-size 3
   ```
3. **Submit via Google Form:** **[https://forms.gle/a2t4tuhKdtxHay2t9](https://forms.gle/a2t4tuhKdtxHay2t9)**

The form will ask for your name, email, the display name for your agent, and
your `.py` file.

---

## Game Rules

* A **flag** is placed randomly in a 150 × 150 world filled with circular obstacles.
* **2–8 agents** compete simultaneously.
* Each turn, every agent receives a list of **chat messages** and may respond with
  **0–2 plain-text strings** — one of which may be a move command.
* An agent picks up the flag by moving within **2 units** of it.
* The **flag carrier scores +1 point every turn** they hold the flag.
* Any other agent can **tag** the carrier by getting within 2 units — the carrier
  is respawned elsewhere and the tagger takes the flag.
* After picking up or receiving the flag there is a **3-turn grace period** during
  which the carrier cannot be tagged.
* The **flag carrier moves at 75%** of normal speed (3.75 units/turn max).
* The game ends after **500 turns**.  Highest score wins.

---

## Requirements

* **Python 3.10 or newer**
* No third-party packages — the entire engine uses the standard library only.

```bash
python3 --version   # must be 3.10+
```

---

## Project Layout

```
.
├── main.py                  # CLI: run a game, save a replay
├── SPEC.md                  # Complete formal game specification
│
├── game/                    # Game engine (do not modify)
│   ├── config.py            # GameConfig dataclass
│   ├── engine.py            # Turn resolution, agent calling
│   ├── models.py            # AgentState, Flag, Obstacle, TurnEvent
│   ├── physics.py           # Movement & collision
│   └── replay.py            # Replay logger
│
├── agents/
│   ├── starter_agent.py     # Starter template — read this first!
│   ├── claude_agent.py      # Example agent written by Claude AI
│   └── human_agent.py       # Used by live play mode (do not modify)
│
└── viewer/
    ├── server.py            # Replay viewer server
    ├── index.html           # Replay viewer UI
    ├── viewer.js            # Replay viewer logic
    ├── style.css            # Shared dark-theme CSS
    ├── live_server.py       # Live play server (human vs AI)
    ├── live.html            # Live play UI
    └── live.js              # Live play client logic
```

---

## Writing an Agent

Your agent is a **single `.py` file** that exposes one function:

```python
def agent_action(messages: list[dict], memory: dict) -> list[str]:
    ...
```

That's it — no imports from the game package needed.

### Parameters

| Parameter | Type | Description |
|---|---|---|
| `messages` | `list[dict]` | Inbox for this turn. Each dict: `{"id": int, "message": str}`. |
| `memory` | `dict` | Mutable persistent dict. May contain any Python objects. Persists across all turns. |

### Return value

A `list` of **0–2 strings**. All returned strings are broadcast to all agents
next turn (with your numeric ID as sender).

At most **one string may be a move command** (see [Move format](#move-format)).
Any additional strings are broadcast as chat.

### Message format

Every message has the form:

```python
{"id": 42, "message": "Some text here"}
```

* `id = 0` — system message (from the engine)
* `id = N` (N ≥ 100) — broadcast from the entity with that numeric ID

Your inbox each turn is ordered: **private system messages first**, then all
public messages (system + prior-turn agent broadcasts) **shuffled together**.

### System messages you receive (private — only you see these)

| Message | When |
|---|---|
| `"You are id: N"` | Every turn |
| `"You are at: X, Y"` | Every turn |
| `"You have the flag."` | Every turn you hold the flag |
| `"You have N grace turns remaining."` | When N > 0 |
| `"You have been tagged, and have respawned."` | First turn after being tagged |

### System messages everyone sees (public)

| Message | When |
|---|---|
| `"Turns remaining: N"` | Every turn |
| `"World size: W x H"` | Turn 1 only |
| `"Agent count: N"` | Turn 1 only |
| `"Obstacle count: N"` | Turn 1 only |
| `"The flag is at: X, Y"` | Every turn the flag is on the ground |
| `"The flag has been picked up."` | The turn after flag pickup |

### Probabilistic broadcasts (25% chance each turn)

| Sender | Message |
|---|---|
| Every agent AND every obstacle | `"I am at: X, Y"` |
| The current flag carrier | `"I have the flag."` |

> **Note:** Obstacles broadcast `"I am at: X, Y"` too — you can't tell from
> the numeric ID alone whether a broadcaster is an agent or an obstacle.
> IDs are assigned from a shared pool (100–999) at game start.

### Move format

```
Move: <distance> at <heading>
Move: <distance> at <heading> degrees
```

* **distance** — positive float, clamped to `[0, max_move]`.
* **heading** — absolute degrees (0 = north, 90 = east, 180 = south, 270 = west),
  wrapped to `[0, 360)`.

Examples:
* `"Move: 5 at 90"` — move 5 units east.
* `"Move: 3.5 at 270 degrees"` — move 3.5 units west.

### Minimal agent

```python
# my_agent.py

def agent_action(messages: list[dict], memory: dict) -> list[str]:
    """Wander north, broadcast a greeting."""
    return ["Move: 5 at 0", "Hello world!"]
```

### Realistic example — see `agents/starter_agent.py`

The starter agent demonstrates:

1. **Parsing messages** — extract your position, ID, flag location, and other
   agents' broadcasts from the message list each turn.
2. **Using memory** — persist parsed info across turns in the `memory` dict.
3. **Chase flag / flee as carrier** — goal-directed movement using absolute headings.
4. **Wandering** — fall back to straight-line motion when no info is available.

```python
import math, re

_POS_RE      = re.compile(r"You are at:\s*([\d.]+),\s*([\d.]+)")
_FLAG_POS_RE = re.compile(r"The flag is at:\s*([\d.]+),\s*([\d.]+)")

def agent_action(messages: list[dict], memory: dict) -> list[str]:
    for msg in messages:
        m = _POS_RE.search(msg["message"])
        if m:
            memory["my_pos"] = (float(m.group(1)), float(m.group(2)))

        m = _FLAG_POS_RE.search(msg["message"])
        if m:
            memory["flag_pos"] = (float(m.group(1)), float(m.group(2)))

    if "my_pos" in memory and "flag_pos" in memory:
        dx = memory["flag_pos"][0] - memory["my_pos"][0]
        dy = memory["flag_pos"][1] - memory["my_pos"][1]
        heading = (math.degrees(math.atan2(dx, -dy))) % 360
        return [f"Move: 5 at {heading:.1f}"]

    return ["Move: 5 at 0"]  # wander north
```

### Agent rules for submissions

* Your file must define `agent_action(messages, memory)`.
* You may define helper functions and module-level constants freely.
* You may `import` anything from the Python standard library.
* **No third-party packages** — the grading environment has none installed.
* Your function has a **10-second timeout** per turn.  Exceeding it produces an
  empty response for that turn.  Exceptions are caught the same way.
* You may optionally define `AGENT_NAME = "My Cool Bot"` at module level.  This
  name appears in the **replay viewer**, the **live scoreboard**, and the
  **tournament results** — it is how your bot is identified during the
  competition.  If you omit it, your filename is used instead.  It's worth
  setting something fun.

---

## Running a Game

```bash
python3 main.py AGENT_FILE [AGENT_FILE ...] [OPTIONS]
```

Provide **2–8 agent files**.  The same file can be used multiple times (each
instance gets a unique ID automatically).

### Quick examples

```bash
# 3v3 tournament match (primary tournament format)
python3 main.py my_agent.py agents/starter_agent.py --team-size 3

# 3v3v3 tournament match
python3 main.py alice.py bob.py carol.py --team-size 3 --seed 42

# Free-for-all (one agent per slot)
python3 main.py agents/starter_agent.py my_agent.py

# Four-way free-for-all, save replay with a custom name
python3 main.py alice.py bob.py carol.py dave.py --output four_way.json

# Reproducible game with a fixed seed
python3 main.py my_agent.py agents/starter_agent.py --team-size 3 --seed 42

# Shorter game, more obstacles
python3 main.py my_agent.py agents/starter_agent.py --team-size 3 --turns 200 --obstacles 20

# Suppress turn-by-turn output (useful in scripts)
python3 main.py my_agent.py agents/starter_agent.py --team-size 3 --quiet
```

### All options

| Option | Default | Description |
|---|---|---|
| `AGENT_FILE` *(positional)* | — | Agent file(s) — one per team in tournament mode |
| `--team-size INT` | `1` | Copies of each file to spawn (use `3` for 3v3 / 3v3v3) |
| `--output PATH` | `replay.json` | Where to save the JSON replay |
| `--seed INT` | random | Random seed (obstacles, positions, flag) |
| `--turns INT` | `500` | Number of turns to play |
| `--width FLOAT` | `150` | World width in units |
| `--height FLOAT` | `150` | World height in units |
| `--obstacles INT` | `10` | Number of circular obstacles |
| `--timeout FLOAT` | `10` | Per-agent action timeout (seconds) |
| `--quiet` / `-q` | off | Suppress per-turn progress output |

### Example output (3v3)

```
  Loaded agent [agent_0] 'my_agent_1'       (my_agent.py)
  Loaded agent [agent_1] 'my_agent_2'       (my_agent.py)
  Loaded agent [agent_2] 'my_agent_3'       (my_agent.py)
  Loaded agent [agent_3] 'starter_agent_1'  (agents/starter_agent.py)
  Loaded agent [agent_4] 'starter_agent_2'  (agents/starter_agent.py)
  Loaded agent [agent_5] 'starter_agent_3'  (agents/starter_agent.py)

Starting game: 6 agents (3v3, team size 3), 500 turns, world 150×150

=== Final Scores ===
  # 1  [agent_0] my_agent_1              187 pts
  # 2  [agent_1] my_agent_2              164 pts
  # 3  [agent_3] starter_agent_1         143 pts
  # 4  [agent_2] my_agent_3              121 pts
  # 5  [agent_4] starter_agent_2          98 pts
  # 6  [agent_5] starter_agent_3          87 pts

--- Team Scores (max individual score per team) ---
  #1  my_agent                        187 pts
  #2  starter_agent                   143 pts

Replay saved to 'replay.json'  (500 turns)
```

---

## Watching the Replay

After running a game, open the replay in the browser-based viewer:

```bash
python3 viewer/server.py --replay replay.json
```

This starts a local web server and opens your browser automatically.

### Viewer controls

| Action | Keyboard | Button |
|---|---|---|
| Play / Pause | `Space` | ▶ / ⏸ |
| Step back one turn | `←` | ⏪ |
| Step forward one turn | `→` | ⏩ |
| Jump to start | `Home` | ⏮ |
| Jump to end | `End` | ⏭ |
| Scrub to any turn | — | Drag the slider |
| Change speed | — | 0.5× 1× 2× 5× 10× buttons |

The sidebar shows a **scoreboard**, **event log**, and **chat log** of all
public messages from each turn.

### Viewer server options

```bash
python3 viewer/server.py --replay my_game.json --port 8080 --no-browser
```

| Option | Default | Description |
|---|---|---|
| `--replay PATH` | *(required)* | Path to the JSON replay file |
| `--port INT` | `8080` | TCP port |
| `--no-browser` | off | Don't auto-open the browser |

---

## Demo Mode

Demo mode loops through a playlist of replay files automatically — useful for
displaying tournament results on a projector or kiosk screen.

Each game **auto-plays** from turn 1. When it ends, a **Final Scores popup**
appears for 5 seconds showing team rankings, then the next game loads
automatically. After the last game the playlist loops back to the first.

The **Enable sound** checkbox setting is preserved across games.

### Setup

**1. Generate your replay files:**

```bash
python3 main.py alice.py bob.py --team-size 3 --seed 1 --output game1.json
python3 main.py alice.py bob.py --team-size 3 --seed 2 --output game2.json
python3 main.py alice.py bob.py --team-size 3 --seed 3 --output game3.json
```

**2. Create a playlist file** — one replay path per line, `#` for comments:

```
# Tournament demo — 3 games
game1.json
game2.json
game3.json
```

Paths may be absolute or relative to the playlist file's location.

**3. Launch the demo:**

```bash
python3 viewer/server.py --demo playlist.txt
```

### Demo server options

| Option | Default | Description |
|---|---|---|
| `--demo PLAYLIST` | *(mutually exclusive with `--replay`)* | Path to playlist text file |
| `--port INT` | `8080` | TCP port |
| `--no-browser` | off | Don't auto-open the browser |

---

## Live Play Mode

Jump into a game yourself and compete against AI agents in real time.

```bash
python3 viewer/live_server.py AGENT_FILE [AGENT_FILE ...] [OPTIONS]
```

Provide **1–7 AI agent files**.  You are always added as the human player.

### Quick examples

```bash
# You vs one AI opponent (default settings)
python3 viewer/live_server.py agents/starter_agent.py

# You vs three opponents, faster pace, fixed seed
python3 viewer/live_server.py agents/starter_agent.py agents/starter_agent.py \
    agents/starter_agent.py --tick-rate 10 --seed 42

# Custom player name
python3 viewer/live_server.py agents/starter_agent.py --human-name "Alice"
```

### Browser controls

| Key | Action |
|---|---|
| `W` or `↑` | Move forward at current heading |
| `A` or `←` | Turn left (−30° per tick) |
| `D` or `→` | Turn right (+30° per tick) |
| Chat input + Enter / Send | Broadcast a chat message |

Hold movement keys; your heading persists between ticks and is updated each
time A/D is pressed.  You can hold W + A/D to turn while moving.

Your agent is highlighted on-screen.  The scoreboard marks your row with
**(you)**.

### Live server options

| Option | Default | Description |
|---|---|---|
| `AGENT_FILE` *(positional)* | — | AI opponent file(s), 1–7 required |
| `--human-name NAME` | `You` | Your display name |
| `--turns INT` | `500` | Number of turns |
| `--tick-rate HZ` | `5` | Game ticks per second (try 2–10) |
| `--seed INT` | random | Random seed |
| `--port INT` | `8081` | TCP port |
| `--no-browser` | off | Don't auto-open the browser |

---

## Configuration Reference

All defaults live in `game/config.py`.

| Parameter | Default | Description |
|---|---|---|
| `world_width` | `150` | World width (units) |
| `world_height` | `150` | World height (units) |
| `num_agents` | `4` | Number of agents (2–8) |
| `max_turns` | `500` | Game length |
| `max_move` | `5.0` | Maximum movement per turn (units) |
| `agent_radius` | `1.0` | Agent collision radius (units) |
| `carrier_speed_multiplier` | `0.75` | Flag carrier speed as fraction of max |
| `tag_distance` | `2.0` | Tag / flag-pickup range (units) |
| `grace_period_turns` | `3` | Immunity turns after receiving the flag |
| `action_timeout_seconds` | `10.0` | Per-agent timeout before empty response |
| `obstacle_count` | `10` | Number of circular obstacles |
| `obstacle_radius` | `2.0` | Radius of every obstacle (units) |
| `location_broadcast_probability` | `0.25` | Chance all entities broadcast location per turn |
| `flag_carrier_broadcast_probability` | `0.25` | Chance carrier broadcasts "I have the flag." per turn |
| `id_pool_min` | `100` | Minimum numeric ID |
| `id_pool_max` | `999` | Maximum numeric ID |

### Turn resolution summary

Each turn the engine:


1. Builds per-agent inboxes (private system messages first, then public + prior-turn agent messages shuffled).
2. Calls all agents concurrently; collects 0–2 strings each.
3. Parses move commands; computes desired positions (wall + obstacle sliding).
4. Resolves agent–agent collisions (both-stop: any overlapping pair reverts).
5. Updates positions and display headings.
6. Runs flag pickup; awards grace period to winner.
7. Runs tagging (carrier with grace = 0 can be tagged).
8. Awards +1 point to the current flag carrier.
9. Logs a turn snapshot for replay.

---

## Troubleshooting

**My agent isn't moving / isn't scoring**

Exceptions inside `agent_action()` are silently caught by the engine — your
agent produces no action for that turn and scores nothing.  During development,
wrap your logic in a `try/except` and print the error so you can see it in the
terminal:

```python
def agent_action(messages, memory):
    try:
        # your code here
        ...
    except Exception as e:
        print(f"ERROR: {e}")
        return []
```

**My agent is too slow**

Each call to `agent_action()` must complete within **10 seconds**.  Infinite
loops or heavy computation silently produce an empty response.  Test with a
tight timeout to catch slow agents early:

```bash
python3 main.py my_agent.py agents/starter_agent.py --team-size 3 --timeout 1
```

**The viewer won't open / port already in use**

The viewer defaults to port 8080.  If another process is using it, pick a
different port:

```bash
python3 viewer/server.py --replay replay.json --port 8090
```

**My replay file isn't tracked by git**

Replay files are listed in `.gitignore` by design so they don't clutter the
repo.  They're saved locally and can be opened with the replay viewer at any
time.

**I can't tell which agents are my teammates**

There is no built-in teammate detection — all agent broadcasts look identical.
The standard approach is to agree on a **message prefix** in your code so your
three instances can recognise each other:

```python
broadcast = f"MYBOT:CAR:{x:.0f},{y:.0f}"   # teammates look for "MYBOT:" prefix
```

See `agents/claude_agent.py` for a full example of this coordination pattern.
