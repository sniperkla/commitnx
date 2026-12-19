"""Lazy-loaded, server-cached game artwork fetcher with multi-source fallback.

Order of sources (all cached persistently under /data/icons/ and served from 'self'):
1. On-disk cache (/data/icons/<title_id>.{jpg,png,webp})
2. Nintendo eShop icons via blawar/titledb US.en.json (Switch 1 exact Title ID)
3. Steam Store public search API (great for Switch 2 & multiplatform titles by name)
4. Clean colored SVG monogram badge (never a broken image / 404)
"""

from __future__ import annotations

import gc
import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

import db

TITLE_ID_RE = re.compile(r"^[0-9A-F]{16}$")
TITLEDB_URL = "https://raw.githubusercontent.com/blawar/titledb/master/US.en.json"
STEAM_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
WIKI_API_URL = "https://en.wikipedia.org/w/api.php"

ALLOWED_ICON_HOSTS = frozenset({
    "img-eshop.cdn.nintendo.net",
    "assets.nintendo.com",
    "ec.nintendo.com",
    "shared.akamai.steamstatic.com",
    "cdn.akamai.steamstatic.com",
    "shared.fastly.steamstatic.com",
    "cdn.cloudflare.steamstatic.com",
    "upload.wikimedia.org",
})

MAX_ICON_BYTES = 1024 * 1024  # 1 MB cap
INDEX_TTL_SEC = 7 * 86400     # refresh TitleDB icon map weekly
MISS_TTL_SEC = 12 * 3600      # retry unmapped titles every 12h

_index_lock = threading.Lock()
_icon_index: dict[str, str] = {}
_index_loaded = False
_index_warming = False

_known_tids_lock = threading.Lock()
_known_tids_cache: set[str] = set()
_known_tids_ts: float = 0.0

_ENTRY_BOUNDARY_RE = re.compile(r'^\s{1,4}(?:"[^"]+"\s*:\s*\{|\},?)\s*$')
_ID_LINE_RE = re.compile(r'"id"\s*:\s*"([0-9A-Fa-f]{16})"')
_ICON_LINE_RE = re.compile(r'"iconUrl"\s*:\s*"(https://[^"]+)"')
_BANNER_LINE_RE = re.compile(r'"bannerUrl"\s*:\s*"(https://[^"]+)"')

# Limit concurrent external fallback lookups so bursts don't stall threads
_fetch_sem = threading.Semaphore(8)
_inflight_guard = threading.Lock()
_inflight_locks: dict[str, threading.Lock] = {}
MISS_VERSION = "v2"

_SWITCH1_PALETTES = [
    ("#0071e3", "#0284c7"),
    ("#0ea5e9", "#2563eb"),
    ("#059669", "#0d9488"),
    ("#ea580c", "#dc2626"),
    ("#d97706", "#e11d48"),
    ("#2563eb", "#4f46e5"),
    ("#0891b2", "#0369a1"),
]
_SWITCH2_PALETTES = [
    ("#7c3aed", "#4f46e5"),
    ("#9333ea", "#6366f1"),
    ("#a21caf", "#7c3aed"),
    ("#6d28d9", "#2563eb"),
]


def _icons_dir() -> str:
    base = os.path.dirname(os.path.abspath(db.DB_PATH))
    path = os.path.join(base, "icons")
    os.makedirs(path, exist_ok=True)
    return path


def _index_path() -> str:
    return os.path.join(_icons_dir(), "titledb_index.json")


def _load_index_from_disk() -> bool:
    global _icon_index, _index_loaded
    p = _index_path()
    if not os.path.isfile(p):
        return False
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data:
            _icon_index = data
            _index_loaded = True
            return True
    except Exception:
        pass
    return False


def _is_index_stale() -> bool:
    p = _index_path()
    if not os.path.isfile(p):
        return True
    try:
        return (time.time() - os.path.getmtime(p)) > INDEX_TTL_SEC
    except OSError:
        return True


def _is_allowed_icon_url(url: str) -> bool:
    if not url or not url.startswith("https://"):
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ALLOWED_ICON_HOSTS


def _refresh_titledb_index() -> None:
    """Stream US.en.json line-by-line (~2 MB peak RAM instead of ~300 MB json.loads)."""
    global _icon_index, _index_loaded, _index_warming
    try:
        print("Warming TitleDB icon index…", flush=True)
        req = urllib.request.Request(
            TITLEDB_URL,
            headers={"User-Agent": "NXNativeNews/1.0"},
        )
        compact: dict[str, str] = {}
        cur_id = ""
        cur_icon = ""
        cur_banner = ""

        def _flush() -> None:
            nonlocal cur_id, cur_icon, cur_banner
            if cur_id:
                url = cur_icon or cur_banner
                if url and _is_allowed_icon_url(url):
                    compact[cur_id] = url
            cur_id = cur_icon = cur_banner = ""

        with urllib.request.urlopen(req, timeout=60) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace")
                if _ENTRY_BOUNDARY_RE.match(line):
                    _flush()
                    continue
                if '"id"' in line:
                    m = _ID_LINE_RE.search(line)
                    if m:
                        cur_id = m.group(1).upper()
                elif '"iconUrl"' in line:
                    m = _ICON_LINE_RE.search(line)
                    if m:
                        cur_icon = m.group(1).replace("\\/", "/")
                elif '"bannerUrl"' in line:
                    m = _BANNER_LINE_RE.search(line)
                    if m:
                        cur_banner = m.group(1).replace("\\/", "/")
        _flush()
        if compact:
            tmp = _index_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(compact, f)
            os.replace(tmp, _index_path())
            with _index_lock:
                _icon_index = compact
                _index_loaded = True
            print(f"TitleDB icon index ready: {len(compact)} titles", flush=True)
    except Exception as exc:
        print(f"TitleDB icon index skipped: {exc}", flush=True)
    finally:
        gc.collect()
        with _index_lock:
            _index_warming = False


def warm_index_async() -> None:
    global _index_warming
    with _index_lock:
        if not _index_loaded:
            _load_index_from_disk()
        if not _is_index_stale() or _index_warming:
            return
        _index_warming = True
    t = threading.Thread(target=_refresh_titledb_index, daemon=True)
    t.start()


def _detect_image_type(data: bytes) -> tuple[str, str] | None:
    if len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return (".jpg", "image/jpeg")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return (".png", "image/png")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return (".webp", "image/webp")
    return None


def _read_cached_icon(tid: str) -> tuple[bytes, str] | None:
    d = _icons_dir()
    for ext, ctype in ((".jpg", "image/jpeg"), (".png", "image/png"), (".webp", "image/webp")):
        p = os.path.join(d, f"{tid}{ext}")
        if os.path.isfile(p):
            try:
                with open(p, "rb") as f:
                    return (f.read(), ctype)
            except OSError:
                return None
    return None


def _save_cached_icon(tid: str, data: bytes, ext: str) -> None:
    out_path = os.path.join(_icons_dir(), f"{tid}{ext}")
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(data)
    os.replace(tmp_path, out_path)


def _is_recent_miss(tid: str) -> bool:
    p = os.path.join(_icons_dir(), f"{tid}.miss")
    if not os.path.isfile(p):
        return False
    try:
        with open(p, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if not content.startswith(f"{MISS_VERSION}:"):
            return False
        return (time.time() - os.path.getmtime(p)) < MISS_TTL_SEC
    except OSError:
        return False


def _mark_miss(tid: str) -> None:
    p = os.path.join(_icons_dir(), f"{tid}.miss")
    try:
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"{MISS_VERSION}:{int(time.time())}")
    except OSError:
        pass


def _download_allowed_image(url: str) -> tuple[bytes, str, str] | None:
    if not _is_allowed_icon_url(url):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "NXNativeNews/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = resp.read(MAX_ICON_BYTES + 1)
        if len(data) <= MAX_ICON_BYTES:
            detected = _detect_image_type(data)
            if detected:
                return (data, detected[0], detected[1])
    except Exception:
        return None
    return None


def _clean_game_query(game_name: str) -> str:
    s = (game_name or "").strip()
    if not s or s.lower().startswith("title "):
        return ""
    s = re.sub(r"[™®©]", "", s)
    s = re.sub(r"\s*[-–—]\s*Nintendo Switch 2 Edition.*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\+.*$", "", s)
    return s.strip()


def _lookup_steam_icon_url(game_name: str) -> str:
    query = _clean_game_query(game_name)
    if len(query) < 2:
        return ""
    try:
        params = urllib.parse.urlencode({"term": query, "l": "english", "cc": "US"})
        req = urllib.request.Request(
            f"{STEAM_SEARCH_URL}?{params}",
            headers={"User-Agent": "NXNativeNews/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        items = data.get("items") or []
        if not items:
            return ""
        # Require a reasonable name overlap so we don't grab the wrong game
        q_tokens = {t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 1}
        for item in items[:3]:
            iname = str(item.get("name") or "")
            i_tokens = {t for t in re.findall(r"[a-z0-9]+", iname.lower()) if len(t) > 1}
            if q_tokens and len(q_tokens & i_tokens) >= max(1, len(q_tokens) // 2):
                appid = item.get("id")
                if isinstance(appid, int) and appid > 0:
                    return f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
                tiny = str(item.get("tiny_image") or "")
                if _is_allowed_icon_url(tiny):
                    return tiny
    except Exception:
        return ""
    return ""


def _lookup_wiki_thumb_url(game_name: str) -> str:
    query = _clean_game_query(game_name)
    if len(query) < 2:
        return ""
    try:
        params = urllib.parse.urlencode({
            "action": "query",
            "generator": "search",
            "gsrsearch": f"{query} video game",
            "gsrlimit": "3",
            "prop": "pageimages",
            "piprop": "thumbnail",
            "pilicense": "any",
            "pithumbsize": "320",
            "format": "json",
        })
        req = urllib.request.Request(
            f"{WIKI_API_URL}?{params}",
            headers={"User-Agent": "NXNativeNews/1.0 (self-hosted commit tracker)"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        pages = (data.get("query") or {}).get("pages") or {}
        for page in pages.values():
            thumb = (page.get("thumbnail") or {}).get("source", "")
            if _is_allowed_icon_url(thumb):
                return thumb
    except Exception:
        return ""
    return ""


def _extract_initials(game_name: str, tid: str) -> str:
    clean = re.sub(r"[™®©:\-–—/|()\[\]]+", " ", (game_name or "").strip())
    words = [w for w in clean.split() if w and w.lower() not in ("the", "of", "and", "a", "an", "for", "edition", "switch", "nintendo")]
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    if len(words) == 1 and len(words[0]) >= 2:
        return words[0][:2].upper()
    return "S2" if tid.startswith("0400") else "NX"


def render_monogram_svg(tid: str, game_name: str = "") -> bytes:
    is_sw2 = tid.startswith("0400")
    seed = hashlib.sha256(f"{tid}:{game_name}".encode("utf-8")).digest()
    palettes = _SWITCH2_PALETTES if is_sw2 else _SWITCH1_PALETTES
    c1, c2 = palettes[seed[0] % len(palettes)]
    initials = html.escape(_extract_initials(game_name, tid))
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
        "<defs>"
        '<linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">'
        f'<stop offset="0%" stop-color="{c1}"/>'
        f'<stop offset="100%" stop-color="{c2}"/>'
        "</linearGradient>"
        "</defs>"
        '<rect width="64" height="64" rx="14" fill="url(#g)"/>'
        '<rect x="1.5" y="1.5" width="61" height="61" rx="12.5" fill="none" stroke="#ffffff" stroke-opacity="0.22" stroke-width="2"/>'
        '<text x="32" y="40" text-anchor="middle" fill="#ffffff" '
        'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
        f'font-size="24" font-weight="800" letter-spacing="-0.5">{initials}</text>'
        "</svg>"
    )
    return svg.encode("utf-8")


def _is_known_title_id(tid: str) -> bool:
    global _known_tids_cache, _known_tids_ts
    now = time.time()
    with _known_tids_lock:
        if _known_tids_cache and (now - _known_tids_ts) < 60:
            return tid in _known_tids_cache
    known = db.get_all_games()
    if not known:
        return True
    tids = set(known.keys())
    with _known_tids_lock:
        _known_tids_cache = tids
        _known_tids_ts = now
    return tid in tids


def get_game_icon(title_id: str, game_name: str = "") -> tuple[bytes, str, int]:
    """Return (bytes, content_type, cache_max_age_sec) for a game Title ID."""
    tid = (title_id or "").strip().upper()
    if not TITLE_ID_RE.fullmatch(tid):
        return (render_monogram_svg("0100000000000000", game_name), "image/svg+xml; charset=utf-8", 300)

    cached = _read_cached_icon(tid)
    if cached:
        return (cached[0], cached[1], 604800)

    # Prevent bots from triggering external fetches for unknown/random Title IDs
    if not _is_known_title_id(tid):
        return (render_monogram_svg(tid, game_name), "image/svg+xml; charset=utf-8", 3600)

    warm_index_async()

    with _inflight_guard:
        if len(_inflight_locks) > 512:
            _inflight_locks.clear()
        tid_lock = _inflight_locks.setdefault(tid, threading.Lock())

    with tid_lock:
        # Re-check disk cache in case a parallel request for the same game just saved it
        cached = _read_cached_icon(tid)
        if cached:
            return (cached[0], cached[1], 604800)

        if not _is_recent_miss(tid) and _fetch_sem.acquire(timeout=12):
            try:
                with _index_lock:
                    icon_url = _icon_index.get(tid, "")

                # 1) Exact Nintendo eShop icon (Switch 1)
                if icon_url:
                    dl = _download_allowed_image(icon_url)
                    if dl:
                        _save_cached_icon(tid, dl[0], dl[1])
                        return (dl[0], dl[2], 604800)

                # 2) Steam Store artwork fallback (works for Switch 2 & Switch 1 multiplatform)
                steam_url = _lookup_steam_icon_url(game_name)
                if steam_url:
                    dl = _download_allowed_image(steam_url)
                    if dl:
                        _save_cached_icon(tid, dl[0], dl[1])
                        return (dl[0], dl[2], 604800)

                # 3) Wikipedia cover art fallback (Nintendo Switch 2/1 exclusives)
                wiki_url = _lookup_wiki_thumb_url(game_name)
                if wiki_url:
                    dl = _download_allowed_image(wiki_url)
                    if dl:
                        _save_cached_icon(tid, dl[0], dl[1])
                        return (dl[0], dl[2], 604800)

                with _index_lock:
                    ready = _index_loaded
                if ready:
                    _mark_miss(tid)
            finally:
                _fetch_sem.release()

    return (render_monogram_svg(tid, game_name), "image/svg+xml; charset=utf-8", 60)
