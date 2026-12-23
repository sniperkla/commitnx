const state = {
  tab: "all", // all | games | watchlist | shader
  viewMode: "card", // card | grid
  mobileChromeCollapsed: false,
  search: "",
  selectedGame: "",
  unreadOnly: false,
  newGameOnly: false,
  shaderOnly: false,
  platformFilter: "All", // All | Switch 2 | Switch
  categoryFilter: "All",
  dateFilter: "24h", // today | 24h | 7d | all
  includeGlobalInWatchlist: true,
  gamesScope: "recent", // recent | all
  pickerPlatform: "All",
  authMode: "login", // login | register
  page: 1,
  pageSize: 15,
  knownGames: [],
  commits: [],
  watchlist: [],
  digest: null,
  settings: {},
  telegram: {
    enabled: false,
    mode: "priority",
    has_token: false,
    has_chat_id: false,
    chat_hint: "",
  },
  ai: {
    provider: "openrouter",
    endpoint: "https://openrouter.ai/api/v1/chat/completions",
    model: "openrouter/free",
    has_key: false,
    key_hint: "",
    configured: false,
  },
  auth: {
    authenticated: false,
    username: "",
    role: "",
    csrf_token: "",
  },
  loaded: false,
  syncing: false,
  lastSyncResult: null,
};

const MAX_VISIBLE_GAME_PILLS = 2;
const EXTRA_GAMES_CHUNK = 50;
const GAME_CARD_VISIBLE_UPDATES = 1;

function isMobileViewport() {
  return Boolean(window.matchMedia && window.matchMedia("(max-width: 680px)").matches);
}

function getEffectiveViewMode() {
  return isMobileViewport() ? "card" : state.viewMode;
}

const TAB_LABELS = {
  all: "All News",
  games: "By Game",
  watchlist: "My Games",
  shader: "Shader & Core",
};

function syncMobileChromeUi() {
  const page = document.querySelector(".page");
  const collapsed = Boolean(state.mobileChromeCollapsed && isMobileViewport());
  if (page) page.classList.toggle("is-chrome-collapsed", collapsed);

  const toggleBtn = $("mobileChromeToggleBtn");
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-expanded", String(!collapsed));
    const label = collapsed ? "Expand header & filters" : "Collapse header & filters";
    toggleBtn.title = label;
    toggleBtn.setAttribute("aria-label", label);
  }

  const pill = $("mobileCollapsedPill");
  if (pill) {
    const base = TAB_LABELS[state.tab] || "All News";
    const activeCount = countSecondaryFilters() + (state.search.trim() ? 1 : 0) + (state.platformFilter !== "All" ? 1 : 0);
    pill.textContent = activeCount > 0 ? `${base} · ${activeCount}` : base;
  }
  requestAnimationFrame(refreshScrollMetrics);
}

function setMobileChromeCollapsed(collapsed) {
  state.mobileChromeCollapsed = Boolean(collapsed);
  try {
    localStorage.setItem("nx_mobile_chrome_collapsed", state.mobileChromeCollapsed ? "1" : "0");
  } catch (_) {}
  syncMobileChromeUi();
}

const TG_MODE_HINTS = {
  all: "Sends a Telegram alert for every new commit in the repository (games, shaders, core, tools, and docs).",
  all_games: "Sends an alert whenever any Switch 1 or Switch 2 game is updated or newly added, even if not in My Games.",
  priority: "Sends an alert for your tracked My Games plus global Shader Chain changes that affect all games.",
  watchlist: "Sends an alert only when one of your tracked My Games is directly updated.",
};

function updateTgModeHint(mode) {
  const el = $("tgModeHint");
  if (el) el.textContent = TG_MODE_HINTS[mode] || TG_MODE_HINTS.priority;
}

const AI_PRESETS = {
  openrouter: { name: "OpenRouter", badge: "300+ models", endpoint: "https://openrouter.ai/api/v1/chat/completions", model: "openrouter/free", keyPlaceholder: "sk-or-v1-... (encrypted at rest)", keyOptional: false },
  openai: { name: "OpenAI", badge: "GPT-4o / o3", endpoint: "https://api.openai.com/v1/chat/completions", model: "gpt-4o-mini", keyPlaceholder: "sk-... (encrypted at rest)", keyOptional: false },
  gemini: { name: "Google Gemini", badge: "Gemini 2.5", endpoint: "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", model: "gemini-2.5-flash", keyPlaceholder: "AIza... (encrypted at rest)", keyOptional: false },
  groq: { name: "Groq", badge: "Ultra-fast", endpoint: "https://api.groq.com/openai/v1/chat/completions", model: "llama-3.3-70b-versatile", keyPlaceholder: "gsk_... (encrypted at rest)", keyOptional: false },
  deepseek: { name: "DeepSeek", badge: "V3 / R1", endpoint: "https://api.deepseek.com/chat/completions", model: "deepseek-chat", keyPlaceholder: "sk-... (encrypted at rest)", keyOptional: false },
  ollama: { name: "Ollama (Local)", badge: "Local · No key", endpoint: "http://localhost:11434/v1/chat/completions", model: "llama3.2", keyPlaceholder: "Optional for local Ollama", keyOptional: true },
  custom: { name: "Custom", badge: "OpenAI-compat", endpoint: "", model: "", keyPlaceholder: "API key (encrypted at rest)", keyOptional: false },
};

let pollTimer = null;
let commitMap = new Map();
let gameGroupMap = new Map();
let commitFilesCache = new Map();
let gameAiCache = new Map();
let gamesRegistryPromise = null;
const $ = (id) => document.getElementById(id);

const ICO = {
  check: '<svg class="ui-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>',
  x: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  plus: '<svg class="ui-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
  newGame: '<svg class="ui-ico" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="16"/><line x1="8" y1="12" x2="16" y2="12"/></svg>',
  chevDown: '<svg class="ui-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>',
  chevUp: '<svg class="ui-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>',
  chevLeft: '<svg class="ui-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>',
  chevRight: '<svg class="ui-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>',
  ext: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>',
  spark: '<svg class="ui-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"/><path d="M19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9L19 15z"/></svg>',
  refresh: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>',
  statusPlayable: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="9 12 11.2 14.2 15.5 9.8"/></svg>',
  statusIngame: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polygon points="10 8.5 16 12 10 15.5" fill="currentColor" stroke="none"/></svg>',
  statusBootable: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg>',
  statusUnplayable: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>',
  statusUnknown: '<svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 0 1 5 .5c0 1.5-2.5 2-2.5 3.5"/><circle cx="12" cy="17" r=".8" fill="currentColor" stroke="none"/></svg>',
};

function esc(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function safeHttpsUrl(url) {
  const s = String(url || "").trim();
  return s.startsWith("https://") ? s : "#";
}

function gameIconUrl(name, titleId) {
  const tid = (titleId || "").trim().toUpperCase();
  const idPart = /^[0-9A-F]{16}$/.test(tid) ? tid : "0000000000000000";
  return `/api/game-icon/${idPart}?n=${encodeURIComponent(name || "")}`;
}

function gameIconImg(name, titleId, sizeClass = "game-ico-xs") {
  return `<img class="game-ico ${sizeClass}" src="${gameIconUrl(name, titleId)}" alt="" loading="lazy" decoding="async" />`;
}

const FALLBACK_ART_META = {
  "Shader Chain": {
    cls: "shader",
    tag: "SHDR",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 12 12 17 22 12"/><polyline points="2 17 12 22 22 17"/></svg>',
  },
  "NSO Rewriter": {
    cls: "nso",
    tag: "NSO",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="0.8"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>',
  },
  "Graphics / Metal": {
    cls: "gfx",
    tag: "GFX",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/></svg>',
  },
  "Host / Horizon": {
    cls: "hos",
    tag: "HOS",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="14" rx="2.5"/><polyline points="7 9 10 11.5 7 14"/><line x1="12.5" y1="14" x2="17" y2="14"/><line x1="8" y1="21" x2="16" y2="21"/></svg>',
  },
  "Launcher / GUI": {
    cls: "gui",
    tag: "GUI",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="9" y1="9" x2="9" y2="20"/></svg>',
  },
  "Build / Tools": {
    cls: "tools",
    tag: "TOOL",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>',
  },
  Docs: {
    cls: "docs",
    tag: "DOCS",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>',
  },
  default: {
    cls: "core",
    tag: "CORE",
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="6" width="19" height="12" rx="4"/><line x1="7.5" y1="6" x2="7.5" y2="18"/><line x1="16.5" y1="6" x2="16.5" y2="18"/><circle cx="5" cy="10" r="0.9" fill="currentColor" stroke="none"/><circle cx="19" cy="14" r="0.9" fill="currentColor" stroke="none"/></svg>',
  },
};

function renderFallbackArtwork(commit) {
  const cat = (commit && commit.category) || "";
  const meta =
    FALLBACK_ART_META[cat] ||
    (commit && commit.shader_chain_changed ? FALLBACK_ART_META["Shader Chain"] : FALLBACK_ART_META.default);
  return `<div class="card-art card-art-fallback card-art-fb-${meta.cls}" aria-hidden="true">${meta.svg}<span class="card-art-fb-tag">${meta.tag}</span></div>`;
}

function renderCardArtwork(sortedGames, commit) {
  if (!sortedGames || !sortedGames.length) return renderFallbackArtwork(commit);
  const named = sortedGames.filter((g) => g.name && !g.name.startsWith("Title "));
  const pick = named.length ? named : sortedGames;
  if (pick.length >= 4) {
    const tiles = pick
      .slice(0, 4)
      .map((g) => `<img src="${gameIconUrl(g.name, g.title_id)}" alt="" loading="lazy" decoding="async" />`)
      .join("");
    return `<div class="card-art card-art-grid">${tiles}</div>`;
  }
  const primary = pick[0];
  return `<div class="card-art"><img src="${gameIconUrl(primary.name, primary.title_id)}" alt="${esc(primary.name)}" loading="lazy" decoding="async" /></div>`;
}

function relativeTime(isoStr) {
  if (!isoStr) return "";
  const dt = new Date(isoStr);
  if (isNaN(dt.getTime())) return isoStr;
  const sec = Math.floor((Date.now() - dt.getTime()) / 1000);
  if (sec < 60) return "just now";
  const mins = Math.floor(sec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  if (days < 14) return `${days}d ago`;
  return dt.toLocaleDateString();
}

function dateBucket(isoStr) {
  const dt = new Date(isoStr);
  if (isNaN(dt.getTime())) return "Earlier";
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const startYesterday = new Date(startToday.getTime() - 86400000);
  if (dt >= startToday) return "Today";
  if (dt >= startYesterday) return "Yesterday";
  return "Earlier";
}

let appToken = (document.querySelector('meta[name="nx-app-token"]') || {}).content || "";

async function refreshAppToken() {
  try {
    const res = await fetch("/", { credentials: "same-origin", cache: "no-store" });
    if (!res.ok) return false;
    const html = await res.text();
    const m = html.match(/<meta\s+name="nx-app-token"\s+content="([^"]+)"/i);
    if (m && m[1] && m[1] !== "__NX_APP_TOKEN__") {
      appToken = m[1];
      return true;
    }
  } catch (_) {}
  return false;
}

function internalApiHeaders(extra = {}) {
  return {
    "X-Requested-With": "NXNativeWebApp",
    "X-App-Token": appToken,
    ...extra,
  };
}

async function apiGet(url, _retried = false) {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: internalApiHeaders(),
  });
  if (res.status === 403 && !_retried) {
    const errData = await res.json().catch(() => ({}));
    if (errData.code === "TOKEN_EXPIRED" && (await refreshAppToken())) {
      return apiGet(url, true);
    }
    throw new Error(`HTTP ${res.status}`);
  }
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function apiPost(url, payload = {}, _retried = false) {
  const extra = { "Content-Type": "application/json" };
  if (state.auth && state.auth.csrf_token) {
    extra["X-CSRF-Token"] = state.auth.csrf_token;
  }
  const res = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: internalApiHeaders(extra),
    body: JSON.stringify(payload),
  });
  const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
  if (res.status === 403 && data.code === "TOKEN_EXPIRED" && !_retried) {
    if (await refreshAppToken()) {
      return apiPost(url, payload, true);
    }
  }
  if (res.status === 401) {
    openAuthModal("login");
  }
  return { status: res.status, ...data };
}

function requireLoginOrRun(fn) {
  if (!state.auth.authenticated) {
    openAuthModal("login");
    return;
  }
  fn();
}

async function loadGamesRegistry(force = false) {
  if (!force && state.knownGames.length) return state.knownGames;
  if (!force && gamesRegistryPromise) return gamesRegistryPromise;
  gamesRegistryPromise = (async () => {
    try {
      const data = await apiGet("/api/games");
      state.knownGames = data.games || [];
      if (!$("myGamesModal").classList.contains("hidden")) {
        renderPickerResults();
      }
      if (state.tab === "games") {
        renderMainContent();
      }
      renderParallaxCovers();
      return state.knownGames;
    } catch (_) {
      return state.knownGames;
    } finally {
      gamesRegistryPromise = null;
    }
  })();
  return gamesRegistryPromise;
}

let lastGamesSyncSeen = "";

function renderFeedSkeleton(count = 4) {
  const card = `
    <div class="skel-card">
      <div class="skel-top">
        <div class="skel-pills"><span class="skel skel-pill skel-pill-sm"></span><span class="skel skel-pill"></span><span class="skel skel-pill"></span></div>
        <span class="skel skel-time"></span>
      </div>
      <div class="skel-body">
        <span class="skel skel-art"></span>
        <div class="skel-lines"><span class="skel skel-title"></span><span class="skel skel-line"></span><span class="skel skel-line skel-line-short"></span></div>
      </div>
      <div class="skel-footer"><span class="skel skel-pill"></span><span class="skel skel-pill skel-pill-sm"></span></div>
    </div>
  `;
  return Array.from({ length: count }, () => card).join("");
}

function renderHistorySkeleton(count = 3) {
  const row = `<li class="skel-row"><span class="skel skel-title"></span><span class="skel skel-line"></span><span class="skel skel-line skel-line-short"></span></li>`;
  return `<ul class="game-update-list">${Array.from({ length: count }, () => row).join("")}</ul>`;
}

function renderPickerSkeleton(count = 6) {
  const item = `<div class="skel-picker-item"><span class="skel skel-picker-ico"></span><div class="skel-lines"><span class="skel skel-line"></span><span class="skel skel-line skel-line-short"></span></div></div>`;
  return Array.from({ length: count }, () => item).join("");
}

async function loadFeed() {
  try {
    const data = await apiGet("/api/feed");
    state.loaded = true;
    state.commits = data.commits || [];
    commitMap = new Map(state.commits.map((c) => [c.sha, c]));
    state.watchlist = data.watchlist || [];
    state.digest = data.digest || null;
    state.settings = data.settings || {};
    state.telegram = data.telegram || state.telegram;
    state.ai = data.ai || state.ai;
    state.auth = data.auth || state.auth;
    state.syncing = Boolean(data.syncing);
    state.lastSyncResult = data.last_sync_result || null;

    const gs = state.settings.last_games_sync || "";
    if (gs && gs !== lastGamesSyncSeen) {
      lastGamesSyncSeen = gs;
      if (state.knownGames.length) loadGamesRegistry();
    }

    renderAll();
    scheduleNextPoll(state.syncing);
  } catch (err) {
    if (!state.loaded) {
      state.loaded = true;
      renderAll();
    }
    showError(`Could not load updates: ${err.message}`);
    scheduleNextPoll(false);
  }
}

function scheduleNextPoll(isSyncing) {
  clearTimeout(pollTimer);
  if (document.visibilityState === "hidden" && !isSyncing) {
    return;
  }
  pollTimer = setTimeout(() => {
    if (document.visibilityState === "hidden" && !isSyncing) return;
    loadFeed();
  }, isSyncing ? 2000 : 60000);
}

function showError(msg) {
  const el = $("errorBanner");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
  } else {
    el.textContent = msg;
    el.classList.remove("hidden");
  }
}

function commitMatchesWatchlist(commit) {
  if (!state.watchlist.length) return false;
  const hay = (
    commit.subject +
    " " +
    commit.summary +
    " " +
    (commit.affected_games || []).map((g) => `${g.name} ${g.title_id || ""}`).join(" ")
  ).toLowerCase();
  return state.watchlist.some((w) => {
    const tid = (w.title_id || "").toLowerCase();
    const q = (w.query || w.label || "").toLowerCase();
    return (tid && hay.includes(tid)) || (q && hay.includes(q));
  });
}

function isGameTracked(name, titleId) {
  const nl = (name || "").toLowerCase();
  const tl = (titleId || "").toLowerCase();
  return state.watchlist.some(
    (w) => (tl && (w.title_id || "").toLowerCase() === tl) || (w.label || "").toLowerCase() === nl
  );
}

function setAuthMode(mode) {
  state.authMode = mode;
  const isReg = mode === "register";
  $("authModeTabs").querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.mode === mode);
  });
  $("authModalTitle").textContent = isReg ? "Create Account" : "Sign In";
  $("authModalHint").textContent = isReg
    ? "Create your own account to track your games and get personal Telegram alerts."
    : "Sign in to access your personal game watchlist & encrypted Telegram alerts.";
  $("authSubmitBtn").textContent = isReg ? "Create Account" : "Sign In";
  $("authPasswordHint").classList.toggle("hidden", !isReg);
  $("authPassword").autocomplete = isReg ? "new-password" : "current-password";
  $("authError").classList.add("hidden");
}

function openAuthModal(mode = "login") {
  setAuthMode(mode);
  $("authUsername").value = "";
  $("authPassword").value = "";
  $("authModal").classList.remove("hidden");
  $("authUsername").focus();
}

function renderAuthControls() {
  const authed = Boolean(state.auth.authenticated);
  $("markAllReadBtn").classList.toggle("hidden", !authed);
  $("syncBtn").classList.toggle("hidden", !authed);
  $("settingsBtn").classList.toggle("hidden", !authed);
  const divider = $("headerDivider");
  if (divider) divider.classList.toggle("hidden", !authed);

  const authBtn = $("authBtn");
  if (authed) {
    const uname = String(state.auth.username || "User");
    const initial = uname.trim().charAt(0).toUpperCase() || "U";
    authBtn.className = "btn btn-ghost auth-user-btn";
    authBtn.title = `Log out (${uname})`;
    authBtn.setAttribute("aria-label", `Log out (${uname})`);
    authBtn.innerHTML = `<span class="user-avatar" aria-hidden="true">${esc(initial)}</span><span class="auth-user-label">${esc(uname)}</span><svg class="ui-ico auth-logout-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>`;
  } else {
    authBtn.className = "btn btn-primary";
    authBtn.title = "Sign in or create account";
    authBtn.setAttribute("aria-label", "Sign in or create account");
    authBtn.textContent = "Sign In";
  }
}

function renderAll() {
  renderAuthControls();

  const s = state.settings;
  const statusEl = $("syncStatusText");
  if (state.syncing) {
    statusEl.textContent = "Syncing…";
  } else {
    const repo = s.repo || "seedds/nxnative";
    const updated = s.last_sync ? `Updated ${relativeTime(s.last_sync)}` : repo;
    const gamesCount = state.knownGames.length || Number(s.games_count || 0);
    const tailBits = [];
    if (gamesCount) tailBits.push(`${gamesCount} games`);
    if (state.auth.authenticated && state.telegram.enabled) tailBits.push("Telegram ON");
    statusEl.innerHTML =
      (s.last_sync ? `<span class="brand-sub-extra">${esc(repo)} · </span>` : "") +
      `<span>${esc(updated)}</span>` +
      (tailBits.length ? `<span class="brand-sub-extra"> · ${esc(tailBits.join(" · "))}</span>` : "");
  }

  $("syncBtn").disabled = state.syncing;
  $("syncSpinner").classList.toggle("hidden", !state.syncing);
  const syncIcon = $("syncIcon");
  if (syncIcon) syncIcon.classList.toggle("hidden", state.syncing);
  $("syncBtnLabel").textContent = state.syncing ? "Syncing…" : "Refresh";

  if (state.lastSyncResult && state.lastSyncResult.ok === false && state.lastSyncResult.error) {
    showError(state.lastSyncResult.error);
  } else {
    showError("");
  }

  renderHero();
  renderTrackedPills();
  renderTabCounts();
  renderFilterStrip();
  syncMobileChromeUi();
  renderMainContent();
  renderParallaxCovers();
  requestAnimationFrame(refreshScrollMetrics);
}

function renderHero() {
  const d = state.digest || { watchlist_hits: [] };
  const alertEl = $("watchlistAlertBar");
  if (!alertEl) return;
  if (d.watchlist_hits && d.watchlist_hits.length > 0) {
    const names = [...new Set(d.watchlist_hits.map((h) => h.game))];
    alertEl.innerHTML = `
      <span class="watchlist-alert-text">New update for your tracked game${names.length === 1 ? "" : "s"}: <strong>${esc(names.join(", "))}</strong></span>
      <button class="btn-link watchlist-alert-btn" id="jumpWatchlistBtn"><span>View</span>${ICO.chevRight}</button>
    `;
    alertEl.classList.remove("hidden");
    $("jumpWatchlistBtn").addEventListener("click", () => switchTab("watchlist"));
  } else {
    alertEl.classList.add("hidden");
  }
}

function renderTrackedPills() {
  const container = $("trackedPills");
  const hint = $("myGamesHint");
  const authed = Boolean(state.auth.authenticated);

  if (!authed) {
    hint.textContent = "Sign in to track your own games & receive personal Telegram alerts";
    container.innerHTML = "";
    return;
  }

  if (!state.watchlist.length) {
    hint.textContent = "Add games you play to see if new commits affect them";
    container.innerHTML = "";
    return;
  }

  hint.textContent = `${state.watchlist.length} game${state.watchlist.length === 1 ? "" : "s"} tracked`;

  container.innerHTML = state.watchlist
    .map((w) => {
      const tid = (w.title_id || "").toLowerCase();
      const q = (w.query || w.label || "").toLowerCase();
      const newHits = state.commits.filter((c) => {
        if (c.is_read) return false;
        const hay = (
          c.subject +
          " " +
          c.summary +
          " " +
          (c.affected_games || []).map((g) => `${g.name} ${g.title_id || ""}`).join(" ")
        ).toLowerCase();
        return (tid && hay.includes(tid)) || (q && hay.includes(q));
      }).length;

      return `
        <span class="tracked-chip ${newHits > 0 ? "has-updates" : ""}">
          <button class="chip-main" data-focus-watch="${esc(w.label)}">
            ${gameIconImg(w.label, w.title_id, "game-ico-sm")}
            <span>${esc(w.label)}</span>
            ${newHits > 0 ? `<span class="pill pill-new">${newHits} new</span>` : ""}
          </button>
          <button class="chip-del" data-del-watch="${w.id}" title="Remove" aria-label="Remove">${ICO.x}</button>
        </span>
      `;
    })
    .join("");

  container.querySelectorAll("[data-focus-watch]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedGame = btn.dataset.focusWatch;
      $("myGamesModal").classList.add("hidden");
      switchTab("all");
    });
  });

  container.querySelectorAll("[data-del-watch]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await apiPost("/api/watchlist/delete", { id: Number(btn.dataset.delWatch) });
      loadFeed();
    });
  });
}

function renderPickerResults() {
  const q = ($("pickerInput").value || "").trim().toLowerCase();
  const plat = state.pickerPlatform;
  const container = $("pickerResults");

  let list = state.knownGames.filter((g) => !g.name.startsWith("Title "));
  if (plat !== "All") {
    list = list.filter((g) => g.platform === plat);
  }
  if (q) {
    list = list.filter(
      (g) => g.name.toLowerCase().includes(q) || g.title_id.toLowerCase().includes(q)
    );
  }

  list.sort((a, b) => {
    const aSw2 = a.platform === "Switch 2" ? 0 : 1;
    const bSw2 = b.platform === "Switch 2" ? 0 : 1;
    if (aSw2 !== bSw2) return aSw2 - bSw2;
    if (q) {
      const aStart = a.name.toLowerCase().startsWith(q) ? 0 : 1;
      const bStart = b.name.toLowerCase().startsWith(q) ? 0 : 1;
      if (aStart !== bStart) return aStart - bStart;
    }
    return a.name.localeCompare(b.name);
  });

  const shown = list.slice(0, 18);
  if (!shown.length) {
    container.innerHTML = q
      ? `<button type="button" class="picker-item" id="addCustomGameBtn">
           <span class="picker-item-name">+ Track "${esc($("pickerInput").value.trim())}"</span>
           <span class="picker-item-meta">Custom game name</span>
         </button>`
      : renderPickerSkeleton(6);
    const customBtn = $("addCustomGameBtn");
    if (customBtn) {
      customBtn.addEventListener("click", async () => {
        const res = await apiPost("/api/watchlist", { label: $("pickerInput").value.trim(), title_id: "" });
        if (res.ok) {
          $("pickerInput").value = "";
          await loadFeed();
          renderPickerResults();
        }
      });
    }
    return;
  }

  container.innerHTML = shown
    .map((g) => {
      const tracked = isGameTracked(g.name, g.title_id);
      return `
        <button type="button" class="picker-item" data-pick-name="${esc(g.name)}" data-pick-tid="${esc(g.title_id)}">
          ${gameIconImg(g.name, g.title_id, "game-ico-md")}
          <div class="picker-item-info">
            <span class="picker-item-name">${esc(g.name)} ${tracked ? ICO.check : ""}</span>
            <span class="picker-item-meta">
              <span class="pill ${g.platform === "Switch 2" ? "pill-switch2" : "pill-switch1"}">${esc(g.platform)}</span>
              <span>${esc(g.title_id)}</span>
            </span>
          </div>
        </button>
      `;
    })
    .join("");

  container.querySelectorAll("[data-pick-name]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const res = await apiPost("/api/watchlist", {
        label: btn.dataset.pickName,
        title_id: btn.dataset.pickTid,
      });
      if (res.ok) {
        $("pickerInput").value = "";
        await loadFeed();
        renderPickerResults();
      }
    });
  });
}

function renderTabCounts() {
  const badge = $("watchlistTabCount");
  const iconBadge = $("myGamesIconBadge");
  const hits = state.digest && state.digest.watchlist_hits ? state.digest.watchlist_hits.length : 0;
  if (hits > 0) {
    badge.textContent = String(hits);
    badge.classList.remove("hidden");
    if (iconBadge) {
      iconBadge.textContent = String(hits);
      iconBadge.classList.remove("hidden");
    }
  } else {
    badge.classList.add("hidden");
    if (iconBadge) iconBadge.classList.add("hidden");
  }
}

function matchesDateFilter(isoStr) {
  if (state.dateFilter === "all") return true;
  const dt = new Date(isoStr);
  if (isNaN(dt.getTime())) return false;
  const now = Date.now();
  if (state.dateFilter === "today") {
    const d = new Date();
    const startToday = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    return dt.getTime() >= startToday;
  }
  const hours = state.dateFilter === "24h" ? 24 : 168;
  return now - dt.getTime() <= hours * 3600000;
}

function hasActiveFilters() {
  return Boolean(
    state.platformFilter !== "All" ||
      state.categoryFilter !== "All" ||
      state.dateFilter !== "24h" ||
      state.unreadOnly ||
      state.newGameOnly ||
      state.shaderOnly ||
      state.selectedGame
  );
}

function countSecondaryFilters() {
  let n = 0;
  if (state.categoryFilter !== "All") n += 1;
  if (state.unreadOnly) n += 1;
  if (state.newGameOnly) n += 1;
  if (state.shaderOnly) n += 1;
  return n;
}

function syncFilterControls() {
  $("platformFilterPills").querySelectorAll("[data-plat-filter]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.platFilter === state.platformFilter);
  });
  $("categoryFilter").value = state.categoryFilter;
  $("dateFilter").value = state.dateFilter;
  syncCustomSelects();
  $("unreadFilterBtn").classList.toggle("active", state.unreadOnly);
  $("unreadFilterBtn").setAttribute("aria-pressed", String(state.unreadOnly));
  $("newGameFilterBtn").classList.toggle("active", state.newGameOnly);
  $("newGameFilterBtn").setAttribute("aria-pressed", String(state.newGameOnly));
  $("shaderFilterBtn").classList.toggle("active", state.shaderOnly);
  $("shaderFilterBtn").setAttribute("aria-pressed", String(state.shaderOnly));
  const secCount = countSecondaryFilters();
  const moreBtn = $("moreFiltersBtn");
  const badge = $("activeFilterBadge");
  if (moreBtn && badge) {
    moreBtn.classList.toggle("has-active", secCount > 0);
    badge.textContent = String(secCount);
    badge.classList.toggle("hidden", secCount === 0);
  }
  $("resetFiltersBtn").classList.toggle("hidden", !hasActiveFilters());
  const effectiveMode = getEffectiveViewMode();
  const viewPills = $("viewModePills");
  if (viewPills) {
    viewPills.querySelectorAll("[data-view-mode]").forEach((btn) => {
      const active = btn.dataset.viewMode === effectiveMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
  const main = $("mainContent");
  if (main) main.dataset.viewMode = effectiveMode;
  const plat = state.platformFilter || "All";
  const bg = $("nxParallaxBg");
  if (bg) bg.dataset.bgPlatform = plat;
  const prog = $("nxScrollProgress");
  if (prog) prog.dataset.bgPlatform = plat;
}

function renderFilterStrip() {
  syncFilterControls();
  const strip = $("filterStrip");
  if (!state.selectedGame) {
    strip.classList.add("hidden");
  } else {
    $("filterStripText").textContent = `Focused game: ${state.selectedGame}`;
    strip.classList.remove("hidden");
  }
}

function commitMatchesBarFilters(c) {
  if (state.unreadOnly && c.is_read) return false;
  if (state.newGameOnly && !c.has_new_game) return false;
  if (state.shaderOnly && !c.shader_chain_changed) return false;
  if (state.categoryFilter !== "All" && c.category !== state.categoryFilter) return false;
  if (!matchesDateFilter(c.date)) return false;
  if (state.platformFilter !== "All") {
    const games = c.affected_games || [];
    if (!games.some((g) => (g.platform || "Switch") === state.platformFilter)) return false;
  }
  return true;
}

function getFilteredCommits() {
  const q = state.search.trim().toLowerCase();
  const sg = state.selectedGame.trim().toLowerCase();

  return state.commits.filter((c) => {
    if (!commitMatchesBarFilters(c)) return false;

    if (state.tab === "shader") {
      if (!c.shader_chain_changed && !c.is_global_impact) return false;
    } else if (state.tab === "watchlist") {
      const direct = commitMatchesWatchlist(c);
      const globalOk = state.includeGlobalInWatchlist && (c.shader_chain_changed || c.is_global_impact);
      if (!direct && !globalOk) return false;
    }

    if (sg) {
      const hay = (
        c.subject +
        " " +
        c.summary +
        " " +
        (c.affected_games || []).map((g) => `${g.name} ${g.title_id || ""}`).join(" ")
      ).toLowerCase();
      if (!hay.includes(sg)) return false;
    }

    if (q) {
      const hay = (
        c.headline +
        " " +
        c.summary +
        " " +
        c.subject +
        " " +
        c.short_sha +
        " " +
        (c.affected_games || []).map((g) => `${g.name} ${g.title_id || ""}`).join(" ")
      ).toLowerCase();
      if (!hay.includes(q)) return false;
    }

    return true;
  });
}

function syncTopPager(page, totalPages, total, startIdx, endIdx, noun) {
  const pager = $("topPager");
  if (!pager) return;
  if (!total || totalPages <= 1) {
    pager.classList.add("hidden");
    return;
  }
  pager.classList.remove("hidden");
  const prevBtn = $("topPrevPageBtn");
  const nextBtn = $("topNextPageBtn");
  const label = $("topPagerLabel");
  if (prevBtn) prevBtn.disabled = page <= 1;
  if (nextBtn) nextBtn.disabled = page >= totalPages;
  if (label) {
    label.textContent = `${page} / ${totalPages}`;
    label.title = `Showing ${startIdx + 1}–${endIdx} of ${total} ${noun}`;
  }
}

function syncGamesSubbar() {
  const subbar = $("gamesSubbar");
  if (!subbar) return;
  subbar.classList.toggle("hidden", state.tab !== "games");
  const pills = $("gamesScopePills");
  if (pills) {
    pills.querySelectorAll("[data-games-scope]").forEach((btn) => {
      const active = btn.dataset.gamesScope === state.gamesScope;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
  const countEl = $("gamesScopeAllCount");
  if (countEl) {
    const total = state.knownGames.length || Number((state.settings || {}).games_count || 0);
    countEl.textContent = total > 0 ? `(${total.toLocaleString()})` : "";
  }
  const hintEl = $("gamesSubbarHint");
  if (hintEl) {
    hintEl.textContent =
      state.gamesScope === "all"
        ? "Browsing all indexed games. Click All-time history on any card to load commits from GitHub."
        : "Showing games with recent commits. Search or switch to All Games to browse the full catalog.";
  }
}

function renderMainContent() {
  $("watchlistSubbar").classList.toggle("hidden", state.tab !== "watchlist");
  syncGamesSubbar();
  const container = $("mainContent");

  if (!state.loaded || (state.syncing && !state.commits.length)) {
    syncTopPager(1, 1, 0, 0, 0, "");
    container.setAttribute("aria-busy", "true");
    container.innerHTML = renderFeedSkeleton(4);
    return;
  }
  container.removeAttribute("aria-busy");

  if (state.tab === "watchlist" && !state.watchlist.length) {
    syncTopPager(1, 1, 0, 0, 0, "");
    container.innerHTML = `
      <div class="empty-card">
        ${state.auth.authenticated ? "You haven't added any games yet." : "Sign in to build your personal game watchlist."}<br /><br />
        <button class="btn btn-primary" id="emptyAddGameBtn">${
          state.auth.authenticated ? "+ Add Your First Game" : "Sign In / Register"
        }</button>
      </div>
    `;
    return;
  }

  if (state.tab === "games") {
    renderByGameView(container);
    return;
  }

  const commits = getFilteredCommits();
  if (!commits.length) {
    syncTopPager(1, 1, 0, 0, 0, "");
    const canExpand = state.commits.length > 0 && state.dateFilter !== "all";
    container.innerHTML = `<div class="empty-card">No matching updates right now.${
      canExpand
        ? `<br /><br /><button type="button" class="btn btn-soft" data-expand-date="all">Show All Time</button>`
        : ""
    }</div>`;
    return;
  }

  renderFeedView(container, commits);
}

function buildPageNumbers(current, total) {
  if (total <= 7) {
    return Array.from({ length: total }, (_, i) => i + 1);
  }
  const pages = [1];
  const left = Math.max(2, current - 1);
  const right = Math.min(total - 1, current + 1);
  if (left > 2) pages.push("...");
  for (let p = left; p <= right; p++) pages.push(p);
  if (right < total - 1) pages.push("...");
  pages.push(total);
  return pages;
}

function renderPaginationBar(page, totalPages, total, startIdx, endIdx, noun) {
  const pageBtns =
    totalPages > 1
      ? `<div class="pagination-pages">
          <button type="button" class="page-btn page-btn-nav" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>${ICO.chevLeft}<span>Prev</span></button>
          <span class="page-mobile-indicator" aria-hidden="true">${page} / ${totalPages}</span>
          ${buildPageNumbers(page, totalPages)
            .map((p) =>
              p === "..."
                ? `<span class="page-ellipsis">…</span>`
                : `<button type="button" class="page-btn page-btn-num ${p === page ? "active" : ""}" data-page="${p}" ${
                    p === page ? 'aria-current="page"' : ""
                  }>${p}</button>`
            )
            .join("")}
          <button type="button" class="page-btn page-btn-nav" data-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}><span>Next</span>${ICO.chevRight}</button>
        </div>`
      : "";

  const sizeOptions = [10, 15, 25, 50]
    .map((n) => `<option value="${n}" ${n === state.pageSize ? "selected" : ""}>${n} / page</option>`)
    .join("");

  return `
    <nav class="pagination-bar" aria-label="Pagination">
      <span class="pagination-info">Showing ${startIdx + 1}–${endIdx} of ${total} ${noun}</span>
      ${pageBtns}
      <select class="page-size-select" id="pageSizeSelect" aria-label="Items per page">
        ${sizeOptions}
      </select>
    </nav>
  `;
}

function renderPaginatedList(container, mode, items) {
  const total = items.length;
  const perPage = state.pageSize;
  const totalPages = Math.max(1, Math.ceil(total / perPage));
  state.page = Math.min(Math.max(1, state.page), totalPages);

  const startIdx = (state.page - 1) * perPage;
  const endIdx = Math.min(total, startIdx + perPage);
  const slice = items.slice(startIdx, endIdx);

  let itemsHtml = "";
  if (mode === "games") {
    itemsHtml = `<div class="games-grid-wrap">${slice.map(renderGameGroupCard).join("")}</div>`;
  } else {
    let lastBucket = "";
    const parts = [];
    for (const c of slice) {
      const bucket = dateBucket(c.date);
      if (bucket !== lastBucket) {
        if (lastBucket) parts.push("</div>");
        lastBucket = bucket;
        parts.push(`<div class="date-group-title">${bucket}</div><div class="feed-list">`);
      }
      parts.push(renderNewsCard(c));
    }
    if (lastBucket) parts.push("</div>");
    itemsHtml = parts.join("");
  }

  container.dataset.viewMode = getEffectiveViewMode();
  const noun = mode === "games" ? "games" : "updates";
  syncTopPager(state.page, totalPages, total, startIdx, endIdx, noun);
  container.innerHTML =
    itemsHtml + renderPaginationBar(state.page, totalPages, total, startIdx, endIdx, noun);
  initCustomSelects(container);
  syncReadMoreButtons(container);
}

function getReadMoreParagraph(btn) {
  if (!btn) return null;
  if (btn.previousElementSibling && btn.previousElementSibling.tagName === "P") {
    return btn.previousElementSibling;
  }
  const container = btn.closest(".game-update-item, .news-card");
  return container ? container.querySelector("p[data-clampable='1'], p.card-desc") : null;
}

function syncReadMoreButtons(scopeEl) {
  if (!scopeEl) return;
  requestAnimationFrame(() => {
    scopeEl.querySelectorAll("[data-read-more]").forEach((btn) => {
      const p = getReadMoreParagraph(btn);
      if (!p || !p.classList.contains("clamp-2")) return;
      const isOverflowing = p.scrollHeight > p.clientHeight + 2;
      btn.classList.toggle("hidden", !isOverflowing);
    });
  });
}

function renderClampedText(text, className = "", inlineBtn = true) {
  const s = String(text || "");
  const cls = className ? `${className} clamp-2` : "clamp-2";
  if (s.length <= 100) {
    return `<p${className ? ` class="${className}"` : ""}>${esc(s)}</p>`;
  }
  const pHtml = `<p class="${cls}" data-clampable="1">${esc(s)}</p>`;
  return inlineBtn
    ? `${pHtml}<button type="button" class="btn-link read-more-btn hidden" data-read-more="1">Read more</button>`
    : pHtml;
}

function renderGameUpdateRow(c) {
  const otherCount = Math.max(0, (c.affected_games || []).length - 1);
  const cleanTitle = c.subject || c.headline.split(" — ").slice(-1)[0];
  const newGameBadge = c.has_new_game
    ? `<span class="pill pill-new-game">${ICO.newGame}<span>New Game</span></span>`
    : "";
  const sharedBadge =
    otherCount > 0
      ? `<span class="pill pill-cat">+${otherCount} other game${otherCount === 1 ? "" : "s"}</span>`
      : "";
  const hasLongSummary = String(c.summary || "").length > 100;
  return `
    <li class="game-update-item">
      <div class="game-update-main">
        <strong class="game-update-head"><span class="game-update-title" title="${esc(cleanTitle)}">${esc(cleanTitle)}</span>${newGameBadge}${sharedBadge}</strong>
        ${renderClampedText(c.summary, "", false)}
      </div>
      <div class="game-update-side">
        <a class="btn-link" href="${esc(safeHttpsUrl(c.html_url))}" target="_blank" rel="noopener noreferrer">${relativeTime(c.date)}</a>
        ${hasLongSummary ? `<button type="button" class="btn-link read-more-btn hidden" data-read-more="1">Read more</button>` : ""}
      </div>
    </li>
  `;
}

function renderAiMarkdown(md) {
  const lines = String(md || "").split(/\r?\n/);
  const out = [];
  let inList = false;
  const fmtInline = (s) =>
    esc(s)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
      continue;
    }
    const h = line.match(/^#{1,4}\s+(.+)$/);
    if (h) {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
      out.push(`<h4>${fmtInline(h[1])}</h4>`);
      continue;
    }
    const b = line.match(/^[-*•]\s+(.+)$/);
    if (b) {
      if (!inList) {
        out.push("<ul>");
        inList = true;
      }
      out.push(`<li>${fmtInline(b[1])}</li>`);
      continue;
    }
    if (inList) {
      out.push("</ul>");
      inList = false;
    }
    out.push(`<p>${fmtInline(line)}</p>`);
  }
  if (inList) out.push("</ul>");
  return out.join("");
}

let _detectedDevicePromise = null;

function _detectWebGLRenderer() {
  try {
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl") || canvas.getContext("experimental-webgl");
    if (!gl) return "";
    const dbg = gl.getExtension("WEBGL_debug_renderer_info");
    const raw = dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
    const lose = gl.getExtension("WEBGL_lose_context");
    if (lose) lose.loseContext();
    if (!raw) return "";
    const s = String(raw).trim();
    const metalMatch = s.match(/ANGLE Metal Renderer:\s*([^,)]+)/i);
    if (metalMatch) return metalMatch[1].trim();
    const appleMatch = s.match(/Apple\s+(?:M\d+(?:\s+(?:Pro|Max|Ultra))?|A\d+(?:\s+Pro)?|GPU)/i);
    if (appleMatch) return appleMatch[0].trim();
    return s.slice(0, 80);
  } catch (_) {
    return "";
  }
}

async function detectClientDevice() {
  if (_detectedDevicePromise) return _detectedDevicePromise;
  _detectedDevicePromise = (async () => {
    const ua = navigator.userAgent || "";
    const plat = navigator.platform || "";
    const touchPts = Number(navigator.maxTouchPoints || 0);

    let deviceType = "Desktop";
    let os = "";
    let arch = "";
    let modelHint = "";

    if (/iPhone/i.test(ua)) {
      deviceType = "iPhone";
      const m = ua.match(/OS\s+(\d+[_\.]\d+(?:[_\.]\d+)?)/i);
      os = m ? `iOS ${m[1].replace(/_/g, ".")}` : "iOS";
      arch = "ARM64";
    } else if (/iPad/i.test(ua) || (plat === "MacIntel" && touchPts > 1)) {
      deviceType = "iPad";
      const m = ua.match(/OS\s+(\d+[_\.]\d+(?:[_\.]\d+)?)/i);
      os = m ? `iPadOS ${m[1].replace(/_/g, ".")}` : "iPadOS";
      arch = "ARM64";
    } else if (/Macintosh|Mac OS X/i.test(ua) || /Mac/i.test(plat)) {
      deviceType = "Mac";
      const m = ua.match(/Mac OS X\s+(\d+[_\.]\d+(?:[_\.]\d+)?)/i);
      os = m ? `macOS ${m[1].replace(/_/g, ".")}` : "macOS";
    } else if (/Android/i.test(ua)) {
      deviceType = "Android";
      os = "Android";
    } else if (/Windows/i.test(ua)) {
      deviceType = "Windows";
      os = "Windows";
    } else if (/Linux/i.test(ua)) {
      deviceType = "Linux";
      os = "Linux";
    }

    if (navigator.userAgentData && typeof navigator.userAgentData.getHighEntropyValues === "function") {
      try {
        const hi = await navigator.userAgentData.getHighEntropyValues([
          "architecture",
          "model",
          "platform",
          "platformVersion",
        ]);
        if (hi.architecture) {
          arch = hi.architecture === "arm" ? "Apple Silicon / ARM64" : hi.architecture;
        }
        if (hi.model) modelHint = String(hi.model).trim();
        if (deviceType === "Mac" && hi.platformVersion) {
          const major = parseInt(String(hi.platformVersion).split(".")[0], 10);
          if (major >= 10) os = `macOS ${hi.platformVersion}`;
        }
      } catch (_) {}
    }

    const gpu = _detectWebGLRenderer();
    if (deviceType === "Mac" && !arch && /Apple\s+(M\d|GPU)/i.test(gpu)) {
      arch = "Apple Silicon (ARM64)";
    }
    const cores = navigator.hardwareConcurrency ? String(navigator.hardwareConcurrency) : "";
    const memGb = navigator.deviceMemory
      ? (navigator.deviceMemory >= 8 ? ">=8 GB" : `${navigator.deviceMemory} GB`)
      : "";
    const dpr = window.devicePixelRatio ? Math.round(window.devicePixelRatio * 10) / 10 : 1;
    const screenStr = window.screen ? `${window.screen.width}x${window.screen.height} @${dpr}x` : "";

    const labelParts = [modelHint || deviceType];
    if (gpu) labelParts.push(gpu);
    else if (arch) labelParts.push(arch);
    if (cores) labelParts.push(`${cores} cores`);
    if (memGb) labelParts.push(`${memGb} RAM`);
    else if (deviceType === "iPhone" || deviceType === "iPad") labelParts.push(screenStr);

    return {
      device_type: deviceType,
      os,
      arch,
      gpu,
      cpu_cores: cores,
      memory_gb: memGb,
      screen: screenStr,
      label: labelParts.filter(Boolean).join(" · "),
    };
  })();
  return _detectedDevicePromise;
}

async function getTargetDeviceInfo() {
  const detected = await detectClientDevice();
  let custom = "";
  try {
    custom = (localStorage.getItem("nx_device_override") || "").trim();
  } catch (_) {}
  return custom ? { ...detected, custom_label: custom } : detected;
}

const AI_STATUS_META = {
  playable: { cls: "pill-status-playable", icon: () => ICO.statusPlayable, label: "Playable" },
  ingame: { cls: "pill-status-ingame", icon: () => ICO.statusIngame, label: "In-Game" },
  bootable: { cls: "pill-status-bootable", icon: () => ICO.statusBootable, label: "Bootable" },
  unplayable: { cls: "pill-status-unplayable", icon: () => ICO.statusUnplayable, label: "Not Playable" },
  unknown: { cls: "pill-status-unknown", icon: () => ICO.statusUnknown, label: "Unknown" },
};

function renderAiStatusBadge(res) {
  if (!res || !res.status) return "";
  const code = String(res.status).toLowerCase();
  const meta = AI_STATUS_META[code] || AI_STATUS_META.unknown;
  const label = res.status_label || meta.label;
  const tip = res.status_reason ? `${label}: ${res.status_reason}` : "AI-assessed playability status";
  return `<span class="pill pill-status ${meta.cls}" title="${esc(tip)}">${meta.icon()}<span>${esc(label)}</span></span>`;
}

function renderAiBoxInner(tid, res) {
  const filesList = (res.files_analyzed || []).length
    ? `<div class="game-ai-files">Analyzed: ${esc(res.files_analyzed.join(", "))}</div>`
    : "";
  const devPill = res.device_label
    ? `<span class="pill pill-cat" title="Tailored for your device">${esc(res.device_label)}</span>`
    : "";
  const statusBadge = renderAiStatusBadge(res);
  const statusCode = String(res.status || "unknown").toLowerCase();
  const statusMeta = AI_STATUS_META[statusCode] || AI_STATUS_META.unknown;
  const verdictHtml = res.status_reason
    ? `<div class="game-ai-verdict game-ai-verdict-${esc(statusCode)}"><strong>${esc(res.status_label || statusMeta.label)}:</strong> ${esc(res.status_reason)}</div>`
    : "";
  return `
    <div class="game-ai-header">
      <span class="game-ai-title">${ICO.spark}<span>AI Analysis</span>${statusBadge}</span>
      <div class="game-ai-meta">
        ${devPill}
        <span class="pill pill-cat">${esc(res.model || state.ai.model || "AI")}</span>
        <button type="button" class="btn-link" data-ai-refresh="${esc(tid)}">${ICO.refresh}<span>Regenerate</span></button>
        <button type="button" class="btn-link" data-ai-close="1">${ICO.x}<span>Hide</span></button>
      </div>
    </div>
    ${verdictHtml}
    <div class="ai-md">${renderAiMarkdown(res.summary)}</div>
    ${filesList}
  `;
}

function renderCachedAiBox(tid) {
  const up = (tid || "").toUpperCase();
  const cached = gameAiCache.get(up);
  if (cached) {
    return `<div class="game-ai-box" data-ai-box="${esc(up)}">${renderAiBoxInner(up, cached)}</div>`;
  }
  return `<div class="game-ai-box hidden" data-ai-box="${esc(up)}"></div>`;
}

async function runGameAiSummary(tid, box, force = false) {
  const up = tid.toUpperCase();
  box.classList.remove("hidden");
  const deviceInfo = await getTargetDeviceInfo();
  const devShort = deviceInfo.custom_label || deviceInfo.label || "your device";
  box.innerHTML = `
    <div class="game-ai-header">
      <span class="game-ai-title">${ICO.spark}<span>Analyzing dm/games/${esc(up)} for ${esc(devShort)}…</span></span>
    </div>
    <div class="skel-lines"><span class="skel skel-title"></span><span class="skel skel-line"></span><span class="skel skel-line skel-line-short"></span></div>
  `;
  try {
    const res = await apiPost(`/api/game-ai-summary/${encodeURIComponent(up)}`, {
      force,
      device_info: deviceInfo,
    });
    if (!res.ok) {
      if (res.code === "AI_NOT_CONFIGURED") {
        box.classList.add("hidden");
        openSettingsModal("ai");
        return;
      }
      box.innerHTML = `
        <div class="game-ai-header">
          <span class="game-ai-title">${ICO.spark}<span>AI Analysis</span></span>
          <button type="button" class="btn-link" data-ai-close="1">${ICO.x}<span>Hide</span></button>
        </div>
        <div class="muted">${esc(res.error || "Could not generate AI summary.")}</div>
      `;
      return;
    }
    gameAiCache.set(up, res);
    box.innerHTML = renderAiBoxInner(up, res);
    document.querySelectorAll(`[data-ai-status-slot="${up}"]`).forEach((slot) => {
      slot.innerHTML = renderAiStatusBadge(res);
    });
  } catch (err) {
    box.innerHTML = `
      <div class="game-ai-header">
        <span class="game-ai-title">${ICO.spark}<span>AI Analysis</span></span>
        <button type="button" class="btn-link" data-ai-close="1">${ICO.x}<span>Hide</span></button>
      </div>
      <div class="muted">AI request failed: ${esc(err.message)}</div>
    `;
  }
}

function openSettingsModal(focusSection = "") {
  const s = state.settings || {};
  const tg = state.telegram || {};
  const ai = state.ai || {};
  const isAdmin = state.auth.role === "admin";

  $("encBadgeText").textContent = `${s.encryption || "AES-256-GCM"} Encrypted Secrets`;

  const prov = AI_PRESETS[ai.provider] ? ai.provider : "openrouter";
  const preset = AI_PRESETS[prov];
  $("setAiProvider").value = prov;
  $("aiPresetBadge").textContent = preset.badge;
  $("setAiModel").value = ai.model || preset.model;
  $("setAiEndpoint").value = ai.endpoint || preset.endpoint;
  $("setAiKey").value = "";
  $("setAiKey").placeholder = ai.has_key
    ? `Saved (${ai.key_hint || "encrypted"}) — leave blank to keep`
    : preset.keyPlaceholder;
  let savedDevice = "";
  try { savedDevice = localStorage.getItem("nx_device_override") || ""; } catch (_) {}
  $("setAiDevice").value = savedDevice;
  detectClientDevice().then((d) => {
    $("setAiDevice").placeholder = d.label ? `Auto: ${d.label}` : "Auto-detected Mac / iPhone";
  });
  $("testAiStatus").textContent = focusSection === "ai" && !ai.configured
    ? "Add your API key and click Save to enable AI summaries."
    : "";

  $("setTgEnabled").checked = Boolean(tg.enabled);
  const tgMode = TG_MODE_HINTS[tg.mode] ? tg.mode : "priority";
  $("setTgMode").value = tgMode;
  updateTgModeHint(tgMode);
  syncCustomSelects($("settingsModal"));
  $("setTgToken").value = "";
  $("setTgToken").placeholder = tg.has_token
    ? "Saved (encrypted) — leave blank to keep"
    : "123456:ABC-DEF... (from @BotFather)";
  $("setTgChat").value = "";
  $("setTgChat").placeholder = tg.has_chat_id
    ? `Saved (${tg.chat_hint || "encrypted"}) — leave blank to keep`
    : "e.g. 123456789 or -100...";
  $("testTgStatus").textContent = "";

  $("adminRepoSection").classList.toggle("hidden", !isAdmin);
  $("refreshGamesBtn").classList.toggle("hidden", !isAdmin);
  $("backfill7dBtn").classList.toggle("hidden", !isAdmin);
  if (isAdmin) {
    $("setRepo").value = s.repo || "seedds/nxnative";
    $("setBranch").value = s.branch || "main";
    $("setToken").value = "";
    $("setToken").placeholder = s.has_token
      ? "Saved (encrypted) — leave blank to keep"
      : "ghp_... (unlocks 5,000 req/hr)";
    $("setPoll").value = s.poll_minutes || "10";
  }

  $("settingsModal").classList.remove("hidden");
  if (focusSection === "ai") {
    $("setAiKey").focus();
  }
}

function renderGameGroupCard(grp) {
  const tracked = isGameTracked(grp.name, grp.title_id);
  const totalUpdates = grp.commits.length;
  const visibleLimit = getEffectiveViewMode() === "grid" ? 1 : GAME_CARD_VISIBLE_UPDATES;
  const visible = grp.commits.slice(0, visibleLimit);
  const extra = grp.commits.slice(visibleLimit, 25);
  const extraCount = extra.length;
  const hasTid = /^[0-9A-Fa-f]{16}$/.test(grp.title_id || "");
  const tidUp = hasTid ? grp.title_id.toUpperCase() : "";
  const repoSlug = (state.settings.repo || "seedds/nxnative").replace(/^\/+|\/+$/g, "");
  const branchName = encodeURIComponent(state.settings.branch || "main");
  const gameRepoUrl = hasTid
    ? `https://github.com/${repoSlug}/tree/${branchName}/dm/games/${tidUp}`
    : "";

  const bodyHtml = totalUpdates
    ? `<ul class="game-update-list">
         ${visible.map(renderGameUpdateRow).join("")}
       </ul>
       ${
         extraCount > 0
           ? `<ul class="game-update-list game-update-extra hidden">
                ${extra.map(renderGameUpdateRow).join("")}
              </ul>`
           : ""
       }`
    : `<div class="muted">No updates in the recent feed — click <strong>All-time history</strong> to load past commits from GitHub.</div>`;

  const moreUpdatesBtn = extraCount > 0
    ? `<button type="button" class="btn btn-sm btn-soft game-more-btn" data-toggle-game-more="${extraCount}" title="Show ${extraCount} more update${extraCount === 1 ? "" : "s"}">${ICO.chevDown}<span>+${extraCount} more</span></button>`
    : "";

  const platTheme = grp.platform === "Switch 2" ? "sw2" : "sw1";
  const grpKey = (grp.title_id || grp.name).toUpperCase();
  return `
    <section class="game-group-card" data-game-tid="${esc(grp.title_id)}" data-card-game-key="${esc(grpKey)}" data-card-platform="${platTheme}">
      ${renderCardJoyconsHtml(platTheme)}
      <span class="card-hover-loader" aria-hidden="true"></span>
      <div class="game-group-header">
        <div class="game-group-title">
          ${gameIconImg(grp.name, grp.title_id, "game-ico-lg")}
          <h3 title="${esc(grp.name)}">${esc(grp.name)}</h3>
          <span class="pill ${grp.platform === "Switch 2" ? "pill-switch2" : "pill-switch1"}">${esc(grp.platform)}</span>
          ${hasTid ? `<span class="ai-status-slot" data-ai-status-slot="${esc(tidUp)}">${renderAiStatusBadge(gameAiCache.get(tidUp))}</span>` : ""}
          ${grp.isNewGame ? `<span class="pill pill-new-game">${ICO.newGame}<span>New Game</span></span>` : ""}
          ${grp.hasUnread ? `<span class="pill pill-new">NEW</span>` : ""}
          <span class="pill pill-cat">${totalUpdates} recent</span>
        </div>
        <div class="game-group-actions">
          <button type="button" class="btn btn-sm btn-ghost deep-dive-cue" data-deep-dive-game="${esc(grpKey)}" title="Open deep dive"><span>Deep dive</span>${ICO.chevRight}</button>
          ${
            hasTid
              ? `<button type="button" class="btn btn-sm btn-soft" data-ai-summary="${esc(grp.title_id)}" title="Analyze dm/games/${esc(grp.title_id.toUpperCase())} with your BYOK AI">${ICO.spark}<span>AI Summary</span></button>`
              : ""
          }
          ${
            hasTid
              ? `<a class="btn btn-sm btn-ghost" href="${esc(safeHttpsUrl(gameRepoUrl))}" target="_blank" rel="noopener noreferrer" title="Open ${esc(grp.title_id.toUpperCase())} folder on GitHub"><span>GitHub</span>${ICO.ext}</a>`
              : ""
          }
          ${
            hasTid
              ? `<button type="button" class="btn btn-sm btn-ghost" data-load-history="${esc(grp.title_id)}">All-time history</button>`
              : ""
          }
          <button
            class="btn btn-sm ${tracked ? "btn-ghost" : "btn-soft"}"
            data-quick-track="${esc(grp.name)}"
            data-quick-tid="${esc(grp.title_id)}"
          >
            ${tracked ? `${ICO.check}<span>Tracking</span>` : `${ICO.plus}<span>Track Game</span>`}
          </button>
          ${moreUpdatesBtn}
          <button
            type="button"
            class="btn btn-sm btn-ghost"
            data-toggle-game-card="1"
            title="Collapse or expand this game"
          >${ICO.chevDown}<span>Collapse</span></button>
        </div>
      </div>
      ${hasTid ? renderCachedAiBox(grp.title_id) : ""}
      <div class="game-group-body">
        ${bodyHtml}
      </div>
    </section>
  `;
}

function renderByGameView(container) {
  const q = state.search.trim().toLowerCase();
  const sg = state.selectedGame.trim().toLowerCase();
  const isAllScope = state.gamesScope === "all";
  const hasStrictCommitFilter = Boolean(
    state.unreadOnly || state.newGameOnly || state.shaderOnly || state.categoryFilter !== "All"
  );
  const hasCommitOnlyFilter = Boolean(
    hasStrictCommitFilter || (state.dateFilter !== "all" && state.dateFilter !== "24h")
  );
  const byGame = new Map();

  for (const c of state.commits) {
    if (state.unreadOnly && c.is_read) continue;
    if (state.newGameOnly && !c.has_new_game) continue;
    if (state.shaderOnly && !c.shader_chain_changed) continue;
    if (state.categoryFilter !== "All" && c.category !== state.categoryFilter) continue;
    if (!matchesDateFilter(c.date)) continue;
    for (const g of c.affected_games || []) {
      if (state.newGameOnly && !g.is_new) continue;
      const plat = g.platform || "Switch";
      if (state.platformFilter !== "All" && plat !== state.platformFilter) continue;
      const key = (g.title_id || g.name).toUpperCase();
      if (!byGame.has(key)) {
        byGame.set(key, {
          name: g.name,
          title_id: g.title_id || "",
          platform: plat,
          commits: [],
          seenShas: new Set(),
          hasUnread: false,
          isNewGame: false,
        });
      }
      const entry = byGame.get(key);
      if (g.is_new) entry.isNewGame = true;
      if (!entry.seenShas.has(c.sha)) {
        entry.seenShas.add(c.sha);
        entry.commits.push(c);
        if (!c.is_read) entry.hasUnread = true;
      }
    }
  }

  // Include games from the full registry when browsing All Games or searching
  const includeFullCatalog = isAllScope ? !hasStrictCommitFilter : Boolean((q || sg) && !hasCommitOnlyFilter);
  if (includeFullCatalog) {
    if (isAllScope && !state.knownGames.length && gamesRegistryPromise) {
      syncTopPager(1, 1, 0, 0, 0, "");
      container.innerHTML = renderFeedSkeleton(4);
      return;
    }
    const term = q || sg;
    for (const g of state.knownGames) {
      const plat = g.platform || "Switch";
      if (state.platformFilter !== "All" && plat !== state.platformFilter) continue;
      const key = (g.title_id || g.name).toUpperCase();
      if (byGame.has(key)) continue;
      if (term) {
        const hay = `${g.name} ${g.title_id || ""}`.toLowerCase();
        if (!hay.includes(term)) continue;
      }
      byGame.set(key, {
        name: g.name,
        title_id: g.title_id || "",
        platform: plat,
        commits: [],
        seenShas: new Set(),
        hasUnread: false,
      });
    }
  }

  let groups = [...byGame.values()];
  if (sg) {
    groups = groups.filter((g) => `${g.name} ${g.title_id}`.toLowerCase().includes(sg));
  }
  if (q) {
    groups = groups.filter((g) => `${g.name} ${g.title_id}`.toLowerCase().includes(q));
  }

  groups.sort((a, b) => {
    const aTracked = isGameTracked(a.name, a.title_id) ? 0 : 1;
    const bTracked = isGameTracked(b.name, b.title_id) ? 0 : 1;
    if (aTracked !== bTracked) return aTracked - bTracked;
    const aHas = a.commits.length > 0 ? 0 : 1;
    const bHas = b.commits.length > 0 ? 0 : 1;
    if (aHas !== bHas) return aHas - bHas;
    if (a.hasUnread !== b.hasUnread) return a.hasUnread ? -1 : 1;
    const aNamed = a.name.startsWith("Title ") ? 1 : 0;
    const bNamed = b.name.startsWith("Title ") ? 1 : 0;
    if (aNamed !== bNamed) return aNamed - bNamed;
    if (b.commits.length !== a.commits.length) return b.commits.length - a.commits.length;
    return a.name.localeCompare(b.name);
  });

  if (!groups.length) {
    syncTopPager(1, 1, 0, 0, 0, "");
    container.innerHTML = `<div class="empty-card">No matching games found.</div>`;
    return;
  }

  gameGroupMap = new Map(groups.map((g) => [(g.title_id || g.name).toUpperCase(), g]));
  renderPaginatedList(container, "games", groups);
}

function renderFeedView(container, commits) {
  renderPaginatedList(container, "feed", commits);
}

function sortAffectedGames(games) {
  return [...(games || [])].sort((a, b) => {
    const aTracked = isGameTracked(a.name, a.title_id) ? 0 : 1;
    const bTracked = isGameTracked(b.name, b.title_id) ? 0 : 1;
    if (aTracked !== bTracked) return aTracked - bTracked;
    const aNamed = a.name.startsWith("Title ") ? 1 : 0;
    const bNamed = b.name.startsWith("Title ") ? 1 : 0;
    if (aNamed !== bNamed) return aNamed - bNamed;
    const aSw2 = a.platform === "Switch 2" ? 0 : 1;
    const bSw2 = b.platform === "Switch 2" ? 0 : 1;
    if (aSw2 !== bSw2) return aSw2 - bSw2;
    return a.name.localeCompare(b.name);
  });
}

function getVisibleGamePillsLimit() {
  return getEffectiveViewMode() === "grid" || isMobileViewport() ? 1 : MAX_VISIBLE_GAME_PILLS;
}

function renderGamePill(g) {
  const fullLabel = `${g.name}${g.platform === "Switch 2" ? " · Switch 2" : ""}`;
  return `<button class="pill ${g.platform === "Switch 2" ? "pill-switch2" : "pill-switch1"}" data-filter-game="${esc(
    g.name
  )}" title="${esc(fullLabel)}">${gameIconImg(g.name, g.title_id, "game-ico-xs")}<span>${esc(fullLabel)}</span></button>`;
}

function renderExtraGamesList(sha, query = "", limit = EXTRA_GAMES_CHUNK) {
  const c = commitMap.get(sha);
  const box = $(`extra-games-${sha}`);
  if (!c || !box) return;
  const listEl = box.querySelector(".extra-games-list");
  if (!listEl) return;

  const hiddenGames = sortAffectedGames(c.affected_games || []).slice(getVisibleGamePillsLimit());
  const q = query.trim().toLowerCase();
  const filtered = q
    ? hiddenGames.filter(
        (g) => g.name.toLowerCase().includes(q) || (g.title_id || "").toLowerCase().includes(q)
      )
    : hiddenGames;

  const shown = filtered.slice(0, limit);
  const moreLeft = filtered.length - shown.length;

  listEl.innerHTML =
    shown.map(renderGamePill).join("") +
    (moreLeft > 0
      ? `<button type="button" class="pill pill-more" data-extra-more="${esc(sha)}" data-next-limit="${
          limit + EXTRA_GAMES_CHUNK
        }">Show ${Math.min(EXTRA_GAMES_CHUNK, moreLeft)} more (${moreLeft} left)</button>`
      : "") +
    (!shown.length ? `<span class="muted">No matching games in this commit.</span>` : "");
}

function toggleExtraGames(sha, btn) {
  const box = $(`extra-games-${sha}`);
  const c = commitMap.get(sha);
  if (!box || !c) return;

  const isGrid = getEffectiveViewMode() === "grid";
  const hiddenCount = Math.max(0, (c.affected_games || []).length - getVisibleGamePillsLimit());
  const willOpen = box.classList.contains("hidden");
  box.classList.toggle("hidden");

  if (willOpen) {
    if (!box.dataset.loaded) {
      box.dataset.loaded = "1";
      box.innerHTML = `
        ${
          hiddenCount > 15
            ? `<input type="search" class="extra-games-filter" placeholder="Filter ${hiddenCount} more games…" data-extra-filter="${esc(
                sha
              )}" />`
            : ""
        }
        <div class="extra-games-list"></div>
      `;
      renderExtraGamesList(sha, "", EXTRA_GAMES_CHUNK);
    }
    btn.textContent = isGrid ? "Hide" : `Hide ${hiddenCount} games`;
  } else {
    btn.textContent = isGrid
      ? `+${hiddenCount}`
      : `+${hiddenCount} more game${hiddenCount === 1 ? "" : "s"}`;
  }
}

const JOYCON_SVG = {
  sw1L: '<svg viewBox="0 0 28 112" fill="none" aria-hidden="true"><path d="M15 2H26V110H15C7.2 110 2 104.2 2 96.5V15.5C2 7.8 7.2 2 15 2Z" fill="#0AB9E6" stroke="#0684A8" stroke-width="1.4"/><rect x="23.5" y="4" width="3" height="104" rx="1" fill="#181C24"/><rect x="24.4" y="16" width="1.2" height="80" rx="0.6" fill="#455064"/><rect x="15.5" y="13" width="5.5" height="2" rx="1" fill="#122430"/><circle cx="13.5" cy="33" r="6.4" fill="#1C2029" stroke="#0A7B9B" stroke-width="1.2"/><circle cx="13.5" cy="33" r="3.8" fill="#2B3240"/><circle cx="13.5" cy="55" r="2.4" fill="#1C2029"/><circle cx="13.5" cy="67" r="2.4" fill="#1C2029"/><circle cx="7.5" cy="61" r="2.4" fill="#1C2029"/><circle cx="19.5" cy="61" r="2.4" fill="#1C2029"/><rect x="14.5" y="78" width="5.2" height="5.2" rx="1.2" fill="#1C2029"/><circle cx="17.1" cy="80.6" r="1.3" fill="#3B4354"/></svg>',
  sw1R: '<svg viewBox="0 0 28 112" fill="none" aria-hidden="true"><path d="M2 2H13C20.8 2 26 7.8 26 15.5V96.5C26 104.2 20.8 110 13 110H2V2Z" fill="#FF3C28" stroke="#C92616" stroke-width="1.4"/><rect x="1.5" y="4" width="3" height="104" rx="1" fill="#181C24"/><rect x="2.4" y="16" width="1.2" height="80" rx="0.6" fill="#455064"/><path d="M7 14H12.5M9.75 11.25V16.75" stroke="#2D1210" stroke-width="1.9" stroke-linecap="round"/><circle cx="14.5" cy="28" r="2.4" fill="#1C2029"/><circle cx="14.5" cy="40" r="2.4" fill="#1C2029"/><circle cx="8.5" cy="34" r="2.4" fill="#1C2029"/><circle cx="20.5" cy="34" r="2.4" fill="#1C2029"/><circle cx="14.5" cy="61" r="6.4" fill="#1C2029" stroke="#A62012" stroke-width="1.2"/><circle cx="14.5" cy="61" r="3.8" fill="#2B3240"/><circle cx="10.8" cy="80.5" r="3.1" fill="#1C2029" stroke="#942014" stroke-width="1"/><circle cx="10.8" cy="80.5" r="1.4" fill="#495264"/></svg>',
  sw2L: '<svg viewBox="0 0 28 112" fill="none" aria-hidden="true"><path d="M15 2H26V110H15C7.2 110 2 104.2 2 96.5V15.5C2 7.8 7.2 2 15 2Z" fill="#202530" stroke="#3A4356" stroke-width="1.3"/><rect x="22.8" y="6" width="3.6" height="100" rx="1.4" fill="#00D2FF"/><rect x="23.8" y="22" width="1.6" height="12" rx="0.8" fill="#0C1824"/><rect x="23.8" y="78" width="1.6" height="12" rx="0.8" fill="#0C1824"/><rect x="14.5" y="13" width="5.5" height="2" rx="1" fill="#7D889E"/><circle cx="12.5" cy="33" r="7" fill="#00D2FF"/><circle cx="12.5" cy="33" r="5.4" fill="#131720"/><circle cx="12.5" cy="33" r="3.1" fill="#262D3B"/><circle cx="12.5" cy="55" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><circle cx="12.5" cy="67" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><circle cx="6.7" cy="61" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><circle cx="18.3" cy="61" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><rect x="13.5" y="78" width="5" height="5" rx="1.2" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/></svg>',
  sw2R: '<svg viewBox="0 0 28 112" fill="none" aria-hidden="true"><path d="M2 2H13C20.8 2 26 7.8 26 15.5V96.5C26 104.2 20.8 110 13 110H2V2Z" fill="#202530" stroke="#3A4356" stroke-width="1.3"/><rect x="1.6" y="6" width="3.6" height="100" rx="1.4" fill="#FF4D6D"/><rect x="2.6" y="22" width="1.6" height="12" rx="0.8" fill="#240C12"/><rect x="2.6" y="78" width="1.6" height="12" rx="0.8" fill="#240C12"/><path d="M8 14H13.5M10.75 11.25V16.75" stroke="#7D889E" stroke-width="1.8" stroke-linecap="round"/><circle cx="15.5" cy="28" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><circle cx="15.5" cy="40" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><circle cx="9.7" cy="34" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><circle cx="21.3" cy="34" r="2.3" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><circle cx="15.5" cy="61" r="7" fill="#FF4D6D"/><circle cx="15.5" cy="61" r="5.4" fill="#131720"/><circle cx="15.5" cy="61" r="3.1" fill="#262D3B"/><circle cx="11.8" cy="78.5" r="2.9" fill="#10131B" stroke="#3A4356" stroke-width="0.9"/><rect x="9.3" y="85.5" width="5" height="5" rx="1.2" fill="#10131B" stroke="#525D73" stroke-width="0.9"/></svg>',
};

const DETAIL_JOYCON_SVG = {
  sw1L: '<svg viewBox="0 0 88 260" preserveAspectRatio="xMidYMid meet" fill="none" aria-hidden="true"><rect x="50" y="20" width="17" height="5" rx="2.5" fill="#122430"/><circle cx="42" cy="74" r="20" fill="#181C24" stroke="#0A7B9B" stroke-width="3"/><circle cx="42" cy="74" r="13" fill="#252C3A"/><circle cx="42" cy="74" r="8" fill="#1C212C"/><circle cx="42" cy="132" r="7.5" fill="#181C24"/><circle cx="42" cy="168" r="7.5" fill="#181C24"/><circle cx="24" cy="150" r="7.5" fill="#181C24"/><circle cx="60" cy="150" r="7.5" fill="#181C24"/><rect x="47" y="198" width="15" height="15" rx="3" fill="#181C24"/><circle cx="54.5" cy="205.5" r="3.8" fill="#3B4354"/></svg>',
  sw1R: '<svg viewBox="0 0 88 260" preserveAspectRatio="xMidYMid meet" fill="none" aria-hidden="true"><path d="M21 22.5H38M29.5 14V31" stroke="#2D1210" stroke-width="4.8" stroke-linecap="round"/><circle cx="46" cy="58" r="7.5" fill="#181C24"/><circle cx="46" cy="94" r="7.5" fill="#181C24"/><circle cx="28" cy="76" r="7.5" fill="#181C24"/><circle cx="64" cy="76" r="7.5" fill="#181C24"/><circle cx="46" cy="148" r="20" fill="#181C24" stroke="#A62012" stroke-width="3"/><circle cx="46" cy="148" r="13" fill="#252C3A"/><circle cx="46" cy="148" r="8" fill="#1C212C"/><circle cx="33" cy="204" r="9" fill="#181C24" stroke="#942014" stroke-width="2.4"/><circle cx="33" cy="204" r="4.2" fill="#495264"/></svg>',
  sw2L: '<svg viewBox="0 0 88 260" preserveAspectRatio="xMidYMid meet" fill="none" aria-hidden="true"><rect x="48" y="20" width="17" height="4.8" rx="2.4" fill="#7D889E"/><circle cx="41" cy="74" r="22" fill="#00D2FF" opacity="0.92"/><circle cx="41" cy="74" r="17.5" fill="#131720"/><circle cx="41" cy="74" r="11" fill="#232A38"/><circle cx="41" cy="134" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="41" cy="170" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="23" cy="152" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="59" cy="152" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><rect x="46" y="200" width="15" height="15" rx="3" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="53.5" cy="207.5" r="3.4" fill="#3A4356"/></svg>',
  sw2R: '<svg viewBox="0 0 88 260" preserveAspectRatio="xMidYMid meet" fill="none" aria-hidden="true"><path d="M22 22.5H39M30.5 14V31" stroke="#7D889E" stroke-width="4.5" stroke-linecap="round"/><circle cx="47" cy="58" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="47" cy="94" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="29" cy="76" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="65" cy="76" r="7.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="47" cy="146" r="22" fill="#FF4D6D" opacity="0.92"/><circle cx="47" cy="146" r="17.5" fill="#131720"/><circle cx="47" cy="146" r="11" fill="#232A38"/><circle cx="34" cy="196" r="8.5" fill="#10131B" stroke="#3A4356" stroke-width="2"/><circle cx="34" cy="196" r="3.5" fill="#495264"/><rect x="26.5" y="216" width="15" height="15" rx="3.2" fill="#10131B" stroke="#525D73" stroke-width="2"/></svg>',
};

function getJoyconPair(platTheme) {
  if (platTheme === "sw1") return { left: JOYCON_SVG.sw1L, right: JOYCON_SVG.sw1R };
  if (platTheme === "sw2" || platTheme === "dual") return { left: JOYCON_SVG.sw2L, right: JOYCON_SVG.sw2R };
  return null;
}

function getDetailJoyconPair(platTheme) {
  if (platTheme === "sw1") return { left: DETAIL_JOYCON_SVG.sw1L, right: DETAIL_JOYCON_SVG.sw1R };
  if (platTheme === "sw2" || platTheme === "dual") return { left: DETAIL_JOYCON_SVG.sw2L, right: DETAIL_JOYCON_SVG.sw2R };
  return null;
}

function renderCardJoyconsHtml(platTheme) {
  const pair = getDetailJoyconPair(platTheme);
  if (!pair) return "";
  return `<span class="card-joycon card-joycon-l" aria-hidden="true">${pair.left}</span><span class="card-joycon card-joycon-r" aria-hidden="true">${pair.right}</span>`;
}

function getCommitPlatformTheme(c) {
  const games = (c && c.affected_games) || [];
  let sw2Count = 0;
  let sw1Count = 0;
  for (const g of games) {
    if ((g.platform || "Switch") === "Switch 2") sw2Count++;
    else sw1Count++;
  }
  if (sw2Count > 0 && sw1Count > 0) {
    if (state.platformFilter === "Switch") return "sw1";
    if (state.platformFilter === "Switch 2") return "sw2";
    return sw2Count >= sw1Count ? "sw2" : "sw1";
  }
  if (sw2Count > 0) return "sw2";
  if (sw1Count > 0) return "sw1";
  return "core";
}

function renderNewsCard(c) {
  const isGrid = getEffectiveViewMode() === "grid";
  const visibleLimit = getVisibleGamePillsLimit();
  const sortedGames = sortAffectedGames(c.affected_games || []);
  const visibleGames = sortedGames.slice(0, visibleLimit);
  const hiddenCount = Math.max(0, sortedGames.length - visibleLimit);
  const platTheme = getCommitPlatformTheme(c);

  const gamePills = visibleGames.map(renderGamePill).join("");
  const moreGamesLabel = isGrid
    ? `+${hiddenCount}`
    : `+${hiddenCount} more game${hiddenCount === 1 ? "" : "s"}`;
  const moreGamesBtn =
    hiddenCount > 0
      ? `<button type="button" class="pill pill-more" data-toggle-games="${esc(c.sha)}" title="Show ${hiddenCount} more affected game${
          hiddenCount === 1 ? "" : "s"
        }">${moreGamesLabel}</button>`
      : "";

  const metaPillsHtml = `
    ${c.shader_chain_changed ? `<span class="pill pill-shader">Rebuilds Shaders</span>` : ""}
    <span class="pill pill-cat">${esc(c.category)}</span>
  `;

  const totalFiles = typeof c.files_count === "number" ? c.files_count : (c.files ? c.files.length : 0);
  const cachedFiles = commitFilesCache.get(c.sha) || c.files;
  const filesHtml = cachedFiles
    ? renderCommitFilesHtml(cachedFiles, totalFiles)
    : `<div class="muted" data-files-slot="${esc(c.sha)}">${totalFiles ? "Loading file diff…" : "No file diff cached yet."}</div>`;

  const readBtn = state.auth.authenticated
    ? `<button class="btn-link" data-read-toggle="${esc(c.sha)}" data-is-read="${c.is_read}">
         ${c.is_read ? "Mark unread" : "Mark read"}
       </button>`
    : "";

  return `
    <article class="news-card ${c.is_read ? "" : "unread"}" data-card-sha="${esc(c.sha)}" data-card-platform="${platTheme}">
      ${renderCardJoyconsHtml(platTheme)}
      <span class="card-hover-loader" aria-hidden="true"></span>
      <div class="card-top">
        <div class="pill-row">
          ${c.is_read ? "" : `<span class="pill pill-new">NEW</span>`}
          ${c.has_new_game ? `<span class="pill pill-new-game">${ICO.newGame}<span>New Game</span></span>` : ""}
          ${gamePills || (c.is_global_impact ? `<span class="pill pill-global">All Games (Engine)</span>` : "")}
          ${moreGamesBtn}
          ${isGrid ? "" : metaPillsHtml}
        </div>
        <span class="card-time" title="${esc(c.date)}">${relativeTime(c.date)}</span>
      </div>

      ${hiddenCount > 0 ? `<div class="extra-games-box hidden" id="extra-games-${esc(c.sha)}"></div>` : ""}

      <div class="card-main-row">
        ${renderCardArtwork(sortedGames, c)}
        <div class="card-text-col">
          <h3 class="card-title" title="${esc(c.headline)}">${esc(c.headline)}</h3>
          ${renderClampedText(c.summary, "card-desc", false)}
        </div>
      </div>

      ${isGrid ? `<div class="card-meta-row">${metaPillsHtml}</div>` : ""}

      <div class="card-actions">
        <div class="card-actions-left">
          <button class="btn-link" data-toggle-tech="${esc(c.sha)}">
            Technical details (${totalFiles} file${totalFiles === 1 ? "" : "s"})
          </button>
          ${String(c.summary || "").length > 100 ? `<button type="button" class="btn-link read-more-btn hidden" data-read-more="1">Read more</button>` : ""}
        </div>
        <div class="card-actions-right">
          <button type="button" class="btn-link deep-dive-cue" data-deep-dive-sha="${esc(c.sha)}" title="Open deep dive"><span>Deep dive</span>${ICO.chevRight}</button>
          <a class="btn-link" href="${esc(safeHttpsUrl(c.html_url))}" target="_blank" rel="noopener noreferrer"><span>GitHub</span>${ICO.ext}</a>
          ${readBtn}
        </div>
      </div>

      <div class="tech-box hidden" id="tech-${esc(c.sha)}">
        <pre class="tech-commit">${esc(c.short_sha)} · ${esc(c.author)}\n${esc(c.subject)}${c.body ? "\n\n" + esc(c.body) : ""}</pre>
        ${filesHtml}
      </div>
    </article>
  `;
}

function renderCommitFilesHtml(files, totalFiles) {
  if (!files || !files.length) {
    return `<div class="muted">No file diff cached yet.</div>`;
  }
  const shown = files.slice(0, 30);
  const total = Math.max(totalFiles || 0, files.length);
  return `<ul class="tech-files">
    ${shown
      .map(
        (f) =>
          `<li><span>${esc(f.filename)}</span><span><span class="add">+${f.additions}</span> <span class="del">-${f.deletions}</span></span></li>`
      )
      .join("")}
    ${total > shown.length ? `<li class="muted">…and ${total - shown.length} more files</li>` : ""}
  </ul>`;
}

async function loadCommitFilesInto(sha, box) {
  const slot = box ? box.querySelector(`[data-files-slot="${sha}"]`) : null;
  if (!slot) return;
  if (commitFilesCache.has(sha)) {
    const c = commitMap.get(sha);
    slot.outerHTML = renderCommitFilesHtml(commitFilesCache.get(sha), c ? c.files_count : 0);
    return;
  }
  try {
    const res = await apiGet(`/api/commit/${encodeURIComponent(sha)}/files`);
    const files = res.files || [];
    commitFilesCache.set(sha, files);
    slot.outerHTML = renderCommitFilesHtml(files, res.files_count || files.length);
  } catch (_) {
    slot.textContent = "Could not load file diff.";
  }
}

function switchTab(tabName) {
  state.tab = tabName;
  state.page = 1;
  $("mainTabs").querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.tab === tabName);
  });
  if (tabName === "games" && !state.knownGames.length) {
    loadGamesRegistry();
  }
  renderAll();
}

function openMyGamesModal() {
  $("myGamesModal").classList.remove("hidden");
  renderTrackedPills();
  renderPickerResults();
  if (!state.knownGames.length) {
    loadGamesRegistry();
  }
  $("pickerInput").focus();
}

function scrollFeedToTop(smooth = true) {
  const main = $("mainContent");
  if (main && main.scrollHeight > main.clientHeight + 2) {
    main.scrollTo({ top: 0, behavior: smooth ? "smooth" : "auto" });
    return;
  }
  window.scrollTo({ top: 0, behavior: smooth ? "smooth" : "auto" });
}

function goToPage(p) {
  state.page = p;
  renderMainContent();
  scrollFeedToTop(true);
  requestAnimationFrame(refreshScrollMetrics);
}

function wireEvents() {
  const plxCovers = $("nxPlxCovers");
  if (plxCovers) {
    plxCovers.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-bg-focus-game]");
      if (!btn) return;
      const q = encodeURIComponent(btn.dataset.bgFocusGame || "");
      window.open(`https://www.nintendo.com/us/search/#q=${q}&p=1&cat=gme&sort=df`, "_blank", "noopener,noreferrer");
    });
  }

  // Single delegated handler for all cards, pills, pagination, and buttons
  $("mainContent").addEventListener("click", (e) => {
    const target = e.target.closest("button");
    if (!target) return;

    if (target.id === "emptyAddGameBtn") {
      requireLoginOrRun(openMyGamesModal);
      return;
    }
    if (target.dataset.deepDiveSha) {
      openCommitDetailModal(target.dataset.deepDiveSha);
      return;
    }
    if (target.dataset.deepDiveGame) {
      openGameDetailModal(target.dataset.deepDiveGame);
      return;
    }
    if (target.dataset.expandDate) {
      state.dateFilter = target.dataset.expandDate;
      state.page = 1;
      renderAll();
      return;
    }
    if (target.dataset.page && !target.disabled) {
      goToPage(Number(target.dataset.page));
      return;
    }
    if (target.dataset.filterGame) {
      state.selectedGame = target.dataset.filterGame;
      state.page = 1;
      renderAll();
      return;
    }
    if (target.dataset.toggleGames) {
      toggleExtraGames(target.dataset.toggleGames, target);
      return;
    }
    if (target.dataset.extraMore) {
      const sha = target.dataset.extraMore;
      const nextLimit = Number(target.dataset.nextLimit) || EXTRA_GAMES_CHUNK * 2;
      const box = $(`extra-games-${sha}`);
      const input = box ? box.querySelector(".extra-games-filter") : null;
      renderExtraGamesList(sha, input ? input.value : "", nextLimit);
      return;
    }
    if (target.dataset.toggleTech) {
      const sha = target.dataset.toggleTech;
      const box = $(`tech-${sha}`);
      if (box) {
        const opened = !box.classList.toggle("hidden");
        if (opened) loadCommitFilesInto(sha, box);
      }
      return;
    }
    if (target.dataset.readToggle) {
      requireLoginOrRun(async () => {
        const sha = target.dataset.readToggle;
        const isRead = target.dataset.isRead === "true";
        if (isRead) {
          await apiPost("/api/mark-unread", { sha });
        } else {
          await apiPost("/api/mark-read", { shas: [sha] });
        }
        loadFeed();
      });
      return;
    }
    if (target.dataset.readMore) {
      const p = getReadMoreParagraph(target);
      if (p) {
        const expanded = !p.classList.toggle("clamp-2");
        target.textContent = expanded ? "Show less" : "Read more";
      }
      return;
    }
    if (target.dataset.toggleGameCard) {
      const card = target.closest(".game-group-card");
      if (card) {
        const collapsed = card.classList.toggle("is-collapsed");
        target.innerHTML = collapsed ? `${ICO.chevRight}<span>Expand</span>` : `${ICO.chevDown}<span>Collapse</span>`;
      }
      return;
    }
    if (target.dataset.aiSummary || target.dataset.aiRefresh) {
      const tid = (target.dataset.aiSummary || target.dataset.aiRefresh).toUpperCase();
      const force = Boolean(target.dataset.aiRefresh);
      requireLoginOrRun(() => {
        if (!state.ai.configured) {
          openSettingsModal("ai");
          return;
        }
        const card = target.closest(".game-group-card");
        const box = card ? card.querySelector(`[data-ai-box="${tid}"]`) : null;
        if (!box) return;
        if (!force && !box.classList.contains("hidden") && gameAiCache.has(tid)) {
          box.classList.add("hidden");
          return;
        }
        runGameAiSummary(tid, box, force);
      });
      return;
    }
    if (target.dataset.aiClose) {
      const box = target.closest(".game-ai-box");
      if (box) box.classList.add("hidden");
      return;
    }
    if (target.dataset.loadHistory) {
      const tid = target.dataset.loadHistory;
      const card = target.closest(".game-group-card");
      const body = card ? card.querySelector(".game-group-body") : null;
      if (!body) return;
      card.classList.remove("is-collapsed");
      target.disabled = true;
      target.textContent = "Loading…";
      body.innerHTML = renderHistorySkeleton(GAME_CARD_VISIBLE_UPDATES);
      apiGet(`/api/game-history/${encodeURIComponent(tid)}`)
        .then((res) => {
          const list = res.commits || [];
          if (!list.length) {
            body.innerHTML = `<div class="muted">No commits found in GitHub history for this game.</div>`;
            target.textContent = "0 commits";
            return;
          }
          const visibleLimit = getEffectiveViewMode() === "grid" ? 1 : GAME_CARD_VISIBLE_UPDATES;
          const visible = list.slice(0, visibleLimit);
          const extra = list.slice(visibleLimit);
          body.innerHTML = `
            <ul class="game-update-list">
              ${visible.map(renderGameUpdateRow).join("")}
            </ul>
            ${
              extra.length > 0
                ? `<ul class="game-update-list game-update-extra hidden">
                     ${extra.map(renderGameUpdateRow).join("")}
                   </ul>`
                : ""
            }
          `;
          const actions = card.querySelector(".game-group-actions");
          if (actions) {
            const existingMore = actions.querySelector("[data-toggle-game-more]");
            if (extra.length > 0) {
              const moreBtn = existingMore || document.createElement("button");
              moreBtn.type = "button";
              moreBtn.className = "btn btn-sm btn-soft game-more-btn";
              moreBtn.dataset.toggleGameMore = String(extra.length);
              moreBtn.title = `Show ${extra.length} more update${extra.length === 1 ? "" : "s"}`;
              moreBtn.innerHTML = `${ICO.chevDown}<span>+${extra.length} more</span>`;
              if (!existingMore) {
                const collapseBtn = actions.querySelector("[data-toggle-game-card]");
                actions.insertBefore(moreBtn, collapseBtn || null);
              }
            } else if (existingMore) {
              existingMore.remove();
            }
          }
          target.textContent = `All-time (${list.length})`;
          syncReadMoreButtons(body);
        })
        .catch((err) => {
          body.innerHTML = `<div class="muted">Could not load history: ${esc(err.message)}</div>`;
          target.disabled = false;
          target.textContent = "All-time history";
        });
      return;
    }
    if (target.dataset.toggleGameMore) {
      const card = target.closest(".game-group-card");
      const extraList = card ? card.querySelector(".game-update-extra") : null;
      if (extraList) {
        const count = Number(target.dataset.toggleGameMore) || 0;
        if (card.classList.contains("is-collapsed")) {
          card.classList.remove("is-collapsed");
          const collapseBtn = card.querySelector("[data-toggle-game-card]");
          if (collapseBtn) collapseBtn.innerHTML = `${ICO.chevDown}<span>Collapse</span>`;
        }
        const isHidden = extraList.classList.toggle("hidden");
        target.innerHTML = isHidden
          ? `${ICO.chevDown}<span>+${count} more</span>`
          : `${ICO.chevUp}<span>Show less</span>`;
        if (!isHidden) syncReadMoreButtons(extraList);
      }
      return;
    }
    if (target.dataset.quickTrack) {
      requireLoginOrRun(async () => {
        await apiPost("/api/watchlist", {
          label: target.dataset.quickTrack,
          title_id: target.dataset.quickTid,
        });
        loadFeed();
      });
    }
  });

  $("mainContent").addEventListener("input", (e) => {
    const input = e.target.closest("[data-extra-filter]");
    if (!input) return;
    renderExtraGamesList(input.dataset.extraFilter, input.value, EXTRA_GAMES_CHUNK);
  });

  $("mainContent").addEventListener("change", (e) => {
    const sel = e.target.closest("#pageSizeSelect");
    if (!sel) return;
    state.pageSize = Number(sel.value) || 15;
    state.page = 1;
    renderMainContent();
  });
  $("authBtn").addEventListener("click", async () => {
    if (state.auth.authenticated) {
      await apiPost("/api/auth/logout", {});
      state.auth = { authenticated: false, username: "", role: "", csrf_token: "" };
      $("myGamesModal").classList.add("hidden");
      loadFeed();
    } else {
      openAuthModal("login");
    }
  });

  $("authModeTabs").querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => setAuthMode(t.dataset.mode));
  });

  $("closeAuthBtn").addEventListener("click", () => $("authModal").classList.add("hidden"));
  $("authModal").addEventListener("click", (e) => {
    if (e.target === $("authModal")) $("authModal").classList.add("hidden");
  });

  $("authForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const endpoint = state.authMode === "register" ? "/api/auth/register" : "/api/auth/login";
    const res = await apiPost(endpoint, {
      username: $("authUsername").value.trim(),
      password: $("authPassword").value,
    });
    if (!res.ok) {
      $("authError").textContent = res.error || "Authentication failed.";
      $("authError").classList.remove("hidden");
      return;
    }
    $("authModal").classList.add("hidden");
    await loadFeed();
  });

  $("syncBtn").addEventListener("click", () => {
    requireLoginOrRun(async () => {
      state.syncing = true;
      renderAll();
      await apiPost("/api/sync", {});
      scheduleNextPoll(true);
    });
  });

  $("markAllReadBtn").addEventListener("click", () => {
    requireLoginOrRun(async () => {
      await apiPost("/api/mark-read", {});
      loadFeed();
    });
  });

  $("moreFiltersBtn").addEventListener("click", () => {
    const drawer = $("moreFiltersDrawer");
    const isOpen = !drawer.classList.toggle("hidden");
    $("moreFiltersBtn").setAttribute("aria-expanded", String(isOpen));
    $("moreFiltersBtn").classList.toggle("is-open", isOpen);
  });

  $("mainTabs").querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });

  let searchTimer = null;
  $("searchInput").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.search = e.target.value;
      state.page = 1;
      renderMainContent();
    }, 150);
  });

  $("platformFilterPills").querySelectorAll("[data-plat-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.platformFilter = btn.dataset.platFilter;
      state.page = 1;
      renderAll();
    });
  });

  $("categoryFilter").addEventListener("change", (e) => {
    state.categoryFilter = e.target.value;
    state.page = 1;
    renderAll();
  });

  $("dateFilter").addEventListener("change", (e) => {
    state.dateFilter = e.target.value;
    state.page = 1;
    renderAll();
  });

  $("unreadFilterBtn").addEventListener("click", () => {
    state.unreadOnly = !state.unreadOnly;
    state.page = 1;
    renderAll();
  });

  $("newGameFilterBtn").addEventListener("click", () => {
    state.newGameOnly = !state.newGameOnly;
    state.page = 1;
    renderAll();
  });

  $("shaderFilterBtn").addEventListener("click", () => {
    state.shaderOnly = !state.shaderOnly;
    state.page = 1;
    renderAll();
  });

  $("resetFiltersBtn").addEventListener("click", () => {
    state.platformFilter = "All";
    state.categoryFilter = "All";
    state.dateFilter = "24h";
    state.unreadOnly = false;
    state.newGameOnly = false;
    state.shaderOnly = false;
    state.selectedGame = "";
    state.page = 1;
    renderAll();
  });

  const topPrevBtn = $("topPrevPageBtn");
  if (topPrevBtn) {
    topPrevBtn.addEventListener("click", () => {
      if (state.page > 1) goToPage(state.page - 1);
    });
  }
  const topNextBtn = $("topNextPageBtn");
  if (topNextBtn) {
    topNextBtn.addEventListener("click", () => {
      goToPage(state.page + 1);
    });
  }

  const viewPills = $("viewModePills");
  if (viewPills) {
    viewPills.querySelectorAll("[data-view-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = btn.dataset.viewMode === "grid" ? "grid" : "card";
        if (state.viewMode === nextMode) return;
        state.viewMode = nextMode;
        try {
          localStorage.setItem("nx_view_mode", nextMode);
        } catch (_) {}
        syncFilterControls();
        renderMainContent();
        requestAnimationFrame(refreshScrollMetrics);
      });
    });
  }

  $("clearFilterBtn").addEventListener("click", () => {
    state.selectedGame = "";
    state.page = 1;
    renderAll();
  });

  $("includeGlobalToggle").addEventListener("change", (e) => {
    state.includeGlobalInWatchlist = e.target.checked;
    state.page = 1;
    renderMainContent();
  });

  const gamesScopePills = $("gamesScopePills");
  if (gamesScopePills) {
    gamesScopePills.querySelectorAll("[data-games-scope]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.dataset.gamesScope === "all" ? "all" : "recent";
        if (state.gamesScope === next) return;
        state.gamesScope = next;
        state.page = 1;
        if (next === "all" && !state.knownGames.length) {
          loadGamesRegistry();
        }
        renderMainContent();
        requestAnimationFrame(refreshScrollMetrics);
      });
    });
  }

  $("myGamesBtn").addEventListener("click", () => {
    requireLoginOrRun(openMyGamesModal);
  });

  $("closeMyGamesBtn").addEventListener("click", () => $("myGamesModal").classList.add("hidden"));
  $("myGamesModal").addEventListener("click", (e) => {
    if (e.target === $("myGamesModal")) $("myGamesModal").classList.add("hidden");
  });
  $("pickerInput").addEventListener("input", renderPickerResults);

  $("pickerPlatformPills").querySelectorAll(".mini-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      $("pickerPlatformPills").querySelectorAll(".mini-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.pickerPlatform = pill.dataset.plat;
      renderPickerResults();
    });
  });

  // Settings Modal (BYOK AI + Telegram for all users; Repo config for admin only)
  $("settingsBtn").addEventListener("click", () => {
    requireLoginOrRun(() => openSettingsModal());
  });

  $("setAiProvider").addEventListener("change", () => {
    const p = $("setAiProvider").value;
    const preset = AI_PRESETS[p] || AI_PRESETS.custom;
    $("aiPresetBadge").textContent = preset.badge;
    if (p !== "custom") {
      $("setAiEndpoint").value = preset.endpoint;
      $("setAiModel").value = preset.model;
    }
    const ai = state.ai || {};
    $("setAiKey").placeholder = ai.has_key && p === ai.provider
      ? `Saved (${ai.key_hint || "encrypted"}) — leave blank to keep`
      : preset.keyPlaceholder;
    $("testAiStatus").textContent = "";
  });

  $("testAiBtn").addEventListener("click", async () => {
    $("testAiStatus").textContent = "Testing…";
    const keyVal = $("setAiKey").value.trim();
    const res = await apiPost("/api/ai/test", {
      provider: $("setAiProvider").value,
      endpoint: $("setAiEndpoint").value.trim(),
      model: $("setAiModel").value.trim(),
      api_key: keyVal ? keyVal : "__KEEP__",
    });
    $("testAiStatus").innerHTML = res.ok
      ? `${ICO.check} <span>${esc(res.message || "Connected")}</span>`
      : `${ICO.x} <span>${esc(res.message || res.error)}</span>`;
  });

  $("closeSettingsBtn").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("settingsModal").addEventListener("click", (e) => {
    if (e.target === $("settingsModal")) $("settingsModal").classList.add("hidden");
  });

  $("setTgMode").addEventListener("change", (e) => {
    updateTgModeHint(e.target.value);
  });

  $("testTgBtn").addEventListener("click", async () => {
    $("testTgStatus").textContent = "Sending…";
    const tgToken = $("setTgToken").value.trim();
    const tgChat = $("setTgChat").value.trim();
    const res = await apiPost("/api/telegram/test", {
      bot_token: tgToken ? tgToken : "__KEEP__",
      chat_id: tgChat ? tgChat : "__KEEP__",
    });
    $("testTgStatus").innerHTML = res.ok
      ? `${ICO.check} <span>Test alert sent</span>`
      : `${ICO.x} <span>${esc(res.message || res.error)}</span>`;
  });

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const devOverride = ($("setAiDevice").value || "").trim();
      if (devOverride) localStorage.setItem("nx_device_override", devOverride);
      else localStorage.removeItem("nx_device_override");
    } catch (_) {}
    const aiKeyVal = $("setAiKey").value.trim();
    const aiRes = await apiPost("/api/ai/settings", {
      provider: $("setAiProvider").value,
      endpoint: $("setAiEndpoint").value.trim(),
      model: $("setAiModel").value.trim(),
      api_key: aiKeyVal ? aiKeyVal : "__KEEP__",
    });
    if (!aiRes.ok) {
      $("testAiStatus").innerHTML = `${ICO.x} <span>${esc(aiRes.error || "Failed to save AI settings.")}</span>`;
      return;
    }
    gameAiCache.clear();

    const tgTokenVal = $("setTgToken").value.trim();
    const tgChatVal = $("setTgChat").value.trim();
    const tgRes = await apiPost("/api/telegram/settings", {
      enabled: $("setTgEnabled").checked,
      mode: $("setTgMode").value,
      bot_token: tgTokenVal ? tgTokenVal : "__KEEP__",
      chat_id: tgChatVal ? tgChatVal : "__KEEP__",
    });
    if (!tgRes.ok) {
      showError(tgRes.error || "Failed to save Telegram settings.");
      return;
    }

    if (state.auth.role === "admin") {
      const tokenVal = $("setToken").value.trim();
      const repoRes = await apiPost("/api/settings", {
        repo: $("setRepo").value.trim(),
        branch: $("setBranch").value.trim(),
        github_token: tokenVal ? tokenVal : "__KEEP__",
        poll_minutes: $("setPoll").value.trim(),
      });
      if (!repoRes.ok) {
        showError(repoRes.error || "Failed to save server settings.");
        return;
      }
    }

    $("settingsModal").classList.add("hidden");
    await loadFeed();
  });

  $("refreshGamesBtn").addEventListener("click", () => {
    requireLoginOrRun(async () => {
      $("settingsModal").classList.add("hidden");
      state.syncing = true;
      renderAll();
      await apiPost("/api/sync", { force_games: true });
      scheduleNextPoll(true);
    });
  });

  $("backfill7dBtn").addEventListener("click", () => {
    requireLoginOrRun(async () => {
      $("settingsModal").classList.add("hidden");
      state.syncing = true;
      renderAll();
      await apiPost("/api/backfill", { days: 7 });
      scheduleNextPoll(true);
    });
  });
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    loadFeed();
    startParallaxCoverCarousels();
    startSnowfall();
  } else {
    clearTimeout(pollTimer);
    stopParallaxCoverCarousels();
    stopSnowfall();
  }
});

let _bgCoversState = {
  finalized: false,
  s1Ids: "",
  s2Ids: "",
  activeIds: new Set(),
  timers: new Map(),
  pools: { Switch: [], "Switch 2": [] },
};

function shuffleArray(arr) {
  const out = [...arr];
  for (let i = out.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out;
}

function collectParallaxGamePool(platform) {
  const pool = [];
  const seen = new Set();
  const tryAdd = (g) => {
    if (!g) return;
    const plat = g.platform || "Switch";
    if (plat !== platform) return;
    const tid = (g.title_id || "").trim().toUpperCase();
    const name = (g.name || "").trim();
    if (!/^[0-9A-F]{16}$/.test(tid) || !name || name.startsWith("Title ")) return;
    if (seen.has(tid)) return;
    seen.add(tid);
    pool.push({ name, title_id: tid, platform: plat });
  };

  for (const c of state.commits || []) {
    for (const g of c.affected_games || []) {
      tryAdd(g);
    }
  }
  for (const g of state.knownGames || []) {
    tryAdd(g);
  }
  return pool;
}

function collectRandomParallaxGames(platform, limit = 5) {
  return shuffleArray(collectParallaxGamePool(platform)).slice(0, limit);
}

function isMobilePerfMode() {
  return Boolean(
    window.matchMedia &&
      window.matchMedia("(max-width: 768px), (hover: none) and (pointer: coarse)").matches
  );
}

function renderParallaxCoverList(games, isS2) {
  const cls = isS2 ? "nx-cover-s2" : "nx-cover-s1";
  const tag = isS2 ? "NX2" : "NX1";
  const prefix = isS2 ? "s2" : "s1";
  return games
    .map(
      (g, idx) => `
      <button type="button" class="nx-cover-card ${cls} nx-cv-slot-${idx}" data-cover-slot="${prefix}-${idx}" data-cover-tid="${esc(g.title_id)}" data-bg-focus-game="${esc(g.name)}" title="View ${esc(g.name)} on Nintendo eShop">
        <div class="nx-cover-inner">
          <div class="nx-cover-header"><span>${tag}</span><span class="nx-cover-shop-tag">eShop ↗</span></div>
          <div class="nx-cover-art-wrap">
            <img src="${gameIconUrl(g.name, g.title_id)}" alt="" loading="lazy" decoding="async" onerror="this.closest('.nx-cover-card').style.display='none'" />
          </div>
          <div class="nx-cover-label">${esc(g.name)}</div>
        </div>
      </button>`
    )
    .join("");
}

function stopParallaxCoverCarousels() {
  for (const id of _bgCoversState.timers.values()) {
    clearTimeout(id);
  }
  _bgCoversState.timers.clear();
}

function scheduleCoverSlotTick(card, platform, delayMs) {
  const slotKey = card && card.dataset ? card.dataset.coverSlot : "";
  if (!slotKey) return;
  if (_bgCoversState.timers.has(slotKey)) {
    clearTimeout(_bgCoversState.timers.get(slotKey));
  }
  const timerId = setTimeout(() => {
    _bgCoversState.timers.delete(slotKey);
    runCoverSlotSwap(card, platform);
  }, delayMs);
  _bgCoversState.timers.set(slotKey, timerId);
}

function runCoverSlotSwap(card, platform) {
  if (!card || !card.isConnected || document.visibilityState === "hidden" || isMobilePerfMode()) {
    return;
  }
  if (card.matches(":hover") || document.activeElement === card) {
    scheduleCoverSlotTick(card, platform, 2500 + Math.random() * 2000);
    return;
  }

  const pool = _bgCoversState.pools[platform] || [];
  const currentTid = card.dataset.coverTid || "";
  let candidates = pool.filter((g) => !_bgCoversState.activeIds.has(g.title_id));
  if (!candidates.length) {
    candidates = pool.filter((g) => g.title_id !== currentTid);
  }
  if (!candidates.length) {
    scheduleCoverSlotTick(card, platform, 10000);
    return;
  }

  const next = candidates[Math.floor(Math.random() * candidates.length)];
  const src = gameIconUrl(next.name, next.title_id);
  const pre = new Image();
  pre.onload = () => {
    if (!card.isConnected || document.visibilityState === "hidden" || isMobilePerfMode()) return;
    if (card.matches(":hover") || document.activeElement === card) {
      scheduleCoverSlotTick(card, platform, 2500 + Math.random() * 2000);
      return;
    }
    if (_bgCoversState.activeIds.has(next.title_id) && pool.length > 5) {
      scheduleCoverSlotTick(card, platform, 1800 + Math.random() * 1500);
      return;
    }

    const oldTid = card.dataset.coverTid || "";
    if (oldTid) _bgCoversState.activeIds.delete(oldTid);
    _bgCoversState.activeIds.add(next.title_id);

    card.dataset.coverTid = next.title_id;
    card.dataset.bgFocusGame = next.name;
    card.title = `View ${next.name} on Nintendo eShop`;
    if (card.style.display === "none") card.style.display = "";

    const wrap = card.querySelector(".nx-cover-art-wrap");
    if (wrap) {
      const oldImgs = Array.from(wrap.querySelectorAll("img"));
      const nextImg = document.createElement("img");
      nextImg.src = src;
      nextImg.alt = "";
      nextImg.decoding = "async";
      nextImg.className = "nx-cover-img-enter";
      wrap.appendChild(nextImg);

      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          nextImg.classList.remove("nx-cover-img-enter");
          oldImgs.forEach((img) => img.classList.add("nx-cover-img-exit"));
        });
      });

      setTimeout(() => {
        oldImgs.forEach((img) => {
          if (img.parentNode) img.parentNode.removeChild(img);
        });
      }, 920);
    }

    const label = card.querySelector(".nx-cover-label");
    if (label) {
      label.classList.add("is-swapping");
      setTimeout(() => {
        if (!card.isConnected) return;
        label.textContent = next.name;
        label.classList.remove("is-swapping");
      }, 240);
    }

    scheduleCoverSlotTick(card, platform, 7000 + Math.random() * 8500);
  };
  pre.onerror = () => {
    scheduleCoverSlotTick(card, platform, 3500 + Math.random() * 2500);
  };
  pre.src = src;
}

function startParallaxCoverCarousels() {
  stopParallaxCoverCarousels();
  if (isMobilePerfMode() || document.visibilityState === "hidden") return;
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduced) return;

  const s1El = $("nxCoversS1");
  const s2El = $("nxCoversS2");
  if (s1El) {
    s1El.querySelectorAll(".nx-cover-card").forEach((card, idx) => {
      const initialDelay = 2400 + idx * 1300 + Math.random() * 4200;
      scheduleCoverSlotTick(card, "Switch", initialDelay);
    });
  }
  if (s2El) {
    s2El.querySelectorAll(".nx-cover-card").forEach((card, idx) => {
      const initialDelay = 3500 + idx * 1300 + Math.random() * 4200;
      scheduleCoverSlotTick(card, "Switch 2", initialDelay);
    });
  }
}

function renderParallaxCovers() {
  if (_bgCoversState.finalized || isMobilePerfMode()) return;
  const s1El = $("nxCoversS1");
  const s2El = $("nxCoversS2");
  if (!s1El || !s2El) return;

  const hasRegistry = state.knownGames && state.knownGames.length > 0;
  if (!hasRegistry && state.loaded) {
    loadGamesRegistry();
  }

  const s1Pool = collectParallaxGamePool("Switch");
  const s2Pool = collectParallaxGamePool("Switch 2");
  _bgCoversState.pools.Switch = s1Pool;
  _bgCoversState.pools["Switch 2"] = s2Pool;

  const s1Games = shuffleArray(s1Pool).slice(0, 5);
  const s2Games = shuffleArray(s2Pool).slice(0, 5);
  if (!s1Games.length && !s2Games.length) return;

  if (hasRegistry) {
    _bgCoversState.finalized = true;
  } else if (_bgCoversState.s1Ids || _bgCoversState.s2Ids) {
    return;
  }

  _bgCoversState.s1Ids = s1Games.map((g) => g.title_id).join(",");
  _bgCoversState.s2Ids = s2Games.map((g) => g.title_id).join(",");
  _bgCoversState.activeIds = new Set([...s1Games, ...s2Games].map((g) => g.title_id));
  s1El.innerHTML = renderParallaxCoverList(s1Games, false);
  s2El.innerHTML = renderParallaxCoverList(s2Games, true);
  startParallaxCoverCarousels();
}

let _cachedDocH = 1;
function getActiveScrollTop() {
  const main = $("mainContent");
  if (main && main.scrollHeight > main.clientHeight + 2) {
    return main.scrollTop || 0;
  }
  return window.scrollY || window.pageYOffset || 0;
}

function refreshScrollMetrics() {
  const main = $("mainContent");
  if (main && main.scrollHeight > main.clientHeight + 2) {
    _cachedDocH = Math.max(1, main.scrollHeight - main.clientHeight);
  } else {
    _cachedDocH = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
  }
  const prog = $("nxScrollProgress");
  if (prog) {
    const pct = Math.max(0, Math.min(1, getActiveScrollTop() / _cachedDocH));
    prog.style.setProperty("--nx-progress", pct.toFixed(4));
  }
}

function initParallaxBg() {
  const bg = $("nxParallaxBg");
  const prog = $("nxScrollProgress");
  const main = $("mainContent");
  if (!bg && !prog) return;
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let rafId = 0;
  let targetScroll = getActiveScrollTop();
  let targetMx = 0;
  let targetMy = 0;
  let curMx = 0;
  let curMy = 0;

  refreshScrollMetrics();

  const apply = () => {
    rafId = 0;
    const pct = Math.max(0, Math.min(1, targetScroll / _cachedDocH));
    if (prog) {
      prog.style.setProperty("--nx-progress", pct.toFixed(4));
    }
    if (bg && !reduced && !isMobilePerfMode()) {
      const clamped = Math.min(targetScroll, 2200) + Math.max(0, targetScroll - 2200) * 0.14;
      const bounded = Math.min(clamped, 3000);
      curMx += (targetMx - curMx) * 0.14;
      curMy += (targetMy - curMy) * 0.14;
      bg.style.setProperty("--nx-scroll", `${bounded.toFixed(1)}px`);
      bg.style.setProperty("--nx-pct", pct.toFixed(4));
      bg.style.setProperty("--nx-mx", `${curMx.toFixed(1)}px`);
      bg.style.setProperty("--nx-my", `${curMy.toFixed(1)}px`);
      if (Math.abs(targetMx - curMx) > 0.15 || Math.abs(targetMy - curMy) > 0.15) {
        rafId = requestAnimationFrame(apply);
      }
    }
  };

  const schedule = () => {
    if (!rafId) rafId = requestAnimationFrame(apply);
  };

  const onScroll = () => {
    targetScroll = getActiveScrollTop();
    schedule();
  };

  if (main) {
    main.addEventListener("scroll", onScroll, { passive: true });
  }
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener(
    "resize",
    () => {
      refreshScrollMetrics();
      targetScroll = getActiveScrollTop();
      schedule();
    },
    { passive: true }
  );

  if (!reduced && !isMobilePerfMode() && window.matchMedia && window.matchMedia("(pointer: fine)").matches) {
    window.addEventListener(
      "pointermove",
      (e) => {
        const nx = e.clientX / Math.max(1, window.innerWidth) - 0.5;
        const ny = e.clientY / Math.max(1, window.innerHeight) - 0.5;
        targetMx = -nx * 24;
        targetMy = -ny * 18;
        schedule();
      },
      { passive: true }
    );
  }

  apply();
}

function getEffectiveTheme() {
  const explicit = document.documentElement.dataset.theme;
  if (explicit === "dark" || explicit === "light") return explicit;
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function syncThemeUi() {
  const isDark = getEffectiveTheme() === "dark";
  const btn = $("themeToggleBtn");
  if (btn) {
    btn.setAttribute("aria-pressed", String(isDark));
    const label = isDark ? "Switch to light mode" : "Switch to dark mode";
    btn.title = label;
    btn.setAttribute("aria-label", label);
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.content = isDark ? "#08090f" : "#eef1f7";
  }
}

function setTheme(mode) {
  document.documentElement.dataset.theme = mode;
  try {
    localStorage.setItem("nx_theme", mode);
  } catch (_) {}
  syncThemeUi();
}

function initThemeToggle() {
  syncThemeUi();
  const btn = $("themeToggleBtn");
  if (btn) {
    btn.addEventListener("click", () => {
      setTheme(getEffectiveTheme() === "dark" ? "light" : "dark");
    });
  }
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => {
      if (!document.documentElement.dataset.theme) syncThemeUi();
    };
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", onChange);
    }
  }
}

function initMobileChrome() {
  try {
    state.mobileChromeCollapsed = localStorage.getItem("nx_mobile_chrome_collapsed") === "1";
  } catch (_) {}
  const toggleBtn = $("mobileChromeToggleBtn");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      setMobileChromeCollapsed(!state.mobileChromeCollapsed);
    });
  }
  const pill = $("mobileCollapsedPill");
  if (pill) {
    pill.addEventListener("click", () => {
      setMobileChromeCollapsed(false);
    });
  }
  syncMobileChromeUi();
}

function initViewMode() {
  try {
    const saved = localStorage.getItem("nx_view_mode");
    if (saved === "grid" || saved === "card") {
      state.viewMode = saved;
    }
  } catch (_) {}
  if (window.matchMedia) {
    const mq = window.matchMedia("(max-width: 680px)");
    const onBreakpoint = () => {
      syncFilterControls();
      syncMobileChromeUi();
      if (state.loaded) {
        renderMainContent();
        requestAnimationFrame(refreshScrollMetrics);
      }
    };
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", onBreakpoint);
    }
  }
  syncFilterControls();
}

const _snowState = {
  enabled: true,
  rafId: 0,
  flakes: [],
  bursts: [],
  w: 0,
  h: 0,
  lastTs: 0,
};

function _makeFlake(w, h, randomY = false) {
  const depth = Math.random();
  return {
    x: Math.random() * w,
    y: randomY ? Math.random() * h : -8 - Math.random() * 24,
    r: 1.1 + depth * 2.1,
    vy: 16 + depth * 28,
    vx: -8 + Math.random() * 16,
    phase: Math.random() * Math.PI * 2,
    freq: 0.45 + Math.random() * 0.7,
    alpha: 0.25 + depth * 0.5,
  };
}

function _resizeSnowCanvas() {
  const canvas = $("nxSnowCanvas");
  if (!canvas) return;
  const w = window.innerWidth;
  const h = window.innerHeight;
  _snowState.w = w;
  _snowState.h = h;
  canvas.width = Math.max(1, Math.floor(w));
  canvas.height = Math.max(1, Math.floor(h));
  const ctx = canvas.getContext("2d");
  if (ctx) ctx.setTransform(1, 0, 0, 1, 0, 0);
  const targetCount = isMobilePerfMode() ? 18 : 38;
  while (_snowState.flakes.length < targetCount) {
    _snowState.flakes.push(_makeFlake(w, h, true));
  }
  if (_snowState.flakes.length > targetCount) {
    _snowState.flakes.length = targetCount;
  }
}

function stopSnowfall() {
  if (_snowState.rafId) {
    cancelAnimationFrame(_snowState.rafId);
    _snowState.rafId = 0;
  }
  _snowState.lastTs = 0;
}

function startSnowfall() {
  stopSnowfall();
  if (!_snowState.enabled || document.visibilityState === "hidden") return;
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduced) return;
  const canvas = $("nxSnowCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  _resizeSnowCanvas();

  const step = (ts) => {
    if (!_snowState.enabled || document.visibilityState === "hidden") {
      _snowState.rafId = 0;
      return;
    }
    const dt = _snowState.lastTs ? Math.min(0.05, (ts - _snowState.lastTs) / 1000) : 0.016;
    _snowState.lastTs = ts;
    const { w, h, flakes, bursts } = _snowState;
    ctx.clearRect(0, 0, w, h);
    const isDark = getEffectiveTheme() === "dark";
    const rgb = isDark ? "226, 238, 255" : "96, 165, 250";

    for (let i = 0; i < flakes.length; i++) {
      const f = flakes[i];
      f.phase += dt * f.freq;
      f.y += f.vy * dt;
      f.x += (f.vx + Math.sin(f.phase) * 14) * dt;
      if (f.y > h + 10) {
        flakes[i] = _makeFlake(w, h, false);
        continue;
      }
      if (f.x < -10) f.x = w + 10;
      else if (f.x > w + 10) f.x = -10;
      ctx.beginPath();
      ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
      ctx.fillStyle = `rgba(${rgb}, ${(isDark ? f.alpha : f.alpha * 0.65).toFixed(3)})`;
      ctx.fill();
    }

    for (let i = bursts.length - 1; i >= 0; i--) {
      const b = bursts[i];
      b.life -= dt;
      if (b.life <= 0) {
        bursts.splice(i, 1);
        continue;
      }
      b.vy += 120 * dt;
      b.x += b.vx * dt;
      b.y += b.vy * dt;
      const op = Math.max(0, b.life / b.maxLife) * 0.9;
      ctx.beginPath();
      ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2);
      ctx.fillStyle = `rgba(${b.rgb}, ${op.toFixed(3)})`;
      ctx.fill();
    }

    _snowState.rafId = requestAnimationFrame(step);
  };
  _snowState.rafId = requestAnimationFrame(step);
}

function triggerSnowBurst(originEl) {
  if (!_snowState.enabled || !originEl) return;
  const rect = originEl.getBoundingClientRect();
  const cx = rect.left + rect.width * 0.5;
  const cy = rect.top + rect.height * 0.35;
  const palette = ["248, 250, 252", "125, 211, 252", "251, 191, 36", "244, 63, 94", "52, 211, 153"];
  for (let i = 0; i < 22; i++) {
    const angle = -Math.PI + Math.random() * Math.PI * 1.4;
    const speed = 55 + Math.random() * 115;
    const maxLife = 0.75 + Math.random() * 0.55;
    _snowState.bursts.push({
      x: cx,
      y: cy,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed - 35,
      r: 1.5 + Math.random() * 2.2,
      life: maxLife,
      maxLife,
      rgb: palette[i % palette.length],
    });
  }
}

function setChristmasMode(enabled) {
  _snowState.enabled = Boolean(enabled);
  document.documentElement.dataset.xmas = _snowState.enabled ? "on" : "off";
  try {
    localStorage.setItem("nx_xmas_mode", _snowState.enabled ? "1" : "0");
  } catch (_) {}
  const btn = $("xmasToggleBtn");
  if (btn) {
    btn.setAttribute("aria-pressed", String(_snowState.enabled));
    const label = _snowState.enabled ? "Turn off Christmas mode" : "Turn on Christmas mode";
    btn.title = label;
    btn.setAttribute("aria-label", label);
  }
  if (_snowState.enabled) {
    startSnowfall();
  } else {
    stopSnowfall();
    const canvas = $("nxSnowCanvas");
    if (canvas) {
      const ctx = canvas.getContext("2d");
      if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
    }
  }
}

function initChristmasVibe() {
  let enabled = true;
  try {
    const saved = localStorage.getItem("nx_xmas_mode");
    if (saved === "0") enabled = false;
  } catch (_) {}
  setChristmasMode(enabled);

  const toggleBtn = $("xmasToggleBtn");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      setChristmasMode(!_snowState.enabled);
      if (_snowState.enabled) triggerSnowBurst(toggleBtn);
    });
  }
  const logo = $("brandLogo");
  if (logo) {
    logo.addEventListener("click", () => triggerSnowBurst(logo));
  }
  window.addEventListener("resize", () => {
    if (_snowState.enabled) _resizeSnowCanvas();
  }, { passive: true });
}

const _customSelectState = {
  popover: null,
  activeSel: null,
  activeTrigger: null,
  activeWrap: null,
  focusedIdx: -1,
  wiredGlobal: false,
};

const DATE_FILTER_ICO = '<svg class="ui-ico nx-select-lead-ico" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>';

function _ensureSelectPopover() {
  if (_customSelectState.popover) return _customSelectState.popover;
  const pop = document.createElement("div");
  pop.id = "nxSelectPopover";
  pop.className = "nx-select-popover hidden";
  pop.setAttribute("role", "listbox");
  pop.tabIndex = -1;
  document.body.appendChild(pop);
  _customSelectState.popover = pop;

  pop.addEventListener("click", (e) => {
    const optBtn = e.target.closest("[data-opt-idx]");
    if (!optBtn || !_customSelectState.activeSel) return;
    _chooseCustomSelectIndex(Number(optBtn.dataset.optIdx));
  });

  if (!_customSelectState.wiredGlobal) {
    _customSelectState.wiredGlobal = true;
    document.addEventListener("pointerdown", (e) => {
      if (!_customSelectState.activeSel) return;
      if (pop.contains(e.target)) return;
      if (_customSelectState.activeTrigger && _customSelectState.activeTrigger.contains(e.target)) return;
      closeCustomSelect(false);
    });
    document.addEventListener("keydown", (e) => {
      if (!_customSelectState.activeSel) return;
      const opts = _customSelectState.activeSel.options;
      const len = opts.length;
      if (!len) return;
      if (e.key === "Escape") {
        e.preventDefault();
        closeCustomSelect(true);
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        _setPopoverFocus((_customSelectState.focusedIdx + 1) % len);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        _setPopoverFocus((_customSelectState.focusedIdx - 1 + len) % len);
      } else if (e.key === "Home") {
        e.preventDefault();
        _setPopoverFocus(0);
      } else if (e.key === "End") {
        e.preventDefault();
        _setPopoverFocus(len - 1);
      } else if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        if (_customSelectState.focusedIdx >= 0) {
          _chooseCustomSelectIndex(_customSelectState.focusedIdx);
        }
      } else if (e.key === "Tab") {
        closeCustomSelect(false);
      }
    });
    window.addEventListener("resize", () => closeCustomSelect(false), { passive: true });
    document.addEventListener(
      "scroll",
      (e) => {
        if (!_customSelectState.activeSel) return;
        if (pop.contains(e.target)) return;
        closeCustomSelect(false);
      },
      { passive: true, capture: true }
    );
  }
  return pop;
}

function _setPopoverFocus(idx) {
  const pop = _customSelectState.popover;
  if (!pop) return;
  _customSelectState.focusedIdx = idx;
  pop.querySelectorAll(".nx-select-opt").forEach((el, i) => {
    const isFocused = i === idx;
    el.classList.toggle("is-focused", isFocused);
    if (isFocused) el.scrollIntoView({ block: "nearest" });
  });
}

function _chooseCustomSelectIndex(idx) {
  const sel = _customSelectState.activeSel;
  if (!sel || idx < 0 || idx >= sel.options.length) return;
  const changed = sel.selectedIndex !== idx;
  sel.selectedIndex = idx;
  syncCustomSelect(sel);
  closeCustomSelect(true);
  if (changed) {
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

function closeCustomSelect(restoreFocus = false) {
  const { popover, activeTrigger, activeWrap } = _customSelectState;
  if (popover) {
    popover.classList.add("hidden");
    popover.classList.remove("is-open", "is-up", "is-field");
    popover.style.width = "";
  }
  if (activeTrigger) {
    activeTrigger.setAttribute("aria-expanded", "false");
    if (restoreFocus) activeTrigger.focus();
  }
  if (activeWrap) activeWrap.classList.remove("is-open");
  _customSelectState.activeSel = null;
  _customSelectState.activeTrigger = null;
  _customSelectState.activeWrap = null;
  _customSelectState.focusedIdx = -1;
}

function openCustomSelect(sel, trigger, wrap) {
  if (_customSelectState.activeSel === sel) {
    closeCustomSelect(false);
    return;
  }
  closeCustomSelect(false);
  const pop = _ensureSelectPopover();
  const opts = Array.from(sel.options);
  const curIdx = Math.max(0, sel.selectedIndex);

  pop.innerHTML = opts
    .map((o, i) => {
      const selected = i === curIdx;
      return `<button type="button" class="nx-select-opt${selected ? " is-selected" : ""}" role="option" aria-selected="${selected}" data-opt-idx="${i}"><span class="nx-select-opt-text">${esc(o.textContent)}</span><span class="nx-select-opt-check" aria-hidden="true">${selected ? ICO.check : ""}</span></button>`;
    })
    .join("");

  const isField = wrap.classList.contains("nx-select-field");
  pop.classList.remove("hidden", "is-open", "is-up");
  pop.classList.toggle("is-field", isField);

  const rect = trigger.getBoundingClientRect();
  const maxViewportW = Math.max(180, window.innerWidth - 16);
  if (isField) {
    const fieldW = Math.min(Math.round(rect.width), maxViewportW);
    pop.style.width = `${fieldW}px`;
    pop.style.minWidth = `${fieldW}px`;
    pop.style.maxWidth = `${maxViewportW}px`;
  } else {
    pop.style.width = "";
    pop.style.minWidth = `${Math.round(Math.max(rect.width, 160))}px`;
    pop.style.maxWidth = `${Math.min(360, maxViewportW)}px`;
  }

  const popRect = pop.getBoundingClientRect();
  const spaceBelow = window.innerHeight - rect.bottom - 10;
  const spaceAbove = rect.top - 10;
  const openUp = spaceBelow < popRect.height && spaceAbove > spaceBelow;
  const top = openUp ? Math.max(8, rect.top - popRect.height - 6) : Math.min(window.innerHeight - popRect.height - 8, rect.bottom + 6);
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - popRect.width - 8));

  pop.style.top = `${Math.round(top)}px`;
  pop.style.left = `${Math.round(left)}px`;
  pop.classList.toggle("is-up", openUp);

  _customSelectState.activeSel = sel;
  _customSelectState.activeTrigger = trigger;
  _customSelectState.activeWrap = wrap;
  trigger.setAttribute("aria-expanded", "true");
  wrap.classList.add("is-open");
  _setPopoverFocus(curIdx);
  requestAnimationFrame(() => pop.classList.add("is-open"));
}

function syncCustomSelect(sel) {
  if (!sel || !sel._nxLabelEl) return;
  const opt = sel.options[sel.selectedIndex];
  sel._nxLabelEl.textContent = opt ? opt.textContent : "";
}

function syncCustomSelects(root = document) {
  if (!root) return;
  root.querySelectorAll("select[data-nx-enhanced='1']").forEach(syncCustomSelect);
}

function enhanceSelect(sel) {
  if (!sel || sel.dataset.nxEnhanced === "1") return;
  sel.dataset.nxEnhanced = "1";
  const isField = Boolean(sel.closest(".field"));
  const isDrawer = Boolean(sel.closest(".filter-drawer"));
  const wrap = document.createElement("div");
  wrap.className = `nx-select ${isField ? "nx-select-field" : "nx-select-compact"}${isDrawer ? " nx-select-drawer" : ""}`;

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "nx-select-trigger";
  trigger.setAttribute("role", "combobox");
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  const ariaLabel = sel.getAttribute("aria-label");
  if (ariaLabel) trigger.setAttribute("aria-label", ariaLabel);

  const leadHtml = sel.id === "dateFilter" ? DATE_FILTER_ICO : "";
  trigger.innerHTML = `${leadHtml}<span class="nx-select-label"></span><span class="nx-select-chev" aria-hidden="true">${ICO.chevDown}</span>`;
  sel._nxLabelEl = trigger.querySelector(".nx-select-label");

  sel.parentNode.insertBefore(wrap, sel);
  wrap.appendChild(sel);
  wrap.appendChild(trigger);
  sel.classList.add("nx-select-native");
  sel.tabIndex = -1;
  sel.setAttribute("aria-hidden", "true");

  syncCustomSelect(sel);

  trigger.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    openCustomSelect(sel, trigger, wrap);
  });
  trigger.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      openCustomSelect(sel, trigger, wrap);
    }
  });
  sel.addEventListener("change", () => syncCustomSelect(sel));
}

function initCustomSelects(root = document) {
  if (!root) return;
  root.querySelectorAll("select").forEach(enhanceSelect);
}

/* Commercial-Style Web Audio Joy-Con SFX: Switch 1 Snap-Clack & Switch 2 Magnetic Slam */
const _sfxState = {
  enabled: true,
  ctx: null,
  noiseBuf: null,
  bus: null,
  unlocked: false,
  hoverTimers: [],
  modalTimers: [],
  hoverCard: null,
  lastHoverAt: 0,
};

function _warmSfxPipeline(ctx) {
  if (!ctx || _sfxState.warmedCtx === ctx) return;
  _sfxState.warmedCtx = ctx;
  try {
    const bus = _getSfxBus(ctx);
    _getNoiseBuffer(ctx);
    const b = ctx.createBuffer(1, 1, ctx.sampleRate || 44100);
    const s = ctx.createBufferSource();
    s.buffer = b;
    s.connect(bus.dry);
    s.connect(bus.wet);
    s.start(0);
  } catch (_) {}
}

function _syncSfxToggleBtn() {
  const btn = $("sfxToggleBtn");
  if (!btn) return;
  const active = Boolean(_sfxState.enabled && _sfxState.ctx && _sfxState.ctx.state === "running");
  btn.setAttribute("aria-pressed", String(active));
  const label = active
    ? "Sound effects on (click to mute)"
    : _sfxState.enabled
      ? "Click to enable sound effects"
      : "Sound effects muted (click to enable)";
  btn.title = label;
  btn.setAttribute("aria-label", label);
}

function _getSfxCtx(allowCreate = true) {
  if (!_sfxState.ctx) {
    if (!allowCreate) return null;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    try {
      _sfxState.ctx = new AudioCtx();
      _sfxState.ctx.onstatechange = () => {
        if (_sfxState.ctx && _sfxState.ctx.state === "running") {
          _sfxState.unlocked = true;
          _warmSfxPipeline(_sfxState.ctx);
        }
        _syncSfxToggleBtn();
      };
    } catch (_) {
      return null;
    }
  }
  if (_sfxState.ctx.state === "suspended" && allowCreate) {
    _sfxState.ctx
      .resume()
      .then(() => {
        if (_sfxState.ctx && _sfxState.ctx.state === "running") {
          _sfxState.unlocked = true;
          _warmSfxPipeline(_sfxState.ctx);
        }
        _syncSfxToggleBtn();
      })
      .catch(() => {});
  }
  if (_sfxState.ctx.state === "running") {
    _sfxState.unlocked = true;
    _warmSfxPipeline(_sfxState.ctx);
  }
  return _sfxState.ctx;
}

function _getNoiseBuffer(ctx) {
  if (_sfxState.noiseBuf && _sfxState.noiseBuf.sampleRate === ctx.sampleRate) {
    return _sfxState.noiseBuf;
  }
  const len = Math.floor(ctx.sampleRate * 0.2);
  const buf = ctx.createBuffer(1, len, ctx.sampleRate);
  const data = buf.getChannelData(0);
  for (let i = 0; i < len; i++) {
    data[i] = Math.random() * 2 - 1;
  }
  _sfxState.noiseBuf = buf;
  return buf;
}

function _createRoomImpulse(ctx) {
  const sr = ctx.sampleRate;
  const dur = 0.115;
  const len = Math.floor(sr * dur);
  const ir = ctx.createBuffer(2, len, sr);
  const earlyMs = [6.5, 11.8, 17.5, 25.0, 34.0];
  for (let ch = 0; ch < 2; ch++) {
    const out = ir.getChannelData(ch);
    let lp = 0;
    for (let i = 0; i < len; i++) {
      const t = i / sr;
      const env = Math.exp(-t * 34);
      const raw = (Math.random() * 2 - 1) * env * 0.42;
      lp = lp * 0.58 + raw * 0.42;
      out[i] = lp;
    }
    for (let r = 0; r < earlyMs.length; r++) {
      const jitter = ch === 0 ? 0 : 0.9;
      const idx = Math.floor(((earlyMs[r] + jitter) / 1000) * sr);
      if (idx > 0 && idx < len) {
        const amp = (0.55 - r * 0.08) * (r % 2 === 0 ? 1 : -1);
        out[idx] += amp;
        if (idx + 1 < len) out[idx + 1] += amp * 0.45;
      }
    }
  }
  return ir;
}

function _createSoftClipCurve() {
  const n = 512;
  const curve = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const x = (i * 2) / (n - 1) - 1;
    curve[i] = Math.tanh(x * 1.55);
  }
  return curve;
}

function _getSfxBus(ctx) {
  if (_sfxState.bus && _sfxState.bus.ctx === ctx) {
    return _sfxState.bus;
  }
  const dry = ctx.createGain();
  dry.gain.value = 1.0;

  const wetIn = ctx.createGain();
  wetIn.gain.value = 1.0;
  const convolver = ctx.createConvolver();
  convolver.buffer = _createRoomImpulse(ctx);
  const wetLp = ctx.createBiquadFilter();
  wetLp.type = "lowpass";
  wetLp.frequency.value = 4200;
  const wetOut = ctx.createGain();
  wetOut.gain.value = 0.24;

  const comp = ctx.createDynamicsCompressor();
  comp.threshold.value = -16;
  comp.knee.value = 9;
  comp.ratio.value = 8.5;
  comp.attack.value = 0.0015;
  comp.release.value = 0.065;

  const shaper = ctx.createWaveShaper();
  shaper.curve = _createSoftClipCurve();
  shaper.oversample = "2x";

  const out = ctx.createGain();
  out.gain.value = 0.88;

  dry.connect(comp);
  wetIn.connect(convolver);
  convolver.connect(wetLp);
  wetLp.connect(wetOut);
  wetOut.connect(comp);

  comp.connect(shaper);
  shaper.connect(out);
  out.connect(ctx.destination);

  _sfxState.bus = { ctx, dry, wet: wetIn };
  return _sfxState.bus;
}

function _triggerFilteredBurst(ctx, dest, noiseBuf, startAt, durSec, filterType, freq, q, peakGain, endGain = 0.0008) {
  const src = ctx.createBufferSource();
  src.buffer = noiseBuf;
  const offset = Math.random() * Math.max(0.01, noiseBuf.duration - durSec - 0.01);
  const filt = ctx.createBiquadFilter();
  filt.type = filterType;
  filt.frequency.setValueAtTime(freq, startAt);
  if (q != null) filt.Q.setValueAtTime(q, startAt);
  const g = ctx.createGain();
  g.gain.setValueAtTime(0.0001, startAt);
  g.gain.linearRampToValueAtTime(peakGain, startAt + 0.0008);
  g.gain.exponentialRampToValueAtTime(endGain, startAt + durSec);
  src.connect(filt);
  filt.connect(g);
  g.connect(dest);
  src.start(startAt, offset, durSec + 0.006);
  src.stop(startAt + durSec + 0.008);
}

/* Switch 1 Commercial Sound: tight dry pre-tick -> +48ms compressed finger-snap + clap + hollow cavity lock */
function _playSw1CommercialClick(ctx, vol = 1) {
  const bus = _getSfxBus(ctx);
  const noiseBuf = _getNoiseBuffer(ctx);
  const t0 = ctx.currentTime + 0.016;

  const out = ctx.createGain();
  out.gain.setValueAtTime(0.95 * vol, t0);
  out.connect(bus.dry);

  const wetSend = ctx.createGain();
  wetSend.gain.setValueAtTime(1.05 * vol, t0);
  wetSend.connect(bus.wet);

  // Beat 1 (t0): crisp dry rail-catch pre-tick ("tk")
  _triggerFilteredBurst(ctx, out, noiseBuf, t0, 0.009, "bandpass", 1750, 3.8, 0.24);
  _triggerFilteredBurst(ctx, out, noiseBuf, t0, 0.007, "highpass", 3400, 0.9, 0.14);

  // Beat 2 (t0 + 48ms): iconic Switch 1 commercial SNAP-CLACK!
  const t1 = t0 + 0.048;

  // Multi-tap micro-flam transient (organic finger-snap + palm clap attack)
  const flam = [
    { dt: 0.0000, freq: 2350, q: 1.55, dur: 0.011, gain: 0.95 },
    { dt: 0.0021, freq: 2750, q: 1.85, dur: 0.013, gain: 0.88 },
    { dt: 0.0046, freq: 2150, q: 1.40, dur: 0.016, gain: 0.72 },
    { dt: 0.0072, freq: 3900, q: 1.20, dur: 0.012, gain: 0.46 },
  ];
  for (const tap of flam) {
    _triggerFilteredBurst(ctx, out, noiseBuf, t1 + tap.dt, tap.dur, "bandpass", tap.freq, tap.q, tap.gain);
    _triggerFilteredBurst(ctx, wetSend, noiseBuf, t1 + tap.dt, tap.dur, "bandpass", tap.freq, tap.q, tap.gain * 0.85);
  }

  // Modal hollow finger-snap / ABS plastic cavity resonances (excited by 2ms impulse — no synth pitch sweep)
  _triggerFilteredBurst(ctx, out, noiseBuf, t1, 0.022, "bandpass", 2420, 8.5, 1.15);
  _triggerFilteredBurst(ctx, wetSend, noiseBuf, t1, 0.022, "bandpass", 2420, 8.5, 0.95);
  _triggerFilteredBurst(ctx, out, noiseBuf, t1, 0.024, "bandpass", 1260, 6.2, 0.78);
  _triggerFilteredBurst(ctx, wetSend, noiseBuf, t1, 0.024, "bandpass", 1260, 6.2, 0.62);

  // Crisp upper snap crack (4.8 kHz air)
  _triggerFilteredBurst(ctx, out, noiseBuf, t1 + 0.001, 0.010, "highpass", 4600, 0.7, 0.48);

  // Short dry physical body punch so it has weight on laptop/phone speakers
  const body = ctx.createOscillator();
  body.type = "sine";
  body.frequency.setValueAtTime(380, t1);
  body.frequency.exponentialRampToValueAtTime(165, t1 + 0.014);
  const bg = ctx.createGain();
  bg.gain.setValueAtTime(0.32, t1);
  bg.gain.exponentialRampToValueAtTime(0.0008, t1 + 0.018);
  body.connect(bg);
  bg.connect(out);
  body.start(t1);
  body.stop(t1 + 0.022);
}

/* Switch 2 Commercial Sound: tight heavy neodymium magnetic slam + dense matte-chassis clack */
function _playSw2CommercialSnap(ctx, vol = 1) {
  const bus = _getSfxBus(ctx);
  const noiseBuf = _getNoiseBuffer(ctx);
  const t0 = ctx.currentTime + 0.016;

  const out = ctx.createGain();
  out.gain.setValueAtTime(1.0 * vol, t0);
  out.connect(bus.dry);

  const wetSend = ctx.createGain();
  wetSend.gain.setValueAtTime(0.7 * vol, t0);
  wetSend.connect(bus.wet);

  // Subtle magnetic pre-contact tick 18ms before slam
  _triggerFilteredBurst(ctx, out, noiseBuf, t0, 0.006, "bandpass", 1150, 2.8, 0.14);

  // Main magnetic slam dead-on impact (+18ms)
  const t1 = t0 + 0.018;

  // 1) Dense neodymium + solid chassis body thump
  const sub = ctx.createOscillator();
  sub.type = "sine";
  sub.frequency.setValueAtTime(148, t1);
  sub.frequency.exponentialRampToValueAtTime(48, t1 + 0.036);
  const sg = ctx.createGain();
  sg.gain.setValueAtTime(0.85, t1);
  sg.gain.exponentialRampToValueAtTime(0.0008, t1 + 0.048);
  sub.connect(sg);
  sg.connect(out);
  sub.start(t1);
  sub.stop(t1 + 0.054);

  // 2) Dense matte-plastic + metal plate impact knock (lower/heavier than Sw1)
  _triggerFilteredBurst(ctx, out, noiseBuf, t1, 0.018, "bandpass", 520, 3.2, 0.72);
  _triggerFilteredBurst(ctx, out, noiseBuf, t1, 0.014, "bandpass", 1580, 2.2, 0.92);
  _triggerFilteredBurst(ctx, wetSend, noiseBuf, t1, 0.015, "bandpass", 1580, 2.2, 0.78);
  _triggerFilteredBurst(ctx, out, noiseBuf, t1 + 0.0028, 0.013, "bandpass", 2850, 1.9, 0.68);
  _triggerFilteredBurst(ctx, wetSend, noiseBuf, t1 + 0.0028, 0.013, "bandpass", 2850, 1.9, 0.55);

  // 3) Tight high-frequency magnetic rail crack
  _triggerFilteredBurst(ctx, out, noiseBuf, t1, 0.008, "highpass", 4200, 0.8, 0.36);

  // 4) Micro-seat lock tick (+16ms after slam)
  _triggerFilteredBurst(ctx, out, noiseBuf, t1 + 0.016, 0.008, "bandpass", 3550, 3.4, 0.28);
}

function cancelHoverSfx() {
  for (const id of _sfxState.hoverTimers) clearTimeout(id);
  _sfxState.hoverTimers.length = 0;
}

function cancelModalSfx() {
  for (const id of _sfxState.modalTimers) clearTimeout(id);
  _sfxState.modalTimers.length = 0;
}

function playJoyconAttachSfx(platTheme, mode = "hover") {
  if (!_sfxState.enabled) return;
  if (platTheme !== "sw1" && platTheme !== "sw2" && platTheme !== "dual") return;
  const isModal = mode === "modal";
  const ctx = _getSfxCtx(true);
  if (!ctx) return;

  const vol = isModal ? 1.0 : 0.82;
  const bucket = isModal ? _sfxState.modalTimers : _sfxState.hoverTimers;
  if (isModal) cancelModalSfx();
  else cancelHoverSfx();

  const sched = (ms, fn) => {
    const id = setTimeout(() => {
      const idx = bucket.indexOf(id);
      if (idx !== -1) bucket.splice(idx, 1);
      if (!_sfxState.enabled) return;
      const c = _getSfxCtx(true);
      if (c && c.state === "running") fn(c);
    }, Math.max(0, ms));
    bucket.push(id);
  };

  // Align Beat 2 of Sw1 (+48ms) and main slam of Sw2 (+18ms) dead-on CSS impact frames
  // Account for 16ms Web Audio lookahead so the very first transient is never clipped
  if (platTheme === "sw1") {
    const hitMs = isModal ? 419 : 345;
    sched(hitMs - 48 - 12, (c) => _playSw1CommercialClick(c, vol));
  } else if (platTheme === "sw2") {
    const hitMs = isModal ? 380 : 308;
    sched(hitMs - 18 - 12, (c) => _playSw2CommercialSnap(c, vol));
  } else if (platTheme === "dual") {
    const sw2HitMs = isModal ? 380 : 308;
    const sw1HitMs = isModal ? 419 : 345;
    sched(sw2HitMs - 18 - 12, (c) => _playSw2CommercialSnap(c, vol * 0.9));
    sched(sw1HitMs - 48 - 12, (c) => _playSw1CommercialClick(c, vol * 0.88));
  }
}

function setSfxMode(enabled, playPreview = false) {
  _sfxState.enabled = Boolean(enabled);
  try {
    localStorage.setItem("nx_sfx_mode", _sfxState.enabled ? "1" : "0");
  } catch (_) {}
  if (!_sfxState.enabled) {
    cancelHoverSfx();
    cancelModalSfx();
  }
  _syncSfxToggleBtn();
  if (_sfxState.enabled && playPreview) {
    const ctx = _getSfxCtx(true);
    if (ctx) {
      if (ctx.state === "running") {
        _syncSfxToggleBtn();
        _playSw1CommercialClick(ctx, 0.9);
      } else {
        ctx
          .resume()
          .then(() => {
            _syncSfxToggleBtn();
            _playSw1CommercialClick(ctx, 0.9);
          })
          .catch(() => {});
      }
    }
  }
}

function initSfx() {
  let enabled = true;
  try {
    const saved = localStorage.getItem("nx_sfx_mode");
    if (saved === "0") enabled = false;
  } catch (_) {}
  setSfxMode(enabled, false);

  // Eagerly attempt AudioContext init on load (works immediately when browser allows autoplay)
  if (enabled) {
    _getSfxCtx(true);
    _syncSfxToggleBtn();
  }

  const UNLOCK_EVENTS = ["pointerdown", "mousedown", "click", "touchstart", "keydown"];
  const detachUnlock = () => {
    for (const ev of UNLOCK_EVENTS) {
      window.removeEventListener(ev, unlockAudio, true);
    }
  };
  const primeSilentBuffer = (ctx) => {
    try {
      const b = ctx.createBuffer(1, 1, 22050);
      const s = ctx.createBufferSource();
      s.buffer = b;
      s.connect(ctx.destination);
      s.start(0);
    } catch (_) {}
  };
  const unlockAudio = () => {
    if (!_sfxState.enabled) return;
    const ctx = _getSfxCtx(true);
    if (!ctx) return;
    if (ctx.state === "running") {
      _sfxState.unlocked = true;
      detachUnlock();
      return;
    }
    primeSilentBuffer(ctx);
    ctx
      .resume()
      .then(() => {
        if (ctx.state === "running") {
          _sfxState.unlocked = true;
          detachUnlock();
        }
      })
      .catch(() => {});
  };
  for (const ev of UNLOCK_EVENTS) {
    window.addEventListener(ev, unlockAudio, { capture: true, passive: true });
  }

  let _wasUnlockedOnBtnDown = false;
  const btn = $("sfxToggleBtn");
  if (btn) {
    btn.addEventListener(
      "pointerdown",
      () => {
        _wasUnlockedOnBtnDown = Boolean(
          _sfxState.unlocked && _sfxState.ctx && _sfxState.ctx.state === "running"
        );
      },
      { capture: true, passive: true }
    );
    btn.addEventListener("click", () => {
      if (_sfxState.enabled && !_wasUnlockedOnBtnDown) {
        setSfxMode(true, true);
        return;
      }
      setSfxMode(!_sfxState.enabled, true);
    });
  }

  const main = $("mainContent");
  const finePointer = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)");
  if (main) {
    main.addEventListener("pointerover", (e) => {
      if (!_sfxState.enabled) return;
      if (finePointer && !finePointer.matches) return;
      const card = e.target.closest(".news-card[data-card-platform], .game-group-card[data-card-platform]");
      if (!card || card === _sfxState.hoverCard) return;
      _sfxState.hoverCard = card;
      const now = performance.now();
      if (now - _sfxState.lastHoverAt < 160) return;
      _sfxState.lastHoverAt = now;
      const plat = card.dataset.cardPlatform;
      if (plat === "sw1" || plat === "sw2" || plat === "dual") {
        playJoyconAttachSfx(plat, "hover");
      }
    });
    main.addEventListener("pointerout", (e) => {
      const card = e.target.closest(".news-card[data-card-platform], .game-group-card[data-card-platform]");
      if (!card || card !== _sfxState.hoverCard) return;
      if (e.relatedTarget && card.contains(e.relatedTarget)) return;
      _sfxState.hoverCard = null;
      cancelHoverSfx();
    });
  }
}

const _hoverAutoState = {
  attachTimer: 0,
  loadTimer: 0,
  activeCard: null,
  cooldownCard: null,
  lastOpenedCard: null,
};

function cancelHoverAuto() {
  if (_hoverAutoState.attachTimer) {
    clearTimeout(_hoverAutoState.attachTimer);
    _hoverAutoState.attachTimer = 0;
  }
  if (_hoverAutoState.loadTimer) {
    clearTimeout(_hoverAutoState.loadTimer);
    _hoverAutoState.loadTimer = 0;
  }
  if (_hoverAutoState.activeCard) {
    _hoverAutoState.activeCard.classList.remove("is-hover-loading");
    _hoverAutoState.activeCard = null;
  }
}

function _syncDetailModalJoycons(platTheme) {
  const shell = $("cardDetailShell");
  const dialog = $("cardDetailDialog");
  const jcL = $("cardDetailJoyconL");
  const jcR = $("cardDetailJoyconR");
  const theme = platTheme || "core";
  if (dialog) dialog.dataset.detailPlatform = theme;
  if (!shell) return;
  shell.dataset.detailPlatform = theme;
  shell.classList.remove("is-expanded");
  shell.style.removeProperty("--joycon-h");
  const pair = getDetailJoyconPair(theme);
  if (jcL) jcL.innerHTML = pair ? pair.left : "";
  if (jcR) jcR.innerHTML = pair ? pair.right : "";
  if (dialog && pair) {
    const measured = Math.round(dialog.getBoundingClientRect().height);
    if (measured > 0) {
      const clamped = Math.max(320, Math.min(measured, 440));
      shell.style.setProperty("--joycon-h", `${clamped}px`);
    }
  }
}

function closeCardDetailModal() {
  cancelHoverAuto();
  _hoverAutoState.cooldownCard = _hoverAutoState.lastOpenedCard;
  const modal = $("cardDetailModal");
  if (modal) modal.classList.add("hidden");
}

function renderDetailFilesHtml(files, totalFiles) {
  if (!files || !files.length) {
    return `<div class="muted">No file diff cached yet.</div>`;
  }
  const total = Math.max(totalFiles || 0, files.length);
  return `<ul class="tech-files detail-files-list">
    ${files
      .map(
        (f) =>
          `<li><span>${esc(f.filename)}</span><span><span class="add">+${f.additions}</span> <span class="del">-${f.deletions}</span></span></li>`
      )
      .join("")}
    ${total > files.length ? `<li class="muted">…and ${total - files.length} more files on GitHub</li>` : ""}
  </ul>`;
}

function _formatFullDate(isoStr) {
  if (!isoStr) return "";
  const dt = new Date(isoStr);
  if (isNaN(dt.getTime())) return isoStr;
  return dt.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function _platformTagLabel(platTheme) {
  if (platTheme === "sw2") return "Switch 2";
  if (platTheme === "sw1") return "Switch 1";
  if (platTheme === "dual") return "Switch 2 & Switch 1";
  return "Core / Engine";
}

async function openCommitDetailModal(sha) {
  cancelHoverAuto();
  const c = commitMap.get(sha);
  if (!c) return;
  const modal = $("cardDetailModal");
  const dialog = $("cardDetailDialog");
  const headerMain = $("cardDetailHeaderMain");
  const body = $("cardDetailBody");
  const footer = $("cardDetailFooter");
  if (!modal || !dialog || !headerMain || !body || !footer) return;

  const platTheme = getCommitPlatformTheme(c);
  dialog.dataset.detailPlatform = platTheme;
  const sortedGames = sortAffectedGames(c.affected_games || []);
  const totalFiles = typeof c.files_count === "number" ? c.files_count : (c.files ? c.files.length : 0);
  const cachedFiles = commitFilesCache.get(c.sha) || c.files;

  headerMain.innerHTML = `
    <div class="detail-head-row">
      ${renderCardArtwork(sortedGames, c)}
      <div class="detail-head-text">
        <div class="pill-row">
          <span class="pill detail-plat-badge detail-plat-${platTheme}">${esc(_platformTagLabel(platTheme))}</span>
          ${c.is_read ? "" : `<span class="pill pill-new">NEW</span>`}
          ${c.has_new_game ? `<span class="pill pill-new-game">${ICO.newGame}<span>New Game</span></span>` : ""}
          ${c.shader_chain_changed ? `<span class="pill pill-shader">Rebuilds Shaders</span>` : ""}
          <span class="pill pill-cat">${esc(c.category)}</span>
        </div>
        <h3 id="cardDetailTitle">${esc(c.headline)}</h3>
        <div class="detail-meta-line">
          <span>${esc(c.short_sha)}</span>
          <span>·</span>
          <span>${esc(c.author || "Unknown")}</span>
          <span>·</span>
          <span title="${esc(c.date)}">${esc(_formatFullDate(c.date))} (${esc(relativeTime(c.date))})</span>
        </div>
      </div>
    </div>
  `;

  const gamesSection = sortedGames.length
    ? `<div class="detail-section">
        <div class="detail-section-label">Affected Games (${sortedGames.length})</div>
        <div class="detail-games-grid">
          ${sortedGames
            .map(
              (g) => `<button type="button" class="pill ${g.platform === "Switch 2" ? "pill-switch2" : "pill-switch1"}" data-detail-filter-game="${esc(g.name)}">
                ${gameIconImg(g.name, g.title_id, "game-ico-xs")}
                <span>${esc(g.name)}${g.title_id ? ` · ${esc(g.title_id)}` : ""}</span>
              </button>`
            )
            .join("")}
        </div>
      </div>`
    : "";

  body.innerHTML = `
    <div class="detail-section">
      <div class="detail-section-head">
        <div class="detail-section-label">Latest Commit</div>
        <div class="detail-section-actions">
          <button type="button" class="btn btn-soft btn-sm" id="detailShowAllBtn" data-expanded="false" data-show-all-label="Show All">Show All</button>
        </div>
      </div>
      <ul class="game-update-list">${_renderDetailUpdateRow(c)}</ul>
    </div>
    <div class="detail-extra-sections hidden" id="detailCommitExtra">
      ${gamesSection}
      <div class="detail-section">
        <div class="detail-section-label">Commit Message</div>
        <pre class="tech-commit detail-commit-pre">${esc(c.short_sha)} · ${esc(c.author)}
${esc(c.subject)}${c.body ? "\n\n" + esc(c.body) : ""}</pre>
      </div>
      <div class="detail-section">
        <div class="detail-section-label">Changed Files (${totalFiles})</div>
        <div id="detailFilesContainer">
          ${cachedFiles ? renderDetailFilesHtml(cachedFiles, totalFiles) : `<div class="muted">${totalFiles ? "Loading all changed files…" : "No file diff cached yet."}</div>`}
        </div>
      </div>
    </div>
  `;

  footer.innerHTML = `
    <div class="inline-row">
      <a class="btn btn-soft btn-sm" href="${esc(safeHttpsUrl(c.html_url))}" target="_blank" rel="noopener noreferrer"><span>Open on GitHub</span>${ICO.ext}</a>
      ${
        state.auth.authenticated
          ? `<button type="button" class="btn btn-ghost btn-sm" id="detailReadToggleBtn" data-sha="${esc(c.sha)}" data-is-read="${c.is_read}">${c.is_read ? "Mark unread" : "Mark read"}</button>`
          : ""
      }
    </div>
    <button type="button" class="btn btn-primary btn-sm" id="detailDoneBtn">Done</button>
  `;

  body.scrollTop = 0;
  modal.classList.remove("hidden");
  _syncDetailModalJoycons(platTheme);

  if (!cachedFiles && totalFiles > 0) {
    try {
      const res = await apiGet(`/api/commit/${encodeURIComponent(c.sha)}/files`);
      const files = res.files || [];
      commitFilesCache.set(c.sha, files);
      const slot = $("detailFilesContainer");
      if (slot && !modal.classList.contains("hidden")) {
        slot.innerHTML = renderDetailFilesHtml(files, res.files_count || files.length);
      }
    } catch (_) {
      const slot = $("detailFilesContainer");
      if (slot) slot.innerHTML = `<div class="muted">Could not load file diff.</div>`;
    }
  }
}

function _renderDetailUpdateRow(c) {
  const cleanTitle = c.subject || c.headline.split(" — ").slice(-1)[0];
  const newGameBadge = c.has_new_game
    ? ` <span class="pill pill-new-game">${ICO.newGame}<span>New Game</span></span>`
    : "";
  return `
    <li class="game-update-item detail-update-item">
      <div>
        <strong>${esc(cleanTitle)}${newGameBadge}</strong>
        <p>${esc(c.summary || "")}</p>
      </div>
      <a class="btn-link" href="${esc(safeHttpsUrl(c.html_url))}" target="_blank" rel="noopener noreferrer" title="${esc(_formatFullDate(c.date))}">${esc(relativeTime(c.date))} ${ICO.ext}</a>
    </li>
  `;
}

function _renderDetailUpdatesHtml(commits, expanded = false) {
  if (!commits || !commits.length) {
    return `<div class="muted">No recent updates in the feed — click <strong>Load All-Time History</strong> to fetch commits from GitHub.</div>`;
  }
  const firstHtml = `<ul class="game-update-list">${_renderDetailUpdateRow(commits[0])}</ul>`;
  if (commits.length <= 1) return firstHtml;
  return `${firstHtml}<ul class="game-update-list detail-extra-updates${expanded ? "" : " hidden"}" id="detailExtraUpdates">${commits.slice(1).map(_renderDetailUpdateRow).join("")}</ul>`;
}

function openGameDetailModal(grpKey) {
  cancelHoverAuto();
  const grp = gameGroupMap.get(grpKey);
  if (!grp) return;
  const modal = $("cardDetailModal");
  const dialog = $("cardDetailDialog");
  const headerMain = $("cardDetailHeaderMain");
  const body = $("cardDetailBody");
  const footer = $("cardDetailFooter");
  if (!modal || !dialog || !headerMain || !body || !footer) return;

  const platTheme = grp.platform === "Switch 2" ? "sw2" : "sw1";
  dialog.dataset.detailPlatform = platTheme;
  const hasTid = /^[0-9A-Fa-f]{16}$/.test(grp.title_id || "");
  const tidUp = hasTid ? grp.title_id.toUpperCase() : "";
  const tracked = isGameTracked(grp.name, grp.title_id);
  const repoSlug = (state.settings.repo || "seedds/nxnative").replace(/^\/+|\/+$/g, "");
  const branchName = encodeURIComponent(state.settings.branch || "main");
  const gameRepoUrl = hasTid ? `https://github.com/${repoSlug}/tree/${branchName}/dm/games/${tidUp}` : "";

  headerMain.innerHTML = `
    <div class="detail-head-row">
      ${gameIconImg(grp.name, grp.title_id, "game-ico-lg")}
      <div class="detail-head-text">
        <div class="pill-row">
          <span class="pill detail-plat-badge detail-plat-${platTheme}">${esc(grp.platform)}</span>
          ${hasTid ? `<span class="pill pill-cat">${esc(tidUp)}</span>` : ""}
          ${hasTid ? `<span class="ai-status-slot" data-ai-status-slot="${esc(tidUp)}">${renderAiStatusBadge(gameAiCache.get(tidUp))}</span>` : ""}
          ${grp.isNewGame ? `<span class="pill pill-new-game">${ICO.newGame}<span>New Game</span></span>` : ""}
        </div>
        <h3 id="cardDetailTitle">${esc(grp.name)}</h3>
        <div class="detail-meta-line">
          <span>${grp.commits.length} recent update${grp.commits.length === 1 ? "" : "s"}</span>
        </div>
      </div>
    </div>
  `;

  const updatesHtml = _renderDetailUpdatesHtml(grp.commits, false);
  const showAllBtnHtml =
    grp.commits.length > 1
      ? `<button type="button" class="btn btn-soft btn-sm" id="detailShowAllBtn" data-expanded="false" data-show-all-label="Show All (${grp.commits.length})">Show All (${grp.commits.length})</button>`
      : "";

  body.innerHTML = `
    ${hasTid ? renderCachedAiBox(grp.title_id) : ""}
    <div class="detail-section">
      <div class="detail-section-head">
        <div class="detail-section-label" id="detailUpdatesLabel">All Updates (${grp.commits.length})</div>
        <div class="detail-section-actions" id="detailSectionActions">
          ${showAllBtnHtml}
          ${hasTid ? `<button type="button" class="btn btn-ghost btn-sm" id="detailLoadHistoryBtn" data-tid="${esc(tidUp)}">Load All-Time History</button>` : ""}
        </div>
      </div>
      <div id="detailGameUpdates">${updatesHtml}</div>
    </div>
  `;

  footer.innerHTML = `
    <div class="inline-row">
      ${hasTid ? `<button type="button" class="btn btn-soft btn-sm" id="detailAiBtn" data-tid="${esc(tidUp)}">${ICO.spark}<span>AI Summary</span></button>` : ""}
      <button type="button" class="btn btn-sm ${tracked ? "btn-ghost" : "btn-soft"}" id="detailTrackBtn" data-name="${esc(grp.name)}" data-tid="${esc(grp.title_id)}">${tracked ? `${ICO.check}<span>Tracking</span>` : `${ICO.plus}<span>Track Game</span>`}</button>
      <button type="button" class="btn btn-ghost btn-sm" id="detailFocusFeedBtn" data-name="${esc(grp.name)}">Focus in Feed</button>
      ${hasTid ? `<a class="btn btn-ghost btn-sm" href="${esc(safeHttpsUrl(gameRepoUrl))}" target="_blank" rel="noopener noreferrer"><span>GitHub</span>${ICO.ext}</a>` : ""}
    </div>
    <button type="button" class="btn btn-primary btn-sm" id="detailDoneBtn">Done</button>
  `;

  body.scrollTop = 0;
  modal.classList.remove("hidden");
  _syncDetailModalJoycons(platTheme);
}

function initCardHoldDeepDive() {
  const main = $("mainContent");
  const modal = $("cardDetailModal");
  const closeBtn = $("closeCardDetailBtn");
  if (!main || !modal) return;

  const CARD_SEL = ".news-card[data-card-sha], .game-group-card[data-card-game-key]";
  const INTERACTIVE_SEL = "button, a, input, select, textarea, label, pre";
  const ATTACH_DELAY_MS = { sw1: 480, dual: 480, sw2: 440, core: 160 };
  const LOAD_MS = 520;
  const finePointerMq = window.matchMedia
    ? window.matchMedia("(hover: hover) and (pointer: fine)")
    : null;

  function anyModalOpen() {
    return ["cardDetailModal", "authModal", "myGamesModal", "settingsModal"].some((id) => {
      const el = $(id);
      return el && !el.classList.contains("hidden");
    });
  }

  function startHoverAuto(card) {
    if (!card || anyModalOpen()) return;
    if (card === _hoverAutoState.cooldownCard) return;
    if (card === _hoverAutoState.activeCard) return;
    cancelHoverAuto();
    _hoverAutoState.activeCard = card;
    const theme = card.dataset.cardPlatform || "core";
    const attachDelay = ATTACH_DELAY_MS[theme] ?? 160;
    _hoverAutoState.attachTimer = setTimeout(() => {
      _hoverAutoState.attachTimer = 0;
      if (_hoverAutoState.activeCard !== card || !card.isConnected || anyModalOpen()) {
        cancelHoverAuto();
        return;
      }
      card.classList.add("is-hover-loading");
      _hoverAutoState.loadTimer = setTimeout(() => {
        _hoverAutoState.loadTimer = 0;
        if (_hoverAutoState.activeCard !== card || !card.isConnected || anyModalOpen()) {
          cancelHoverAuto();
          return;
        }
        card.classList.remove("is-hover-loading");
        _hoverAutoState.activeCard = null;
        _hoverAutoState.lastOpenedCard = card;
        _hoverAutoState.cooldownCard = card;
        if (card.dataset.cardSha) {
          openCommitDetailModal(card.dataset.cardSha);
        } else if (card.dataset.cardGameKey) {
          openGameDetailModal(card.dataset.cardGameKey);
        }
      }, LOAD_MS);
    }, attachDelay);
  }

  main.addEventListener("pointerover", (e) => {
    if (finePointerMq && !finePointerMq.matches) return;
    if (e.pointerType && e.pointerType !== "mouse" && e.pointerType !== "pen") return;
    if (anyModalOpen()) return;
    const card = e.target.closest(CARD_SEL);
    if (!card) return;
    if (e.target.closest(INTERACTIVE_SEL)) {
      if (_hoverAutoState.activeCard === card) cancelHoverAuto();
      return;
    }
    startHoverAuto(card);
  });

  main.addEventListener("pointermove", (e) => {
    if (finePointerMq && !finePointerMq.matches) return;
    if (e.pointerType && e.pointerType !== "mouse" && e.pointerType !== "pen") return;
    const card = e.target.closest(CARD_SEL);
    if (!card) return;
    if (e.target.closest(INTERACTIVE_SEL)) {
      if (_hoverAutoState.activeCard === card) cancelHoverAuto();
    } else if (!_hoverAutoState.activeCard && card !== _hoverAutoState.cooldownCard && !anyModalOpen()) {
      startHoverAuto(card);
    }
  });

  main.addEventListener("pointerout", (e) => {
    const card = e.target.closest(CARD_SEL);
    if (!card) return;
    if (e.relatedTarget && card.contains(e.relatedTarget)) return;
    if (_hoverAutoState.activeCard === card) cancelHoverAuto();
    if (_hoverAutoState.cooldownCard === card) _hoverAutoState.cooldownCard = null;
  });

  main.addEventListener("pointerdown", cancelHoverAuto);
  main.addEventListener("scroll", cancelHoverAuto, { passive: true });
  window.addEventListener("scroll", cancelHoverAuto, { passive: true });

  main.addEventListener("click", (e) => {
    if (e.target.closest(INTERACTIVE_SEL)) return;
    const sel = window.getSelection ? String(window.getSelection()) : "";
    if (sel.trim()) return;
    const card = e.target.closest(CARD_SEL);
    if (!card) return;
    _hoverAutoState.lastOpenedCard = card;
    if (card.dataset.cardSha) {
      openCommitDetailModal(card.dataset.cardSha);
    } else if (card.dataset.cardGameKey) {
      openGameDetailModal(card.dataset.cardGameKey);
    }
  });

  if (closeBtn) closeBtn.addEventListener("click", closeCardDetailModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal || e.target === $("cardDetailShell")) {
      closeCardDetailModal();
      return;
    }
    const btn = e.target.closest("button");
    if (!btn) return;
    if (btn.id === "detailDoneBtn") {
      closeCardDetailModal();
      return;
    }
    if (btn.id === "detailShowAllBtn") {
      const extra = $("detailExtraUpdates") || $("detailCommitExtra");
      if (!extra) return;
      const nextExpanded = btn.dataset.expanded !== "true";
      extra.classList.toggle("hidden", !nextExpanded);
      btn.dataset.expanded = String(nextExpanded);
      btn.textContent = nextExpanded ? "Show Less" : btn.dataset.showAllLabel || "Show All";
      const shell = $("cardDetailShell");
      if (shell) shell.classList.toggle("is-expanded", nextExpanded);
      if (!nextExpanded) {
        const bodyEl = $("cardDetailBody");
        if (bodyEl) bodyEl.scrollTop = 0;
      }
      return;
    }
    if (btn.dataset.detailFilterGame) {
      state.selectedGame = btn.dataset.detailFilterGame;
      state.page = 1;
      closeCardDetailModal();
      switchTab("all");
      return;
    }
    if (btn.id === "detailReadToggleBtn") {
      requireLoginOrRun(async () => {
        const sha = btn.dataset.sha;
        const isRead = btn.dataset.isRead === "true";
        if (isRead) await apiPost("/api/mark-unread", { sha });
        else await apiPost("/api/mark-read", { shas: [sha] });
        await loadFeed();
        openCommitDetailModal(sha);
      });
      return;
    }
    if (btn.id === "detailFocusFeedBtn") {
      state.selectedGame = btn.dataset.name || "";
      state.page = 1;
      closeCardDetailModal();
      switchTab("all");
      return;
    }
    if (btn.id === "detailTrackBtn") {
      requireLoginOrRun(async () => {
        await apiPost("/api/watchlist", { label: btn.dataset.name, title_id: btn.dataset.tid });
        await loadFeed();
        btn.className = "btn btn-sm btn-ghost";
        btn.innerHTML = `${ICO.check}<span>Tracking</span>`;
      });
      return;
    }
    if (btn.id === "detailAiBtn" || btn.dataset.aiRefresh) {
      const tid = (btn.dataset.tid || btn.dataset.aiRefresh || "").toUpperCase();
      const force = Boolean(btn.dataset.aiRefresh);
      requireLoginOrRun(() => {
        if (!state.ai.configured) {
          closeCardDetailModal();
          openSettingsModal("ai");
          return;
        }
        const box = modal.querySelector(`[data-ai-box="${tid}"]`);
        if (box) runGameAiSummary(tid, box, force);
      });
      return;
    }
    if (btn.dataset.aiClose) {
      const box = btn.closest(".game-ai-box");
      if (box) box.classList.add("hidden");
      return;
    }
    if (btn.id === "detailLoadHistoryBtn") {
      const tid = btn.dataset.tid;
      const updatesBox = $("detailGameUpdates");
      if (!tid || !updatesBox) return;
      btn.disabled = true;
      btn.textContent = "Loading…";
      updatesBox.innerHTML = renderHistorySkeleton(1);
      apiGet(`/api/game-history/${encodeURIComponent(tid)}`)
        .then((res) => {
          const list = res.commits || [];
          const labelEl = $("detailUpdatesLabel");
          if (labelEl) labelEl.textContent = `All Updates (${list.length})`;
          const actionsEl = $("detailSectionActions");
          let showAllBtn = $("detailShowAllBtn");
          if (!list.length) {
            updatesBox.innerHTML = `<div class="muted">No commits found in GitHub history for this game.</div>`;
            btn.textContent = "0 commits";
            if (showAllBtn) showAllBtn.remove();
            return;
          }
          updatesBox.innerHTML = _renderDetailUpdatesHtml(list, false);
          btn.textContent = `All-time (${list.length})`;
          if (list.length > 1) {
            const nextLabel = `Show All (${list.length})`;
            if (!showAllBtn && actionsEl) {
              showAllBtn = document.createElement("button");
              showAllBtn.type = "button";
              showAllBtn.className = "btn btn-soft btn-sm";
              showAllBtn.id = "detailShowAllBtn";
              actionsEl.insertBefore(showAllBtn, actionsEl.firstChild);
            }
            if (showAllBtn) {
              showAllBtn.dataset.expanded = "false";
              showAllBtn.dataset.showAllLabel = nextLabel;
              showAllBtn.textContent = nextLabel;
            }
          } else if (showAllBtn) {
            showAllBtn.remove();
          }
        })
        .catch((err) => {
          updatesBox.innerHTML = `<div class="muted">Could not load history: ${esc(err.message)}</div>`;
          btn.disabled = false;
          btn.textContent = "Load All-Time History";
        });
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !modal.classList.contains("hidden")) {
      closeCardDetailModal();
    }
  });
}

(async function init() {
  initThemeToggle();
  initSfx();
  initChristmasVibe();
  initCustomSelects();
  initCardHoldDeepDive();
  initViewMode();
  initMobileChrome();
  initParallaxBg();
  wireEvents();
  await loadFeed();
})();
