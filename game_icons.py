"""Lazy-loaded, server-cached Nintendo Switch game icon fetcher with SVG monogram fallback."""

from __future__ import annotations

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
ALLOWED_ICON_HOSTS = frozenset({
    "img-eshop.cdn.nintendo.net",
    "assets.nintendo.com",
    "ec.nintendo.com",
})

MAX_ICON_BYTES = 512 * 1024  # 512 KB cap
INDEX_TTL_SEC = 7 * 86400    # refresh TitleDB icon map weekly
MISS_TTL_SEC = 24 * 3600     # retry unmapped titles daily

_index_lock = threading.Lock()
_icon_index: dict[str, str] = {}
_index_loaded = False
_index_warming = False

# Curated vibrant gradients for fallback monogram badges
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
        if isinstance(data, dict):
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
    global _icon_index, _index_loaded, _index_warming
    try:
        req = urllib.request.Request(
            TITLEDB_URL,
            headers={"User-Agent": "NXNativeNews/1.0"},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read()
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        compact: dict[str, str] = {}
        if isinstance(parsed, dict):
            for entry in parsed.values():
                if not isinstance(entry, dict):
                    continue
                tid = str(entry.get("id") or "").strip().upper()
                icon_url = str(entry.get("iconUrl") or "").strip()
                if TITLE_ID_RE.fullmatch(tid) and _is_allowed_icon_url(icon_url):
                    compact[tid] = icon_url
        if compact:
            tmp = _index_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(compact, f)
            os.replace(tmp, _index_path())
            with _index_lock:
                _icon_index = compact
                _index_loaded = True
    except Exception:
        # Silently degrade to monogram fallback if offline or GitHub unavailable
        pass
    finally:
        with _index_lock:
            _index_warming = False


def warm_index_async() -> None:
    """Load cached TitleDB icon map from disk and refresh in background if stale."""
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


def _is_recent_miss(tid: str) -> bool:
    p = os.path.join(_icons_dir(), f"{tid}.miss")
    if not os.path.isfile(p):
        return False
    try:
        return (time.time() - os.path.getmtime(p)) < MISS_TTL_SEC
    except OSError:
        return False


def _mark_miss(tid: str) -> None:
    p = os.path.join(_icons_dir(), f"{tid}.miss")
    try:
        with open(p, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
    except OSError:
        pass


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
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width="48" height="48">'
        "<defs>"
        f'<linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">'
        f'<stop offset="0%" stop-color="{c1}"/>'
        f'<stop offset="100%" stop-color="{c2}"/>'
        "</linearGradient>"
        "</defs>"
        '<rect width="48" height="48" rx="11" fill="url(#g)"/>'
        '<rect x="1" y="1" width="46" height="46" rx="10" fill="none" stroke="#ffffff" stroke-opacity="0.22" stroke-width="1.5"/>'
        f'<text x="24" y="30" text-anchor="middle" fill="#ffffff" '
        'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
        f'font-size="18" font-weight="800" letter-spacing="-0.5">{initials}</text>'
        "</svg>"
    )
    return svg.encode("utf-8")


def get_game_icon(title_id: str, game_name: str = "") -> tuple[bytes, str, int]:
    """Return (bytes, content_type, cache_max_age_sec) for a game Title ID."""
    tid = (title_id or "").strip().upper()
    if not TITLE_ID_RE.fullmatch(tid):
        return (render_monogram_svg("0100000000000000", game_name), "image/svg+xml; charset=utf-8", 3600)

    cached = _read_cached_icon(tid)
    if cached:
        return (cached[0], cached[1], 604800)

    warm_index_async()

    with _index_lock:
        icon_url = _icon_index.get(tid, "")
        index_ready = _index_loaded

    if icon_url and _is_allowed_icon_url(icon_url) and not _is_recent_miss(tid):
        try:
            req = urllib.request.Request(icon_url, headers={"User-Agent": "NXNativeNews/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read(MAX_ICON_BYTES + 1)
            if len(data) <= MAX_ICON_BYTES:
                detected = _detect_image_type(data)
                if detected:
                    ext, ctype = detected
                    out_path = os.path.join(_icons_dir(), f"{tid}{ext}")
                    tmp_path = out_path + ".tmp"
                    with open(tmp_path, "wb") as f:
                        f.write(data)
                    os.replace(tmp_path, out_path)
                    return (data, ctype, 604800)
        except Exception:
            _mark_miss(tid)

    # Short cache if TitleDB index is still warming up; longer cache once confirmed unmapped
    ttl = 60 if not index_ready else 3600
    return (render_monogram_svg(tid, game_name), "image/svg+xml; charset=utf-8", ttl)
