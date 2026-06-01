/**
 * viewer/viewer.js — BYU-I Capture the Flag Replay Viewer
 *
 * Three classes:
 *   Renderer      — draws the game world onto a <canvas> each frame
 *   ReplayPlayer  — manages playback state (play/pause/step/speed)
 *   UI            — wires HTML controls to the renderer and player
 *
 * No external dependencies; plain HTML Canvas 2D API.
 */

'use strict';

// ─────────────────────────────────────────────────────────────────────────────
// Constants
// ─────────────────────────────────────────────────────────────────────────────

/** One color per agent slot — used for scoreboard and chat log only. */
const AGENT_COLORS = [
  '#e74c3c', '#3498db', '#2ecc71', '#f39c12',
  '#9b59b6', '#1abc9c', '#e91e63', '#f1c40f',
];

/** Fallback system sprites (in world-unit order). */
const SYSTEM_SPRITES = [1,2,3,4,5,6].map(n => `sprites/characters/agent${n}.png`);

const CANVAS_PADDING       = 20;
const AGENT_SPRITE_HALF_WU = 4.0;  // agent sprite half-size in world units
const OBSTACLE_SPRITE_MULT = 1.5;  // obstacle display radius = obs.radius × this
const FLAG_SPRITE_HALF_WU  = 3.0;  // flag sprite half-size in world units
const FLAG_CARRY_OFFSET_WU = 6.0;  // screen-right offset of carried flag center
const GRACE_RING_EXTRA_WU  = 0.8;  // extra radius for grace period dashed ring
const GRACE_DASH           = [4, 4];

const SPEED_INTERVALS = { 0.5: 200, 1: 100, 2: 50, 5: 20, 10: 10 };

/** Footstep heartbeat timing. interval = clamp(dist × STEP_SCALE, MIN, MAX) */
const MIN_STEP_MS  = 220;  // fastest cadence (ms) — intentionally overlaps preceding beat
const MAX_STEP_MS  = 950;  // slowest cadence (ms)
const STEP_SCALE   = 17;   // ms per world unit of distance
const STEP_GAIN    = 6.0;  // footstep volume boost (Web Audio gain — can exceed 1)
const ACQUIRE_GAIN = 1.5;  // acquire-flag volume boost


// ─────────────────────────────────────────────────────────────────────────────
// SoundManager  (Web Audio API — supports gain > 1 and natural overlapping)
// ─────────────────────────────────────────────────────────────────────────────

class SoundManager {
  constructor() {
    this.enabled       = false;
    this._playing      = false;  // synced to game play/pause state via setPlaying()
    this._ctx          = null;   // AudioContext, created on first enable
    this._acquireBuf   = null;
    this._stepBuf      = null;
    this._stepTimer    = null;
    this._stepInterval = MAX_STEP_MS;
  }

  /** Call when the user toggles the sound checkbox (must come from a user gesture). */
  async setEnabled(val) {
    this.enabled = val;
    if (val) {
      await this._init();
      if (this._playing && this._stepTimer === null) this._scheduleStep();
    } else {
      this._stopSteps();
    }
  }

  /** Sync with the game's play/pause state — starts or stops the footstep heartbeat. */
  setPlaying(isPlaying) {
    this._playing = isPlaying;
    if (isPlaying && this.enabled && this._stepTimer === null) this._scheduleStep();
    else if (!isPlaying) this._stopSteps();
  }

  /** Play the flag-acquisition sting — overlapping-safe. */
  playAcquireFlag() {
    if (!this.enabled) return;
    this._playBuf(this._acquireBuf, ACQUIRE_GAIN);
  }

  /**
   * Update heartbeat cadence: interval scales directly with distance.
   * @param {number} minDist  world units
   */
  updateProximity(minDist) {
    this._stepInterval = Math.max(MIN_STEP_MS, Math.min(MAX_STEP_MS, minDist * STEP_SCALE));
  }

  // ── Private ───────────────────────────────────────────────────────────────

  async _init() {
    if (this._ctx) {
      if (this._ctx.state === 'suspended') await this._ctx.resume();
      return;
    }
    this._ctx = new (window.AudioContext || window.webkitAudioContext)();
    [this._acquireBuf, this._stepBuf] = await Promise.all([
      this._loadBuf('audio/acquire-flag.mp3'),
      this._loadBuf('audio/footstep.mp3'),
    ]);
  }

  async _loadBuf(url) {
    try {
      const resp = await fetch(url);
      const arr  = await resp.arrayBuffer();
      return await this._ctx.decodeAudioData(arr);
    } catch (e) {
      console.warn(`SoundManager: could not load ${url}`, e);
      return null;
    }
  }

  /** Fire-and-forget play. Each call is a fully independent playback node. */
  _playBuf(buf, gainVal) {
    if (!this._ctx || !buf) return;
    const src  = this._ctx.createBufferSource();
    src.buffer = buf;
    const gain = this._ctx.createGain();
    gain.gain.value = gainVal;
    src.connect(gain);
    gain.connect(this._ctx.destination);
    src.start(0);
  }

  _scheduleStep() {
    if (!this.enabled || !this._playing) return;
    this._playBuf(this._stepBuf, STEP_GAIN);
    this._stepTimer = setTimeout(() => this._scheduleStep(), this._stepInterval);
  }

  _stopSteps() {
    if (this._stepTimer !== null) { clearTimeout(this._stepTimer); this._stepTimer = null; }
  }
}

/**
 * Compute the minimum distance from any (non-carrier) agent to the flag target:
 * the flag's ground position when unclaimed, or the carrier's position when held.
 */
function computeMinDistToFlag(turnData) {
  let targetPos;
  let skipId = null;
  if (turnData.flag.is_carried) {
    const carrier = turnData.agents.find(a => a.has_flag);
    if (!carrier) return Infinity;
    targetPos = carrier.position;
    skipId    = carrier.agent_id;
  } else {
    targetPos = turnData.flag.position;
  }
  let minDist = Infinity;
  for (const agent of turnData.agents) {
    if (agent.agent_id === skipId) continue;
    const dx = agent.position[0] - targetPos[0];
    const dy = agent.position[1] - targetPos[1];
    const d  = Math.sqrt(dx * dx + dy * dy);
    if (d < minDist) minDist = d;
  }
  return minDist;
}


// ─────────────────────────────────────────────────────────────────────────────
// Grass fleck generation
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Generate deterministic grass fleck positions in world coordinates.
 * Uses a simple LCG seeded from world dimensions so the same world always
 * produces the same pattern.
 */
function _makeGrassFlecks(worldW, worldH, count = 150) {
  let s = (worldW * 1000 + worldH) | 0;
  const rng = () => {
    s = (Math.imul(s, 1664525) + 1013904223) | 0;
    return (s >>> 0) / 0x100000000;
  };
  const flecks = [];
  for (let i = 0; i < count; i++) {
    flecks.push({
      x:     rng() * worldW,
      y:     rng() * worldH,
      r:     0.4 + rng() * 0.6,   // world-unit radius
      angle: rng() * Math.PI,     // rotation for variety
    });
  }
  return flecks;
}


// ─────────────────────────────────────────────────────────────────────────────
// Image loading
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Load all URLs in parallel.  Returns a Map<url, HTMLImageElement>.
 * Missing images are omitted from the map (not an error).
 */
function loadImages(urls) {
  const imgCache = new Map();
  return Promise.all([...urls].map(url =>
    new Promise(resolve => {
      const img = new Image();
      img.onload  = () => { imgCache.set(url, img); resolve(); };
      img.onerror = () => { console.warn(`Sprite not found: ${url}`); resolve(); };
      img.src = url;
    })
  )).then(() => imgCache);
}


// ─────────────────────────────────────────────────────────────────────────────
// Renderer
// ─────────────────────────────────────────────────────────────────────────────

class Renderer {
  /**
   * @param {HTMLCanvasElement} canvas
   * @param {object} config     — config from replay JSON
   * @param {Map}    imgCache   — URL → HTMLImageElement
   * @param {Map}    spriteMap  — agent_id → sprite URL
   * @param {Array}  obstacles  — static obstacle list [{center, radius}]
   * @param {Array}  agentMeta  — [{agent_id, name, ...}]
   */
  constructor(canvas, config, imgCache, spriteMap, obstacles, agentMeta) {
    this.canvas    = canvas;
    this.ctx       = canvas.getContext('2d');
    this.config    = config;
    this.imgCache  = imgCache;
    this.spriteMap = spriteMap;
    this.obstacles = obstacles;
    this.agentMeta = agentMeta;
    this.showLabels = true;

    // Assign cactus or tree to each obstacle deterministically by position
    this.obstacleSprites = obstacles.map(obs => {
      const x = Math.round(obs.center[0]);
      const y = Math.round(obs.center[1]);
      return Math.abs(x * 73 + y * 37) % 2 === 0
        ? 'sprites/world/cactus.png'
        : 'sprites/world/tree.png';
    });

    // Pre-generate grass fleck positions (world units) deterministically
    this.grassFlecks = _makeGrassFlecks(config.world_width, config.world_height);
  }

  // ── Coordinate helpers ─────────────────────────────────────────────────────

  _getTransform() {
    const p     = CANVAS_PADDING;
    const cw    = this.canvas.width;
    const ch    = this.canvas.height;
    const scale = Math.min(
      (cw - 2 * p) / this.config.world_width,
      (ch - 2 * p) / this.config.world_height,
    );
    const offsetX = (cw - this.config.world_width  * scale) / 2;
    const offsetY = (ch - this.config.world_height * scale) / 2;
    return { scale, offsetX, offsetY };
  }

  _toCanvas(wx, wy, tf) {
    return [tf.offsetX + wx * tf.scale, tf.offsetY + wy * tf.scale];
  }

  // ── Main draw entry point ──────────────────────────────────────────────────

  draw(turnData) {
    const tf = this._getTransform();
    this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);

    this._drawBackground(tf);
    this._drawObstacles(tf);

    const { flag: flagData, agents: agentData } = turnData;

    if (!flagData.is_carried) {
      this._drawFlagOnGround(flagData.position, tf);
    }

    agentData.forEach(a => this._drawAgent(a, tf));
  }

  // ── Background ─────────────────────────────────────────────────────────────

  _drawBackground(tf) {
    const ctx = this.ctx;

    // Dark outer area (blends with app background)
    ctx.fillStyle = '#0d1117';
    ctx.fillRect(0, 0, this.canvas.width, this.canvas.height);

    const [x0, y0] = this._toCanvas(0, 0, tf);
    const [x1, y1] = this._toCanvas(this.config.world_width, this.config.world_height, tf);
    const ww = x1 - x0;
    const wh = y1 - y0;

    // Field base fill
    ctx.fillStyle = '#8cc8ff';
    ctx.fillRect(x0, y0, ww, wh);

    // Subtle darker flecks
    ctx.fillStyle = '#5aa7e8';
    for (const f of this.grassFlecks) {
      const [cx, cy] = this._toCanvas(f.x, f.y, tf);
      const r = f.r * tf.scale;
      ctx.beginPath();
      ctx.ellipse(cx, cy, r, r * 0.55, f.angle, 0, Math.PI * 2);
      ctx.fill();
    }

    // World border
    ctx.strokeStyle = '#2f6f9f';
    ctx.lineWidth   = 2;
    ctx.strokeRect(x0, y0, ww, wh);
  }

  // ── Obstacles ──────────────────────────────────────────────────────────────

  _drawObstacles(tf) {
    const ctx = this.ctx;
    this.obstacles.forEach((obs, i) => {
      const [cx, cy] = this._toCanvas(obs.center[0], obs.center[1], tf);
      const r   = obs.radius * OBSTACLE_SPRITE_MULT * tf.scale;
      const img = this.imgCache.get(this.obstacleSprites[i]);
      if (img) {
        ctx.drawImage(img, cx - r, cy - r, r * 2, r * 2);
      } else {
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(100,100,100,0.5)';
        ctx.fill();
      }
    });
  }

  // ── Flag on ground ─────────────────────────────────────────────────────────

  _drawFlagOnGround(pos, tf) {
    const ctx = this.ctx;
    const [cx, cy] = this._toCanvas(pos[0], pos[1], tf);
    const r   = FLAG_SPRITE_HALF_WU * tf.scale;
    const img = this.imgCache.get('sprites/world/flag.png');
    if (img) {
      ctx.drawImage(img, cx - r, cy - r, r * 2, r * 2);
    } else {
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.fillStyle = '#f1c40f';
      ctx.fill();
    }
  }

  // ── Agents ─────────────────────────────────────────────────────────────────

  _drawAgent(agentData, tf) {
    const ctx = this.ctx;
    const [cx, cy] = this._toCanvas(agentData.position[0], agentData.position[1], tf);
    const sz  = AGENT_SPRITE_HALF_WU * tf.scale;
    const img = this.imgCache.get(this.spriteMap.get(agentData.agent_id));

    // Sprite faces right by default; flip horizontally when moving left
    const facingLeft = Math.sin(agentData.heading * Math.PI / 180) < 0;

    // Grace period dashed ring
    if (agentData.grace_turns_remaining > 0) {
      const ringR = sz + GRACE_RING_EXTRA_WU * tf.scale;
      ctx.beginPath();
      ctx.arc(cx, cy, ringR, 0, Math.PI * 2);
      ctx.strokeStyle = 'rgba(255, 200, 50, 0.85)';
      ctx.lineWidth   = 2;
      ctx.setLineDash(GRACE_DASH);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // Carried flag — drawn first so character sprite renders on top
    if (agentData.has_flag) {
      const flagImg  = this.imgCache.get('sprites/world/flag.png');
      const flagR    = FLAG_SPRITE_HALF_WU * tf.scale;
      const offsetX  = FLAG_CARRY_OFFSET_WU * tf.scale;
      if (flagImg) {
        ctx.drawImage(flagImg, cx + offsetX - flagR, cy - flagR, flagR * 2, flagR * 2);
      }
    }

    // Character sprite (with tint if available)
    if (img) {
      const tint = this._agentTint(agentData.agent_id);
      const drawImg = tint ? this._getTintedSprite(img, tint) : img;
      ctx.save();
      ctx.translate(cx, cy);
      if (facingLeft) ctx.scale(-1, 1);
      ctx.drawImage(drawImg, -sz, -sz, sz * 2, sz * 2);
      ctx.restore();
    } else {
      ctx.beginPath();
      ctx.arc(cx, cy, sz, 0, Math.PI * 2);
      ctx.fillStyle = '#888888';
      ctx.fill();
    }

    // Name label
    if (this.showLabels) {
      const name = this._agentName(agentData.agent_id);
      ctx.fillStyle    = '#333333';
      ctx.font         = '10px "Segoe UI", system-ui, sans-serif';
      ctx.textAlign    = 'center';
      ctx.textBaseline = 'top';
      ctx.fillText(name, cx, cy + sz + 2);
    }
  }

  _agentName(agentId) {
    const meta = this.agentMeta.find(m => m.agent_id === agentId);
    return meta ? meta.name : agentId;
  }

  _agentTint(agentId) {
    const meta = this.agentMeta.find(m => m.agent_id === agentId);
    return (meta && meta.tint_color) ? meta.tint_color : null;
  }

  /**
   * Return a tinted version of img using multiply blending.
   * Result is cached by (src, tintColor) so it's only created once.
   */
  _getTintedSprite(img, tintColor) {
    if (!this._tintCache) this._tintCache = new Map();
    const key = (img.src || '') + '|' + tintColor;
    if (this._tintCache.has(key)) return this._tintCache.get(key);

    const w = img.naturalWidth  || img.width  || 64;
    const h = img.naturalHeight || img.height || 64;

    // Step 1: create a tint silhouette masked to the sprite's opaque pixels
    const mask = document.createElement('canvas');
    mask.width = w; mask.height = h;
    const mctx = mask.getContext('2d');
    mctx.fillStyle = tintColor;
    mctx.fillRect(0, 0, w, h);
    mctx.globalCompositeOperation = 'destination-in';
    mctx.drawImage(img, 0, 0);

    // Step 2: draw sprite, then multiply the silhouette over it
    const oc = document.createElement('canvas');
    oc.width = w; oc.height = h;
    const octx = oc.getContext('2d');
    octx.drawImage(img, 0, 0);
    octx.globalCompositeOperation = 'multiply';
    octx.drawImage(mask, 0, 0);

    this._tintCache.set(key, oc);
    return oc;
  }
}


// ─────────────────────────────────────────────────────────────────────────────
// ReplayPlayer
// ─────────────────────────────────────────────────────────────────────────────

class ReplayPlayer {
  constructor(replay, onTurnChange, onEnd = null) {
    this.replay       = replay;
    this.onTurnChange = onTurnChange;
    this._onEnd = onEnd;
    this._idx   = 0;
    this._speed = 1;
    this._timer = null;
  }

  get totalTurns()      { return this.replay.turns.length; }
  get currentIndex()    { return this._idx; }
  get isPlaying()       { return this._timer !== null; }
  get currentTurnData() { return this.replay.turns[this._idx]; }

  play() {
    if (this._timer !== null) return;
    if (this._idx >= this.totalTurns - 1) this._setIdx(0);
    const interval = SPEED_INTERVALS[this._speed] ?? 100;
    this._timer = setInterval(() => {
      if (this._idx >= this.totalTurns - 1) {
        this.pause();
        if (this._onEnd) this._onEnd();
        return;
      }
      this._setIdx(this._idx + 1);
    }, interval);
  }

  pause() {
    if (this._timer !== null) { clearInterval(this._timer); this._timer = null; }
  }

  toggle()       { if (this.isPlaying) this.pause(); else this.play(); }
  stepForward()  { this.pause(); this._setIdx(Math.min(this._idx + 1, this.totalTurns - 1)); }
  stepBackward() { this.pause(); this._setIdx(Math.max(this._idx - 1, 0)); }
  goToTurn(idx)  { this._setIdx(Math.max(0, Math.min(Math.floor(idx), this.totalTurns - 1))); }

  setSpeed(mult) {
    this._speed = mult;
    if (this.isPlaying) { this.pause(); this.play(); }
  }

  _setIdx(i) {
    this._idx = i;
    this.onTurnChange(this.replay.turns[i], i);
  }
}


// ─────────────────────────────────────────────────────────────────────────────
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

function escHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

/**
 * Convert an agent name like "starter_agent_1" to a display name like
 * "Starter Agent" — strips trailing _N suffix, replaces underscores with
 * spaces, then title-cases each word.
 */
function _formatTeamName(name) {
  return name
    .replace(/_\d+$/, '')          // strip trailing _1, _2, etc.
    .replace(/_/g, ' ')            // underscores → spaces
    .replace(/\b\w/g, c => c.toUpperCase());  // Title Case
}

/**
 * Return deduplicated base team names in encounter order.
 * e.g. ["starter_agent_1","starter_agent_2","claude_agent_1","claude_agent_2"]
 *   → ["starter_agent", "claude_agent"]
 */
function _getUniqueTeams(replay) {
  const seen  = new Set();
  const teams = [];
  for (const agent of replay.agents) {
    const base = agent.name.replace(/_\d+$/, '');
    if (!seen.has(base)) { seen.add(base); teams.push(base); }
  }
  return teams;
}

/**
 * Show the pre-game title screen overlay ("A vs. B vs. C") for
 * TITLE_DURATION_MS, then call onDone.  Sound is not started here.
 */
function _showTitleScreen(replay, demoConfig, onDone) {
  const TITLE_DURATION_MS = 3000;

  const teams      = _getUniqueTeams(replay);
  const matchupTxt = teams.map(_formatTeamName).join(' vs. ');

  document.getElementById('demo-title-game-label').textContent =
    `Game ${demoConfig.gameIdx + 1} of ${demoConfig.gameCount}`;
  document.getElementById('demo-title-matchup').textContent = matchupTxt;

  const screen = document.getElementById('demo-title-screen');
  screen.classList.remove('hidden');

  // Animate progress bar shrinking over the title duration
  const bar = document.getElementById('demo-title-progress-bar');
  bar.style.transition = 'none';
  bar.style.width      = '100%';
  bar.offsetWidth;  // force reflow
  bar.style.transition = `width ${TITLE_DURATION_MS}ms linear`;
  bar.style.width      = '0%';

  setTimeout(() => {
    screen.classList.add('hidden');
    onDone();
  }, TITLE_DURATION_MS);
}


// ─────────────────────────────────────────────────────────────────────────────
// Demo mode — score popup
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Show the end-of-game score popup, then navigate to the next game in the
 * demo playlist after DURATION_MS milliseconds.
 *
 * @param {object} replay     — the current replay object
 * @param {{gameIdx: number, gameCount: number}} demoConfig
 */
function _showDemoPopup(replay, demoConfig) {
  const DURATION_MS = 5000;

  // Build individual agent scores, sorted highest first.
  const agentScores = replay.agents.map(agent => ({
    name:  agent.name,
    score: replay.final_scores ? (replay.final_scores[agent.agent_id] || 0) : 0,
  })).sort((a, b) => b.score - a.score);

  // Winner banner — agent with the highest individual score.
  const winnerName = _formatTeamName(agentScores[0].name);
  document.getElementById('demo-winner-text').textContent = `🏆 ${winnerName}`;

  document.getElementById('demo-game-label').textContent =
    `Game ${demoConfig.gameIdx + 1} of ${demoConfig.gameCount}`;

  document.getElementById('demo-scores').innerHTML = agentScores.map(({ name, score }, i) =>
    `<div class="demo-score-row">
      <span class="demo-rank">#${i + 1}</span>
      <span class="demo-team-name">${escHtml(_formatTeamName(name))}</span>
      <span class="demo-team-score">${score} pts</span>
    </div>`
  ).join('');

  document.getElementById('demo-popup').classList.remove('hidden');

  // Animate the countdown progress bar (shrinks left-to-right over DURATION_MS)
  const bar = document.getElementById('demo-progress-bar');
  bar.style.transition = 'none';
  bar.style.width      = '100%';
  bar.offsetWidth;  // force reflow so the transition starts from 100%
  bar.style.transition = `width ${DURATION_MS}ms linear`;
  bar.style.width      = '0%';

  // Countdown text label
  const nextLabel = document.getElementById('demo-next-label');
  let secs = Math.ceil(DURATION_MS / 1000);
  nextLabel.textContent = `Next game in ${secs}…`;
  const tick = setInterval(() => {
    secs--;
    nextLabel.textContent = secs > 0 ? `Next game in ${secs}…` : 'Loading…';
    if (secs <= 0) clearInterval(tick);
  }, 1000);

  setTimeout(() => {
    clearInterval(tick);
    const nextIdx = (demoConfig.gameIdx + 1) % demoConfig.gameCount;
    window.location.href = `?game=${nextIdx}`;
  }, DURATION_MS);
}


// ─────────────────────────────────────────────────────────────────────────────
// UI wiring
// ─────────────────────────────────────────────────────────────────────────────

async function initViewer(replay, demoConfig = null) {
  const canvas    = document.getElementById('game-canvas');
  const container = document.getElementById('canvas-container');

  // ── Color map (scoreboard and chat log only) ───────────────────────────────
  const colorMap     = new Map();   // agent_id → hex color
  const numericIdMap = new Map();   // numeric_id → {agent_id, name, color}
  replay.agents.forEach((a, i) => {
    const color = AGENT_COLORS[i % AGENT_COLORS.length];
    colorMap.set(a.agent_id, color);
    if (a.numeric_id != null) {
      numericIdMap.set(a.numeric_id, { agent_id: a.agent_id, name: a.name, color });
    }
  });

  // ── Sprite map (agent_id → sprite URL) ────────────────────────────────────
  const spriteMap = new Map();
  replay.agents.forEach((a, i) => {
    spriteMap.set(a.agent_id, a.sprite || SYSTEM_SPRITES[i % SYSTEM_SPRITES.length]);
  });

  // ── Preload all sprite images ──────────────────────────────────────────────
  const spriteUrls = new Set([
    'sprites/world/flag.png',
    'sprites/world/cactus.png',
    'sprites/world/tree.png',
  ]);
  spriteMap.forEach(url => spriteUrls.add(url));

  const imgCache = await loadImages(spriteUrls);

  // ── Canvas sizing ──────────────────────────────────────────────────────────
  let player;

  function resizeCanvas() {
    const rect = container.getBoundingClientRect();
    const size = Math.min(rect.width, rect.height) - 24;
    canvas.width  = size;
    canvas.height = size;
    if (player) renderer.draw(player.currentTurnData);
  }

  const renderer = new Renderer(
    canvas, replay.config, imgCache, spriteMap, replay.obstacles, replay.agents,
  );

  // ── Agent name helper ──────────────────────────────────────────────────────
  function agentName(id) {
    const a = replay.agents.find(a => a.agent_id === id);
    return a ? a.name : id;
  }

  // ── Sound ─────────────────────────────────────────────────────────────────
  const soundManager = new SoundManager();
  // Apply the restored checkbox state to the sound manager immediately.
  soundManager.setEnabled(document.getElementById('chk-sound').checked);

  // ── Turn-change callback ───────────────────────────────────────────────────
  const MAX_LOG_ENTRIES  = 30;
  const MAX_CHAT_ENTRIES = 50;
  let eventLogEntries = [];
  let chatLogEntries  = [];
  let lastRenderedIdx = -1;

  function onTurnChange(turnData, idx) {
    renderer.draw(turnData);

    document.getElementById('turn-label').textContent =
      `Turn ${turnData.turn_number} / ${replay.config.max_turns}`;
    document.getElementById('turn-slider').value = idx;

    updateScoreboard(turnData);

    // ── Audio ─────────────────────────────────────────────────────────────
    const isForwardStep = idx === lastRenderedIdx + 1;
    lastRenderedIdx = idx;
    soundManager.updateProximity(computeMinDistToFlag(turnData));
    if (isForwardStep && turnData.events) {
      for (const evt of turnData.events) {
        if (evt.type === 'flag_pickup' || evt.type === 'tag') {
          soundManager.playAcquireFlag();
          break;
        }
      }
    }

    if (turnData.events && turnData.events.length > 0) {
      turnData.events.forEach(evt => {
        eventLogEntries.unshift({ turn: turnData.turn_number, event: evt });
      });
      if (eventLogEntries.length > MAX_LOG_ENTRIES) {
        eventLogEntries = eventLogEntries.slice(0, MAX_LOG_ENTRIES);
      }
      updateEventLog();
    }

    if (turnData.messages && turnData.messages.length > 0) {
      turnData.messages.forEach(msg => {
        chatLogEntries.unshift({ turn: turnData.turn_number, msg });
      });
      if (chatLogEntries.length > MAX_CHAT_ENTRIES) {
        chatLogEntries = chatLogEntries.slice(0, MAX_CHAT_ENTRIES);
      }
      updateChatLog();
    }

    document.getElementById('btn-play').innerHTML =
      player && player.isPlaying ? '&#x23F8;' : '&#x25B6;';
  }

  // ── Scoreboard ────────────────────────────────────────────────────────────

  function updateScoreboard(turnData) {
    const board  = document.getElementById('scoreboard');
    const sorted = [...turnData.agents].sort((a, b) => b.score - a.score);
    board.innerHTML = sorted.map(a => {
      const color    = colorMap.get(a.agent_id) || '#888';
      const name     = agentName(a.agent_id);
      const flagIcon = a.has_flag ? '<span class="flag-icon">🏳</span>' : '';
      const rowClass = a.has_flag ? 'score-row has-flag' : 'score-row';
      return `<div class="${rowClass}">
        <div class="agent-dot" style="background:${color}"></div>
        <span class="agent-name" style="color:${color}">${escHtml(name)}</span>
        ${flagIcon}
        <span class="agent-score">${a.score}</span>
      </div>`;
    }).join('');
  }

  // ── Event log ─────────────────────────────────────────────────────────────

  function updateEventLog() {
    const log = document.getElementById('event-log');
    log.innerHTML = eventLogEntries.map(({ turn, event }) => {
      const { cls, text } = formatEvent(event);
      return `<div class="event-row">
        <span class="event-turn">${turn}</span>
        <span class="event-text ${cls}">${text}</span>
      </div>`;
    }).join('');
  }

  function formatEvent(evt) {
    switch (evt.type) {
      case 'flag_pickup':
        return { cls: 'event-pickup',
          text: `★ ${escHtml(agentName(evt.agent_id))} picked up the flag` };
      case 'tag':
        return { cls: 'event-tag',
          text: `⚡ ${escHtml(agentName(evt.tagger_id))} tagged ${escHtml(agentName(evt.tagged_id))}` };
      case 'respawn':
        return { cls: 'event-respawn',
          text: `↩ ${escHtml(agentName(evt.agent_id))} respawned` };
      case 'timeout':
        return { cls: 'event-timeout',
          text: `⏱ ${escHtml(agentName(evt.agent_id))} timed out` };
      case 'error':
        return { cls: 'event-error',
          text: `⚠ ${escHtml(agentName(evt.agent_id))} error` };
      default:
        return { cls: '', text: escHtml(JSON.stringify(evt)) };
    }
  }

  // ── Chat log ──────────────────────────────────────────────────────────────

  function updateChatLog() {
    const log = document.getElementById('chat-log');
    log.innerHTML = chatLogEntries.map(({ turn, msg }) => {
      const { cls, label, text } = formatChatMsg(msg);
      return `<div class="event-row">
        <span class="event-turn">${turn}</span>
        <span class="event-text ${cls}">${label}${escHtml(text)}</span>
      </div>`;
    }).join('');
  }

  function formatChatMsg(msg) {
    if (msg.id === 0) {
      return { cls: 'event-timeout', label: '', text: msg.message };
    }
    const meta = numericIdMap.get(msg.id);
    if (meta) {
      return {
        cls:   '',
        label: `<span style="color:${meta.color};font-weight:600">${escHtml(meta.name)}</span>: `,
        text:  msg.message,
      };
    }
    return { cls: 'event-respawn', label: `[${msg.id}]: `, text: msg.message };
  }

  // ── Controls wiring ───────────────────────────────────────────────────────

  function wireControls() {
    // Keep sound in sync with play/pause state after every control action.
    function syncSound() { soundManager.setPlaying(player.isPlaying); }

    document.getElementById('btn-first').addEventListener('click', () => { player.goToTurn(0);                     syncSound(); });
    document.getElementById('btn-prev' ).addEventListener('click', () => { player.stepBackward();                  syncSound(); });
    document.getElementById('btn-play' ).addEventListener('click', () => {
      player.toggle();
      document.getElementById('btn-play').innerHTML = player.isPlaying ? '&#x23F8;' : '&#x25B6;';
      syncSound();
    });
    document.getElementById('btn-next').addEventListener('click', () => { player.stepForward();                    syncSound(); });
    document.getElementById('btn-last').addEventListener('click', () => { player.goToTurn(player.totalTurns - 1); syncSound(); });

    const slider = document.getElementById('turn-slider');
    slider.max = replay.turns.length - 1;
    slider.addEventListener('input', () => {
      player.pause();
      player.goToTurn(parseInt(slider.value, 10));
      document.getElementById('btn-play').innerHTML = '&#x25B6;';
      syncSound();
    });

    document.querySelectorAll('.speed-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.speed-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        player.setSpeed(parseFloat(btn.dataset.speed));
      });
    });

    document.getElementById('chk-labels').addEventListener('change', e => {
      renderer.showLabels = e.target.checked;
      renderer.draw(player.currentTurnData);
    });

    document.getElementById('chk-sound').addEventListener('change', e => {
      soundManager.setEnabled(e.target.checked);
      localStorage.setItem('ctf-sound', e.target.checked);
    });

    document.addEventListener('keydown', e => {
      if (e.target.tagName === 'INPUT') return;
      switch (e.key) {
        case ' ': e.preventDefault(); player.toggle();
          document.getElementById('btn-play').innerHTML =
            player.isPlaying ? '&#x23F8;' : '&#x25B6;';
          syncSound(); break;
        case 'ArrowLeft':  e.preventDefault(); player.stepBackward(); syncSound(); break;
        case 'ArrowRight': e.preventDefault(); player.stepForward();  syncSound(); break;
        case 'Home':       e.preventDefault(); player.goToTurn(0);    syncSound(); break;
        case 'End':        e.preventDefault(); player.goToTurn(player.totalTurns - 1); syncSound(); break;
      }
    });
  }

  // ── Initial render ────────────────────────────────────────────────────────

  resizeCanvas();
  const onEnd = demoConfig ? () => {
    // Stop sounds immediately so footsteps don't play over the score popup.
    soundManager.setPlaying(false);
    document.getElementById('btn-play').innerHTML = '&#x25B6;';
    _showDemoPopup(replay, demoConfig);
  } : null;
  player = new ReplayPlayer(replay, onTurnChange, onEnd);
  wireControls();
  player.goToTurn(0);
  new ResizeObserver(resizeCanvas).observe(container);

  // In demo mode, wire navigation buttons and show the title screen first,
  // then start playback after the title screen clears.
  if (demoConfig) {
    document.getElementById('demo-nav-prev').addEventListener('click', () => {
      const idx = (demoConfig.gameIdx - 1 + demoConfig.gameCount) % demoConfig.gameCount;
      window.location.href = `?game=${idx}`;
    });
    document.getElementById('demo-nav-next').addEventListener('click', () => {
      const idx = (demoConfig.gameIdx + 1) % demoConfig.gameCount;
      window.location.href = `?game=${idx}`;
    });

    _showTitleScreen(replay, demoConfig, () => {
      player.play();
      document.getElementById('btn-play').innerHTML = '&#x23F8;';
      soundManager.setPlaying(true);
      // AudioContext may start suspended (browser autoplay policy); resume on
      // the first user gesture.
      document.addEventListener('pointerdown', () => {
        if (soundManager._ctx && soundManager._ctx.state === 'suspended') {
          soundManager._ctx.resume();
        }
      }, { once: true });
    });
  }
}


// ─────────────────────────────────────────────────────────────────────────────
// Bootstrap
// ─────────────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', async () => {
  const overlay = document.getElementById('loading-overlay');
  const msg     = document.getElementById('loading-message');

  // On the very first load of a demo session, reset sound to off.
  // AudioContext requires a user gesture before it can play, so a saved "on"
  // state from a previous session silently breaks on fresh launch.
  // Subsequent game navigations (same browser tab) preserve the user's choice
  // via localStorage — sessionStorage survives page reloads within a tab but
  // resets when a new tab/window is opened.
  const isFirstLoad = !sessionStorage.getItem('ctf-demo-started');
  if (isFirstLoad) {
    sessionStorage.setItem('ctf-demo-started', 'true');
    localStorage.setItem('ctf-sound', 'false');
    document.getElementById('chk-sound').checked = false;
  } else {
    const soundPref = localStorage.getItem('ctf-sound') === 'true';
    document.getElementById('chk-sound').checked = soundPref;
  }

  try {
    // Determine demo mode and which game to load.
    const demoResp = await fetch('/api/demo');
    const demoInfo = await demoResp.json();

    let demoConfig = null;
    let replayUrl  = '/api/replay';

    if (demoInfo.demo) {
      const params  = new URLSearchParams(window.location.search);
      let gameIdx   = parseInt(params.get('game') || '0', 10);
      if (isNaN(gameIdx) || gameIdx < 0) gameIdx = 0;
      if (gameIdx >= demoInfo.count)     gameIdx = 0;

      demoConfig = { gameIdx, gameCount: demoInfo.count };
      replayUrl  = `/api/replay?idx=${gameIdx}`;

      const indicator = document.getElementById('demo-indicator');
      document.getElementById('demo-indicator-label').textContent = `Game ${gameIdx + 1} of ${demoInfo.count}`;
      indicator.classList.remove('hidden');
    }

    msg.textContent = 'Loading replay…';
    const resp = await fetch(replayUrl);
    if (!resp.ok) throw new Error(`Server returned ${resp.status} ${resp.statusText}`);

    msg.textContent = 'Parsing…';
    const replay = await resp.json();

    if (!replay.turns || replay.turns.length === 0) {
      throw new Error('Replay contains no turns.');
    }

    msg.textContent = 'Loading sprites…';
    await initViewer(replay, demoConfig);
    overlay.classList.add('hidden');

  } catch (err) {
    msg.textContent = `Error: ${err.message}`;
    console.error('Failed to load replay:', err);
  }
});
