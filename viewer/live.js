/**
 * viewer/live.js — BYU-I Capture the Flag Live Play Client
 *
 * Connects to live_server.py SSE stream, renders each game tick on a
 * <canvas>, and sends keyboard input + optional chat via POST /live/action.
 *
 * Controls:
 *   W / ↑   — move up
 *   S / ↓   — move down
 *   A / ←   — move left
 *   D / →   — move right
 *   Chat input + Enter — send a chat message
 *
 * No external dependencies. Plain HTML Canvas 2D API only.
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

const SYSTEM_SPRITES = [1,2,3,4,5,6].map(n => `sprites/characters/agent${n}.png`);

const CANVAS_PADDING       = 20;
const AGENT_SPRITE_HALF_WU = 4.0;  // agent sprite half-size in world units
const OBSTACLE_SPRITE_MULT = 1.5;  // obstacle display radius = obs.radius × this
const FLAG_SPRITE_HALF_WU  = 3.0;  // flag sprite half-size in world units
const FLAG_CARRY_OFFSET_WU = 6.0;  // screen-right offset of carried flag center
const GRACE_RING_EXTRA_WU  = 0.8;  // extra radius for grace period dashed ring
const HUMAN_RING_EXTRA_WU  = 1.5;  // extra radius for human player highlight ring
const GRACE_DASH           = [4, 4];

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
    this._ctx          = null;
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
      r:     0.4 + rng() * 0.6,
      angle: rng() * Math.PI,
    });
  }
  return flecks;
}


// ─────────────────────────────────────────────────────────────────────────────
// Image preloading (fire-and-forget for live use)
// ─────────────────────────────────────────────────────────────────────────────

const imgCache = new Map();   // URL → HTMLImageElement (populated as images load)

function preloadImages(urls) {
  [...urls].forEach(url => {
    if (imgCache.has(url)) return;
    const img = new Image();
    img.onload  = () => imgCache.set(url, img);
    img.onerror = () => console.warn(`Sprite not found: ${url}`);
    img.src = url;
  });
}

// Start loading world sprites immediately
preloadImages([
  'sprites/world/flag.png',
  'sprites/world/cactus.png',
  'sprites/world/tree.png',
]);


// ─────────────────────────────────────────────────────────────────────────────
// Renderer
// ─────────────────────────────────────────────────────────────────────────────

class Renderer {
  /**
   * @param {HTMLCanvasElement} canvas
   * @param {object} config        — config from SSE payload
   * @param {Map}    spriteMap     — agent_id → sprite URL
   * @param {Array}  obstacles     — static obstacle list [{center, radius}]
   * @param {Array}  agentMeta     — [{agent_id, name, is_human}]
   * @param {string} humanAgentId
   */
  constructor(canvas, config, spriteMap, obstacles, agentMeta, humanAgentId) {
    this.canvas       = canvas;
    this.ctx          = canvas.getContext('2d');
    this.config       = config;
    this.spriteMap    = spriteMap;
    this.obstacles    = obstacles;
    this.agentMeta    = agentMeta;
    this.humanAgentId = humanAgentId;
    this.showLabels   = true;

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
      const img = imgCache.get(this.obstacleSprites[i]);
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
    const img = imgCache.get('sprites/world/flag.png');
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
    const ctx     = this.ctx;
    const [cx, cy] = this._toCanvas(agentData.position[0], agentData.position[1], tf);
    const sz      = AGENT_SPRITE_HALF_WU * tf.scale;
    const img     = imgCache.get(this.spriteMap.get(agentData.agent_id));
    const isHuman = agentData.agent_id === this.humanAgentId;

    // Sprite faces right by default; flip horizontally when moving left
    const facingLeft = Math.sin(agentData.heading * Math.PI / 180) < 0;

    // Human player highlight ring (outermost, drawn first)
    if (isHuman) {
      const ringR = sz + HUMAN_RING_EXTRA_WU * tf.scale;
      ctx.beginPath();
      ctx.arc(cx, cy, ringR, 0, Math.PI * 2);
      ctx.strokeStyle = 'rgba(50, 150, 255, 0.7)';
      ctx.lineWidth   = 3;
      ctx.stroke();
    }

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

    // Carried flag — drawn before character sprite (behind)
    if (agentData.has_flag) {
      const flagImg = imgCache.get('sprites/world/flag.png');
      const flagR   = FLAG_SPRITE_HALF_WU * tf.scale;
      const offsetX = FLAG_CARRY_OFFSET_WU * tf.scale;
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

    // "YOU" label for human player
    if (isHuman) {
      const ringR = sz + HUMAN_RING_EXTRA_WU * tf.scale;
      ctx.fillStyle    = 'rgba(50, 150, 255, 0.9)';
      ctx.font         = 'bold 9px "Segoe UI", system-ui, sans-serif';
      ctx.textAlign    = 'center';
      ctx.textBaseline = 'bottom';
      ctx.fillText('YOU', cx, cy - ringR - 2);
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

  _getTintedSprite(img, tintColor) {
    if (!this._tintCache) this._tintCache = new Map();
    const key = (img.src || '') + '|' + tintColor;
    if (this._tintCache.has(key)) return this._tintCache.get(key);

    const w = img.naturalWidth  || img.width  || 64;
    const h = img.naturalHeight || img.height || 64;

    const mask = document.createElement('canvas');
    mask.width = w; mask.height = h;
    const mctx = mask.getContext('2d');
    mctx.fillStyle = tintColor;
    mctx.fillRect(0, 0, w, h);
    mctx.globalCompositeOperation = 'destination-in';
    mctx.drawImage(img, 0, 0);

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
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

function escHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function formatEvent(evt, agentNameFn) {
  switch (evt.type) {
    case 'flag_pickup':
      return { cls: 'event-pickup',
        text: `★ ${escHtml(agentNameFn(evt.agent_id))} picked up the flag` };
    case 'tag':
      return { cls: 'event-tag',
        text: `⚡ ${escHtml(agentNameFn(evt.tagger_id))} tagged ${escHtml(agentNameFn(evt.tagged_id))}` };
    case 'respawn':
      return { cls: 'event-respawn',
        text: `↩ ${escHtml(agentNameFn(evt.agent_id))} respawned` };
    case 'timeout':
      return { cls: 'event-timeout',
        text: `⏱ ${escHtml(agentNameFn(evt.agent_id))} timed out` };
    case 'error':
      return { cls: 'event-error',
        text: `⚠ ${escHtml(agentNameFn(evt.agent_id))} error` };
    default:
      return { cls: '', text: escHtml(JSON.stringify(evt)) };
  }
}


// ─────────────────────────────────────────────────────────────────────────────
// Keyboard tracking
// ─────────────────────────────────────────────────────────────────────────────

const TRACKED_KEYS = new Set([
  'ArrowUp', 'ArrowLeft', 'ArrowRight', 'ArrowDown',
  'w', 'a', 'd', 's', 'W', 'A', 'D', 'S',
]);

const keyState = {};
let _gameOver  = false;

function updateKeyBadges() {
  document.getElementById('key-w').classList.toggle('pressed',     !!keyState['w'] || !!keyState['W']);
  document.getElementById('key-up').classList.toggle('pressed',    !!keyState['ArrowUp']);
  document.getElementById('key-s').classList.toggle('pressed',     !!keyState['s'] || !!keyState['S']);
  document.getElementById('key-down').classList.toggle('pressed',  !!keyState['ArrowDown']);
  document.getElementById('key-a').classList.toggle('pressed',     !!keyState['a'] || !!keyState['A']);
  document.getElementById('key-left').classList.toggle('pressed',  !!keyState['ArrowLeft']);
  document.getElementById('key-d').classList.toggle('pressed',     !!keyState['d'] || !!keyState['D']);
  document.getElementById('key-right').classList.toggle('pressed', !!keyState['ArrowRight']);
}

function postAction(chat) {
  if (_gameOver) return;
  const body = { keys: keyState };
  if (chat) body.chat = chat;
  fetch('/live/action', {
    method:  'POST',
    headers: { 'Content-Type': 'application/json' },
    body:    JSON.stringify(body),
  }).catch(() => {});
}

document.addEventListener('keydown', e => {
  if (e.target.tagName === 'INPUT') return;
  if (!TRACKED_KEYS.has(e.key)) return;
  if (keyState[e.key]) return;
  e.preventDefault();
  keyState[e.key] = true;
  updateKeyBadges();
  postAction(null);
});

document.addEventListener('keyup', e => {
  if (!TRACKED_KEYS.has(e.key)) return;
  delete keyState[e.key];
  updateKeyBadges();
  postAction(null);
});

window.addEventListener('blur', () => {
  Object.keys(keyState).forEach(k => delete keyState[k]);
  updateKeyBadges();
  postAction(null);
});


// ─────────────────────────────────────────────────────────────────────────────
// UI helpers
// ─────────────────────────────────────────────────────────────────────────────

function setConnectionStatus(connected, label) {
  const dot  = document.getElementById('conn-dot');
  const text = document.getElementById('conn-label');
  dot.className    = connected ? 'connected' : 'disconnected';
  text.textContent = label ?? (connected ? 'Connected' : 'Disconnected');
}

function updateTurnLabel(data) {
  document.getElementById('turn-label').textContent =
    `Turn ${data.turn_number} / ${data.max_turns}`;
}

function updateScoreboard(data, colorMap) {
  const board  = document.getElementById('scoreboard');
  const sorted = [...data.agents].sort((a, b) => b.score - a.score);
  board.innerHTML = sorted.map(a => {
    const color    = colorMap.get(a.agent_id) || '#888';
    const name     = escHtml(a.name ?? a.agent_id);
    const youBadge = a.is_human
      ? ' <span style="font-size:10px;color:var(--accent);font-weight:600">(you)</span>' : '';
    const flagIcon = a.has_flag ? '<span class="flag-icon">🏳</span>' : '';
    const rowClass = a.has_flag ? 'score-row has-flag' : 'score-row';
    return `<div class="${rowClass}">
      <div class="agent-dot" style="background:${color}"></div>
      <span class="agent-name" style="color:${color}">${name}${youBadge}</span>
      ${flagIcon}
      <span class="agent-score">${a.score}</span>
    </div>`;
  }).join('');
}

function updateEventLog(entries, agentNameFn) {
  const log = document.getElementById('event-log');
  log.innerHTML = entries.map(({ turn, event }) => {
    const { cls, text } = formatEvent(event, agentNameFn);
    return `<div class="event-row">
      <span class="event-turn">${turn}</span>
      <span class="event-text ${cls}">${text}</span>
    </div>`;
  }).join('');
}

function updateChatLog(entries, numericIdMap) {
  const log = document.getElementById('chat-log');
  log.innerHTML = entries.map(({ turn, msg }) => {
    let label = '';
    let cls   = '';
    if (msg.id === 0) {
      cls = 'event-timeout';
    } else {
      const meta = numericIdMap.get(msg.id);
      if (meta) {
        label = `<span style="color:${meta.color};font-weight:600">${escHtml(meta.name)}</span>: `;
      } else {
        label = `<span style="color:var(--text-muted)">[${msg.id}]</span>: `;
        cls = 'event-respawn';
      }
    }
    return `<div class="event-row">
      <span class="event-turn">${turn}</span>
      <span class="event-text ${cls}">${label}${escHtml(msg.message)}</span>
    </div>`;
  }).join('');
}

function showGameOver(data, colorMap) {
  _gameOver = true;
  document.getElementById('game-over-banner').classList.add('visible');

  const sorted = [...data.agents].sort((a, b) => b.score - a.score);
  let rank = 1;
  document.getElementById('final-scores').innerHTML = sorted.map((a, i) => {
    if (i > 0 && a.score < sorted[i-1].score) rank = i + 1;
    const color = colorMap.get(a.agent_id) || '#888';
    const name  = escHtml(a.name ?? a.agent_id);
    return `<div class="final-row ${a.is_human ? 'you' : ''}">
      <span class="final-rank" style="color:${color}">${rank}.</span>
      <span class="final-name" style="color:${color}">${name}</span>
      <span class="final-score">${a.score}</span>
    </div>`;
  }).join('');
}


// ─────────────────────────────────────────────────────────────────────────────
// Bootstrap
// ─────────────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  const canvas    = document.getElementById('game-canvas');
  const container = document.getElementById('canvas-container');
  const overlay   = document.getElementById('loading-overlay');
  const msg       = document.getElementById('loading-message');

  let renderer     = null;
  let colorMap     = null;
  let numericIdMap = null;
  let agentMeta    = null;
  let lastTurnData = null;
  const MAX_LOG    = 30;
  const MAX_CHAT   = 50;
  let logEntries   = [];
  let chatEntries  = [];

  const soundManager = new SoundManager();

  function resizeCanvas() {
    const rect = container.getBoundingClientRect();
    const size = Math.max(Math.min(rect.width, rect.height) - 24, 200);
    canvas.width  = size;
    canvas.height = size;
    if (renderer && lastTurnData) {
      renderer.draw(lastTurnData);
    }
  }

  function agentName(id) {
    if (!agentMeta) return id;
    const m = agentMeta.find(m => m.agent_id === id);
    return m ? m.name : id;
  }

  // ── SSE connection ────────────────────────────────────────────────────────

  const es = new EventSource('/live/stream');
  es.onopen  = () => setConnectionStatus(true);
  es.onerror = () => { if (!_gameOver) { setConnectionStatus(false); soundManager.setPlaying(false); } };

  es.onmessage = (e) => {
    const data = JSON.parse(e.data);

    if (!renderer) {
      // First message — build maps and renderer
      colorMap     = new Map();
      numericIdMap = new Map();
      const spriteMap = new Map();

      data.agents_meta.forEach((a, i) => {
        const color = AGENT_COLORS[i % AGENT_COLORS.length];
        colorMap.set(a.agent_id, color);
        if (a.numeric_id != null) {
          numericIdMap.set(a.numeric_id, { name: a.name, color });
        }
        spriteMap.set(a.agent_id, a.sprite || SYSTEM_SPRITES[i % SYSTEM_SPRITES.length]);
      });

      // Kick off agent sprite loading (world sprites already loading)
      preloadImages([...spriteMap.values()]);

      agentMeta = data.agents_meta;

      resizeCanvas();
      renderer = new Renderer(
        canvas, data.config, spriteMap, data.obstacles, agentMeta, data.human_agent_id,
      );
      overlay.classList.add('hidden');
      new ResizeObserver(resizeCanvas).observe(container);
      soundManager.setPlaying(true);  // game is live — start footstep heartbeat
    }

    // Update numericIdMap from per-turn agent data (captures numeric_ids)
    if (data.agents && numericIdMap) {
      data.agents.forEach(a => {
        if (a.numeric_id != null) {
          const color = colorMap.get(a.agent_id) || '#888';
          numericIdMap.set(a.numeric_id, { name: a.name ?? agentName(a.agent_id), color });
        }
      });
    }

    lastTurnData = data;
    renderer.draw(data);

    updateTurnLabel(data);
    updateScoreboard(data, colorMap);

    // ── Audio ──────────────────────────────────────────────────────────────
    soundManager.updateProximity(computeMinDistToFlag(data));
    if (data.events) {
      for (const evt of data.events) {
        if (evt.type === 'flag_pickup' || evt.type === 'tag') {
          soundManager.playAcquireFlag();
          break;
        }
      }
    }

    if (data.events && data.events.length > 0) {
      data.events.forEach(evt => logEntries.unshift({ turn: data.turn_number, event: evt }));
      if (logEntries.length > MAX_LOG) logEntries = logEntries.slice(0, MAX_LOG);
      updateEventLog(logEntries, agentName);
    }

    if (data.messages && data.messages.length > 0) {
      data.messages.forEach(msg => chatEntries.unshift({ turn: data.turn_number, msg }));
      if (chatEntries.length > MAX_CHAT) chatEntries = chatEntries.slice(0, MAX_CHAT);
      updateChatLog(chatEntries, numericIdMap);
    }

    if (data.game_over) {
      showGameOver(data, colorMap);
      setConnectionStatus(false, 'Game over');
      es.close();
      soundManager.setPlaying(false);
    }
  };

  // ── Options ───────────────────────────────────────────────────────────────

  document.getElementById('chk-labels').addEventListener('change', e => {
    if (!renderer) return;
    renderer.showLabels = e.target.checked;
    if (lastTurnData) renderer.draw(lastTurnData);
  });

  document.getElementById('chk-sound').addEventListener('change', e => {
    soundManager.setEnabled(e.target.checked);
  });

  // ── Chat input ────────────────────────────────────────────────────────────

  function sendChat() {
    const input = document.getElementById('chat-input');
    const text  = input.value.trim();
    if (!text) return;
    input.value = '';
    postAction(text);
  }

  document.getElementById('chat-send').addEventListener('click', sendChat);
  document.getElementById('chat-input').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); sendChat(); }
  });
});
