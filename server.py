#!/usr/bin/env python3
"""Multi-user, security-hardened HTTP server + shared background poller for NXNative Commit News."""

import gzip
import hashlib
import hmac
import http.cookies
import json
import mimetypes
import os
import re
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import ai_summary
import crypto_util
import db
import game_icons
import github_sync
import telegram_notify

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DEFAULT_PORT = int(os.environ.get("NXNATIVE_NEWS_PORT", "8765"))
BIND_HOST = os.environ.get("NXNATIVE_NEWS_HOST", "127.0.0.1")

SESSION_COOKIE = "nxnews_session"
MAX_BODY_BYTES = 64 * 1024
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]{1,100}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")

_sync_lock = threading.Lock()
_sync_status = {"running": False, "last_result": None}

# Sliding-window rate limiters (per IP)
_rate_lock = threading.Lock()
_login_failures: dict[str, list[float]] = {}
_register_attempts: dict[str, list[float]] = {}
_history_requests: dict[str, list[float]] = {}
_ai_requests: dict[str, list[float]] = {}
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_SEC = 15 * 60
REGISTER_MAX_ATTEMPTS = 5
REGISTER_WINDOW_SEC = 60 * 60
HISTORY_MAX_REQS = 15
HISTORY_WINDOW_SEC = 60
AI_MAX_REQS = 10
AI_WINDOW_SEC = 60


def _check_rate_limit(store: dict[str, list[float]], ip: str, limit: int, window: int) -> tuple[bool, int]:
    now = time.time()
    with _rate_lock:
        events = [t for t in store.get(ip, []) if now - t < window]
        store[ip] = events
        if len(events) >= limit:
            retry_after = max(1, int(window - (now - events[0])))
            return False, retry_after
        return True, 0


def _record_rate_event(store: dict[str, list[float]], ip: str, window: int) -> None:
    now = time.time()
    with _rate_lock:
        events = [t for t in store.get(ip, []) if now - t < window]
        events.append(now)
        store[ip] = events


def _clear_login_failures(ip: str) -> None:
    with _rate_lock:
        _login_failures.pop(ip, None)


def run_sync_safe(notify: bool = False, per_page: int = 30) -> dict:
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "already_running": True}
    _sync_status["running"] = True
    try:
        res = github_sync.sync_commits(per_page=per_page, notify=notify)
        _sync_status["last_result"] = res
        return res
    finally:
        _sync_status["running"] = False
        _sync_lock.release()


def start_sync_background(notify: bool = False, per_page: int = 30, force_games: bool = False) -> dict:
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "already_running": True, "syncing": True}
    _sync_status["running"] = True

    def _worker() -> None:
        try:
            if force_games:
                github_sync.sync_games_registry(force=True)
                github_sync.reanalyze_all_commits()
            res = github_sync.sync_commits(per_page=per_page, notify=notify)
            _sync_status["last_result"] = res
        except Exception as e:
            _sync_status["last_result"] = {"ok": False, "error": str(e)}
        finally:
            _sync_status["running"] = False
            _sync_lock.release()

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "started": True, "syncing": True}


def start_backfill_background(days: int = 7) -> dict:
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "already_running": True, "syncing": True}
    _sync_status["running"] = True

    def _worker() -> None:
        try:
            res = github_sync.backfill_commits(days=days)
            _sync_status["last_result"] = res
        except Exception as e:
            _sync_status["last_result"] = {"ok": False, "error": str(e)}
        finally:
            _sync_status["running"] = False
            _sync_lock.release()

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "started": True, "syncing": True}


def background_poller() -> None:
    """Single shared background poller for all users (saves GitHub API quota)."""
    time.sleep(1.0)
    run_sync_safe(notify=False)

    while True:
        settings = db.get_settings(decrypt_secrets=False)
        try:
            minutes = max(2, int(settings.get("poll_minutes", "10")))
        except ValueError:
            minutes = 10
        time.sleep(minutes * 60)
        run_sync_safe(notify=True)


def build_digest(commits: list[dict], watchlist: list[dict]) -> dict:
    unread = [c for c in commits if not c["is_read"]]
    games_map: dict[str, dict] = {}
    new_games_map: dict[str, dict] = {}
    shader_commits = 0
    global_commits = 0
    watchlist_hits: list[dict] = []

    watch_terms = [
        (w["label"], w["query"].lower(), w["title_id"].lower())
        for w in watchlist
    ]

    for c in unread:
        if c["shader_chain_changed"]:
            shader_commits += 1
        if c["is_global_impact"]:
            global_commits += 1
        for g in c["affected_games"]:
            key = g.get("title_id") or g["name"]
            if key not in games_map:
                games_map[key] = {
                    "name": g["name"],
                    "title_id": g.get("title_id", ""),
                    "platform": g.get("platform", "Switch"),
                    "count": 0,
                }
            games_map[key]["count"] += 1
            if g.get("is_new") and key not in new_games_map:
                new_games_map[key] = {
                    "name": g["name"],
                    "title_id": g.get("title_id", ""),
                    "platform": g.get("platform", "Switch"),
                }

        haystack = (
            c["subject"].lower()
            + " "
            + c["summary"].lower()
            + " "
            + " ".join((g["name"] + " " + g.get("title_id", "")).lower() for g in c["affected_games"])
        )
        for label, q, tid in watch_terms:
            if (tid and tid in haystack) or (q and q in haystack):
                watchlist_hits.append({"game": label, "sha": c["short_sha"], "headline": c["headline"]})

    games_updated = sorted(games_map.values(), key=lambda x: (-x["count"], x["name"]))
    new_games_added = sorted(new_games_map.values(), key=lambda x: x["name"])
    return {
        "unread_count": len(unread),
        "shader_chain_commits": shader_commits,
        "global_impact_commits": global_commits,
        "games_updated": games_updated,
        "new_games_added": new_games_added,
        "watchlist_hits": watchlist_hits,
    }


class NewsHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(format, *args)

    def _client_ip(self) -> str:
        real_ip = self.headers.get("X-Real-IP", "").strip()
        if real_ip:
            return real_ip
        xff = self.headers.get("X-Forwarded-For", "").strip()
        if xff:
            return xff.split(",")[0].strip()
        return self.client_address[0] if self.client_address else "unknown"

    def _is_https(self) -> bool:
        mode = os.environ.get("NXNATIVE_SECURE_COOKIES", "auto").strip().lower()
        if mode in ("1", "true", "yes"):
            return True
        if mode in ("0", "false", "no"):
            return False
        if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            return True
        if '"https"' in self.headers.get("CF-Visitor", "").lower():
            return True
        return False

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; script-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )

    def _request_host(self) -> str:
        fwd = (self.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
        raw = fwd or (self.headers.get("Host") or "").strip()
        return raw.split(":")[0].lower()

    def _is_same_origin_header(self, url_value: str) -> bool:
        if not url_value:
            return False
        try:
            hdr_host = (urllib.parse.urlparse(url_value).hostname or "").lower()
        except Exception:
            return False
        req_host = self._request_host()
        return bool(hdr_host and req_host and hdr_host == req_host)

    def _require_internal_api(self, is_icon: bool = False) -> bool:
        """Block direct browser visits, curl, and cross-site calls to /api/*."""
        fetch_mode = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower()
        fetch_dest = (self.headers.get("Sec-Fetch-Dest") or "").strip().lower()
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        origin = (self.headers.get("Origin") or "").strip()
        referer = (self.headers.get("Referer") or "").strip()

        # Never allow direct browser address-bar navigation or cross-site requests
        if fetch_mode == "navigate" or fetch_dest == "document":
            self._send_json({"ok": False, "error": "Forbidden: internal webapp API only."}, status=403)
            return False
        if fetch_site and fetch_site != "same-origin":
            self._send_json({"ok": False, "error": "Forbidden: same-origin requests only."}, status=403)
        if origin and not self._is_same_origin_header(origin):
            self._send_json({"ok": False, "error": "Forbidden: origin mismatch."}, status=403)
        if referer and not self._is_same_origin_header(referer):
            self._send_json({"ok": False, "error": "Forbidden: referer mismatch."}, status=403)

        if is_icon:
            # <img> tags cannot send custom headers; require browser same-origin signal or Referer
            if fetch_site == "same-origin" or (referer and self._is_same_origin_header(referer)):
                return True
            self._send_json({"ok": False, "error": "Forbidden: internal webapp asset only."}, status=403)
            return False

        # All JSON /api/* endpoints require custom webapp header + server-signed page token
        if self.headers.get("X-Requested-With", "").strip() != "NXNativeWebApp":
            self._send_json({"ok": False, "error": "Forbidden: internal webapp API only."}, status=403)
            return False

        token = (self.headers.get("X-App-Token") or "").strip()
        valid, expired = crypto_util.verify_webapp_token(token)
        if not valid:
            payload = {"ok": False, "error": "Forbidden: internal webapp API only."}
            if expired:
                payload["code"] = "TOKEN_EXPIRED"
                payload["error"] = "Webapp token expired. Refreshing…"
            self._send_json(payload, status=403)
            return False

        return True

    def _accepts_gzip(self) -> bool:
        return "gzip" in self.headers.get("Accept-Encoding", "").lower()

    def _write_safe(self, data: bytes) -> None:
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_json(
        self,
        data: dict | list,
        status: int = 200,
        extra_headers: list[tuple[str, str]] | None = None,
        use_etag: bool = False,
    ) -> None:
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        etag = f'"{hashlib.sha256(body).hexdigest()[:20]}"' if use_etag else ""
        if use_etag and self.headers.get("If-None-Match", "").strip() == etag:
            self.send_response(304)
            self._send_security_headers()
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, no-cache")
            self.end_headers()
            return

        compressed = False
        if len(body) > 1024 and self._accepts_gzip():
            body = gzip.compress(body, compresslevel=5)
            compressed = True

        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        if use_etag:
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, no-cache")
        else:
            self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self._write_safe(body)

    def _read_json_body(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            return None
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    def _get_session_token(self) -> str:
        cookie_hdr = self.headers.get("Cookie", "")
        if not cookie_hdr:
            return ""
        c = http.cookies.SimpleCookie()
        try:
            c.load(cookie_hdr)
        except Exception:
            return ""
        morsel = c.get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _get_current_session(self) -> dict | None:
        return db.get_session(self._get_session_token())

    def _require_auth(self, admin_only: bool = False) -> dict | None:
        sess = self._get_current_session()
        if not sess:
            self._send_json({"ok": False, "error": "Please sign in first."}, status=401)
            return None
        csrf_hdr = self.headers.get("X-CSRF-Token", "")
        if not csrf_hdr or not hmac.compare_digest(csrf_hdr, sess["csrf_token"]):
            self._send_json({"ok": False, "error": "Invalid or missing CSRF token."}, status=403)
            return None
        if admin_only and sess.get("role") != "admin":
            self._send_json({"ok": False, "error": "Admin permission required for global server settings."}, status=403)
            return None
        return sess

    def _session_cookie_header(self, token: str, clear: bool = False) -> tuple[str, str]:
        parts = [f"{SESSION_COOKIE}={'deleted' if clear else token}", "Path=/", "HttpOnly", "SameSite=Lax"]
        if clear:
            parts.append("Max-Age=0")
        else:
            parts.append(f"Max-Age={db.SESSION_TTL_DAYS * 86400}")
        if self._is_https():
            parts.append("Secure")
        return ("Set-Cookie", "; ".join(parts))

    def _serve_static(self, rel_path: str) -> None:
        if rel_path in ("", "/"):
            rel_path = "index.html"
        rel_path = rel_path.lstrip("/")
        full_path = os.path.normpath(os.path.join(STATIC_DIR, rel_path))
        if not full_path.startswith(STATIC_DIR) or not os.path.isfile(full_path):
            self.send_error(404, "Not Found")
            return
        ctype, _ = mimetypes.guess_type(full_path)
        with open(full_path, "rb") as f:
            data = f.read()
        is_index = rel_path == "index.html"
        if is_index:
            token = crypto_util.issue_webapp_token()
            data = data.replace(b"__NX_APP_TOKEN__", token.encode("ascii"))
        self.send_response(200)
        self._send_security_headers()
        ctype = ctype or "application/octet-stream"
        is_text = ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml")
        if is_text:
            ctype = f"{ctype}; charset=utf-8"
        compressed = False
        if is_text and len(data) > 1024 and self._accepts_gzip():
            data = gzip.compress(data, compresslevel=5)
            compressed = True
        self.send_header("Content-Type", ctype)
        if compressed:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store" if is_index else "no-cache, must-revalidate")
        self.end_headers()
        self._write_safe(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/health":
            self._send_json({"ok": True})
            return

        if path.startswith("/api/game-icon/"):
            if not self._require_internal_api(is_icon=True):
                return
            tid = path[len("/api/game-icon/"):].strip()
            qs = urllib.parse.parse_qs(parsed.query)
            game_name = (qs.get("n", [""])[0] or "")[:80]
            data, ctype, max_age = game_icons.get_game_icon(tid, game_name=game_name)
            self.send_response(200)
            self._send_security_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", f"private, max-age={max_age}")
            self.end_headers()
            self._write_safe(data)
            return

        if path.startswith("/api/"):
            if not self._require_internal_api(is_icon=False):
                return

        if path == "/api/auth/me":
            sess = self._get_current_session()
            self._send_json(
                {
                    "authenticated": bool(sess),
                    "username": sess["username"] if sess else "",
                    "role": sess.get("role", "user") if sess else "",
                    "csrf_token": sess["csrf_token"] if sess else "",
                    "encryption": "AES-256-GCM" if crypto_util.HAS_AESGCM else "HMAC-Stream (dev)",
                }
            )
            return

        if path == "/api/feed":
            sess = self._get_current_session()
            uid = sess["user_id"] if sess else None

            commits = db.get_commits(limit=250, user_id=uid, include_files=False)
            watchlist = db.get_watchlist(uid)
            digest = build_digest(commits, watchlist)

            raw_settings = db.get_settings(decrypt_secrets=True)
            user_tg = db.get_user_telegram(uid, decrypt=True) if uid else {
                "enabled": False,
                "mode": "priority",
                "has_token": False,
                "has_chat_id": False,
                "chat_hint": "",
            }

            safe_settings = {
                "repo": raw_settings.get("repo", "seedds/nxnative"),
                "branch": raw_settings.get("branch", "main"),
                "poll_minutes": raw_settings.get("poll_minutes", "10"),
                "last_sync": raw_settings.get("last_sync", ""),
                "last_games_sync": raw_settings.get("last_games_sync", ""),
                "games_count": db.get_games_count(),
                "rate_limit_remaining": raw_settings.get("rate_limit_remaining", ""),
                "has_token": bool(raw_settings.get("github_token", "").strip()),
                "encryption": "AES-256-GCM" if crypto_util.HAS_AESGCM else "HMAC-Stream (dev)",
            }

            safe_telegram = {
                "enabled": bool(user_tg["enabled"]),
                "mode": user_tg["mode"],
                "has_token": bool(user_tg["has_token"]),
                "has_chat_id": bool(user_tg["has_chat_id"]),
                "chat_hint": user_tg["chat_hint"],
            }

            user_ai = db.get_user_ai_settings(uid, decrypt=True) if uid else {
                "provider": "openrouter",
                "endpoint": "https://openrouter.ai/api/v1/chat/completions",
                "model": "openrouter/free",
                "has_key": False,
                "key_hint": "",
            }
            ai_key_opt = bool(ai_summary.AI_PRESETS.get(user_ai["provider"], {}).get("key_optional"))
            safe_ai = {
                "provider": user_ai["provider"],
                "endpoint": user_ai["endpoint"],
                "model": user_ai["model"],
                "has_key": bool(user_ai["has_key"]),
                "key_hint": user_ai["key_hint"],
                "configured": bool(user_ai["endpoint"] and user_ai["model"] and (user_ai["has_key"] or ai_key_opt)),
            }

            self._send_json(
                {
                    "commits": commits,
                    "digest": digest,
                    "watchlist": watchlist,
                    "settings": safe_settings,
                    "telegram": safe_telegram,
                    "ai": safe_ai,
                    "auth": {
                        "authenticated": bool(sess),
                        "username": sess["username"] if sess else "",
                        "role": sess.get("role", "user") if sess else "",
                    "csrf_token": sess["csrf_token"] if sess else "",
                    },
                    "syncing": _sync_status["running"],
                    "last_sync_result": _sync_status["last_result"],
                },
                use_etag=True,
            )
            return

        if path.startswith("/api/commit/") and path.endswith("/files"):
            sha = path[len("/api/commit/"):-len("/files")].strip()
            if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
                self._send_json({"ok": False, "error": "Invalid commit SHA."}, status=400)
                return
            data = db.get_commit_files(sha)
            if not data:
                self._send_json({"ok": False, "error": "Commit not found."}, status=404)
                return
            self._send_json({"ok": True, **data}, use_etag=True)
            return

        if path == "/api/games":
            games = list(db.get_all_games().values())
            self._send_json({"games": games}, use_etag=True)
            return

        if path.startswith("/api/game-history/"):
            ip = self._client_ip()
            allowed, retry_after = _check_rate_limit(_history_requests, ip, HISTORY_MAX_REQS, HISTORY_WINDOW_SEC)
            if not allowed:
                self._send_json(
                    {"ok": False, "error": f"Rate limit reached. Try again in {retry_after}s.", "commits": []},
                    status=429,
                    extra_headers=[("Retry-After", str(retry_after))],
                )
                return
            _record_rate_event(_history_requests, ip, HISTORY_WINDOW_SEC)
            tid = path[len("/api/game-history/"):].strip()
            res = github_sync.fetch_game_history(tid, limit=30)
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if path == "/api/watchlist":
            sess = self._get_current_session()
            self._send_json({"watchlist": db.get_watchlist(sess["user_id"] if sess else None)})
            return

        self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/"):
            if not self._require_internal_api(is_icon=False):
                return
        body = self._read_json_body()
        if body is None:
            self._send_json({"ok": False, "error": "Invalid or oversized JSON payload."}, status=400)
            return

        # ---- Multi-user Sign Up & Login ----
        if path in ("/api/auth/register", "/api/auth/setup"):
            ip = self._client_ip()
            allowed, retry_after = _check_rate_limit(_register_attempts, ip, REGISTER_MAX_ATTEMPTS, REGISTER_WINDOW_SEC)
            if not allowed:
                self._send_json(
                    {"ok": False, "error": f"Too many sign-up attempts. Try again in {retry_after}s."},
                    status=429,
                    extra_headers=[("Retry-After", str(retry_after))],
                )
                return

            username = (body.get("username") or "").strip()
            password = body.get("password") or ""
            if not USERNAME_RE.fullmatch(username):
                self._send_json(
                    {"ok": False, "error": "Username must be 3-32 characters (letters, numbers, _, ., -)."},
                    status=400,
                )
                return
            if len(password) < 8:
                self._send_json(
                    {"ok": False, "error": "Password must be at least 8 characters."},
                    status=400,
                )
                return
            if db.user_exists(username):
                self._send_json({"ok": False, "error": "That username is already taken."}, status=409)
                return

            _record_rate_event(_register_attempts, ip, REGISTER_WINDOW_SEC)
            user = db.create_user(username, password)
            token, csrf = db.create_session(user["id"])
            self._send_json(
                {"ok": True, "username": user["username"], "role": user["role"], "csrf_token": csrf},
                extra_headers=[self._session_cookie_header(token)],
            )
            return

        if path == "/api/auth/login":
            ip = self._client_ip()
            allowed, retry_after = _check_rate_limit(_login_failures, ip, LOGIN_MAX_FAILS, LOGIN_WINDOW_SEC)
            if not allowed:
                self._send_json(
                    {"ok": False, "error": f"Too many login attempts. Try again in {retry_after}s."},
                    status=429,
                    extra_headers=[("Retry-After", str(retry_after))],
                )
                return

            username = (body.get("username") or "").strip()
            password = body.get("password") or ""
            user = db.authenticate_user(username, password)
            if not user:
                _record_rate_event(_login_failures, ip, LOGIN_WINDOW_SEC)
                self._send_json({"ok": False, "error": "Invalid username or password."}, status=401)
                return

            _clear_login_failures(ip)
            token, csrf = db.create_session(user["id"])
            self._send_json(
                {"ok": True, "username": user["username"], "role": user["role"], "csrf_token": csrf},
                extra_headers=[self._session_cookie_header(token)],
            )
            return

        if path == "/api/auth/logout":
            if not self._require_auth():
                return
            db.delete_session(self._get_session_token())
            self._send_json(
                {"ok": True},
                extra_headers=[self._session_cookie_header("", clear=True)],
            )
            return

        # ---- Per-User Protected Endpoints ----
        if path == "/api/mark-read":
            sess = self._require_auth()
            if not sess:
                return
            shas = body.get("shas")
            count = db.mark_commits_read(sess["user_id"], shas if isinstance(shas, list) else None)
            self._send_json({"ok": True, "marked": count})
            return

        if path == "/api/mark-unread":
            sess = self._require_auth()
            if not sess:
                return
            sha = (body.get("sha") or "").strip()
            if sha:
                db.mark_commit_unread(sess["user_id"], sha)
            self._send_json({"ok": True})
            return

        if path == "/api/watchlist":
            sess = self._require_auth()
            if not sess:
                return
            label = (body.get("label") or "").strip()[:120]
            title_id = (body.get("title_id") or "").strip()[:24]
            if not label:
                self._send_json({"ok": False, "error": "Game name is required."}, status=400)
                return
            item = db.add_watchlist_item(sess["user_id"], label, title_id)
            self._send_json({"ok": True, "item": item})
            return

        if path == "/api/watchlist/delete":
            sess = self._require_auth()
            if not sess:
                return
            item_id = body.get("id")
            if item_id is not None:
                db.remove_watchlist_item(sess["user_id"], int(item_id))
            self._send_json({"ok": True})
            return

        if path == "/api/telegram/settings":
            sess = self._require_auth()
            if not sess:
                return
            enabled = str(body.get("enabled", "false")).lower() in ("true", "1", "yes")
            mode = str(body.get("mode", "priority")).strip().lower()
            bot_token = body.get("bot_token")
            chat_id = body.get("chat_id")
            if bot_token == "__KEEP__":
                bot_token = None
            elif bot_token is not None:
                bot_token = str(bot_token).strip()
            if chat_id == "__KEEP__":
                chat_id = None
            elif chat_id is not None:
                chat_id = str(chat_id).strip()

            db.update_user_telegram(sess["user_id"], enabled=enabled, mode=mode, bot_token=bot_token, chat_id=chat_id)
            self._send_json({"ok": True})
            return

        if path == "/api/telegram/test":
            sess = self._require_auth()
            if not sess:
                return
            cur = db.get_user_telegram(sess["user_id"], decrypt=True)
            bot_token = (body.get("bot_token") or "").strip()
            chat_id = (body.get("chat_id") or "").strip()
            if not bot_token or bot_token == "__KEEP__":
                bot_token = cur["bot_token"]
            if not chat_id or chat_id == "__KEEP__":
                chat_id = cur["chat_id"]

            ok, msg = telegram_notify.send_telegram_message(
                bot_token,
                chat_id,
                f"✅ <b>NXNative News</b> Telegram alert connected for <b>{sess['username']}</b>!\n"
                "Your bot token &amp; chat ID are stored encrypted at rest.",
            )
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        if path == "/api/ai/settings":
            sess = self._require_auth()
            if not sess:
                return
            provider = str(body.get("provider") or "openrouter").strip().lower()
            if provider not in ai_summary.AI_PRESETS:
                provider = "custom"
            endpoint_raw = str(body.get("endpoint") or "").strip()
            model = str(body.get("model") or "").strip()[:120]
            api_key = body.get("api_key")
            if api_key == "__KEEP__":
                api_key = None
            elif api_key is not None:
                api_key = str(api_key).strip()

            if endpoint_raw:
                ok_url, norm_or_err = ai_summary.validate_endpoint_url(endpoint_raw)
                if not ok_url:
                    self._send_json({"ok": False, "error": norm_or_err}, status=400)
                    return
                endpoint_clean = norm_or_err
            else:
                endpoint_clean = ""

            db.update_user_ai_settings(
                sess["user_id"],
                provider=provider,
                endpoint=endpoint_clean,
                model=model,
                api_key=api_key,
            )
            self._send_json({"ok": True})
            return

        if path == "/api/ai/test":
            sess = self._require_auth()
            if not sess:
                return
            cur = db.get_user_ai_settings(sess["user_id"], decrypt=True)
            provider = str(body.get("provider") or cur["provider"] or "openrouter").strip().lower()
            endpoint = str(body.get("endpoint") or cur["endpoint"] or "").strip()
            model = str(body.get("model") or cur["model"] or "").strip()
            api_key = (body.get("api_key") or "").strip()
            if not api_key or api_key == "__KEEP__":
                api_key = cur["api_key"]
            ok, msg = ai_summary.test_ai_connection(endpoint, api_key, model, provider=provider)
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        if path.startswith("/api/game-ai-summary/"):
            sess = self._require_auth()
            if not sess:
                return
            ip = self._client_ip()
            allowed, retry_after = _check_rate_limit(_ai_requests, ip, AI_MAX_REQS, AI_WINDOW_SEC)
            if not allowed:
                self._send_json(
                    {"ok": False, "error": f"AI summary rate limit reached. Try again in {retry_after}s."},
                    status=429,
                    extra_headers=[("Retry-After", str(retry_after))],
                )
                return
            _record_rate_event(_ai_requests, ip, AI_WINDOW_SEC)
            tid = path[len("/api/game-ai-summary/"):].strip()
            force = bool(body.get("force", False))
            device_info = body.get("device_info") if isinstance(body.get("device_info"), dict) else None
            ai_cfg = db.get_user_ai_settings(sess["user_id"], decrypt=True)
            res = ai_summary.summarize_game(
                sess["user_id"], tid, ai_cfg, force_refresh=force, device_info=device_info
            )
            status_code = 200 if res.get("ok") else (400 if res.get("code") == "AI_NOT_CONFIGURED" else 502)
            self._send_json(res, status=status_code)
            return

        # ---- Shared Repo Sync & Admin Settings ----
        if path == "/api/sync":
            force_games = bool(body.get("force_games", False))
            sess = self._require_auth(admin_only=force_games)
            if not sess:
                return
            res = start_sync_background(notify=False, per_page=30, force_games=force_games)
            self._send_json(res, status=202)
            return

        if path == "/api/backfill":
            sess = self._require_auth(admin_only=True)
            if not sess:
                return
            try:
                days = max(1, min(int(body.get("days", 7)), 30))
            except (ValueError, TypeError):
                days = 7
            res = start_backfill_background(days=days)
            self._send_json(res, status=202)
            return

        if path == "/api/settings":
            sess = self._require_auth(admin_only=True)
            if not sess:
                return
            allowed = {"repo", "branch", "github_token", "poll_minutes"}
            updates = {}
            for k, v in body.items():
                if k not in allowed:
                    continue
                val = str(v).strip()
                if k == "github_token" and val == "__KEEP__":
                    continue
                if k == "repo" and not REPO_RE.fullmatch(val):
                    self._send_json({"ok": False, "error": "Invalid GitHub repo format (owner/name)."}, status=400)
                    return
                if k == "branch" and not BRANCH_RE.fullmatch(val):
                    self._send_json({"ok": False, "error": "Invalid branch name."}, status=400)
                    return
                if k == "poll_minutes":
                    try:
                        mins = int(val)
                        if not (2 <= mins <= 120):
                            raise ValueError
                        val = str(mins)
                    except ValueError:
                        self._send_json({"ok": False, "error": "Poll interval must be 2-120 minutes."}, status=400)
                        return
                updates[k] = val
            if updates:
                db.update_settings(updates)
            self._send_json({"ok": True})
            return

        self.send_error(404, "Unknown API endpoint")


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """Suppress noisy tracebacks when clients or reverse proxies disconnect mid-response."""

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


def main() -> None:
    db.init_db()
    if db.get_settings(decrypt_secrets=False).get("migrated_new_game_v1") != "1":
        github_sync.reanalyze_all_commits()
        db.update_settings({"migrated_new_game_v1": "1"})

    env_user = os.environ.get("ADMIN_USERNAME", "").strip()
    env_pass = os.environ.get("ADMIN_PASSWORD", "")
    if env_user and env_pass:
        db.ensure_env_admin(env_user, env_pass)

    env_updates = {}
    for env_k, db_k in (
        ("GITHUB_TOKEN", "github_token"),
        ("NXNATIVE_REPO", "repo"),
        ("NXNATIVE_BRANCH", "branch"),
        ("NXNATIVE_POLL_MINUTES", "poll_minutes"),
    ):
        val = os.environ.get(env_k, "").strip()
        if val:
            env_updates[db_k] = val
    if env_updates:
        db.update_settings(env_updates)

    game_icons.warm_index_async()
    poller = threading.Thread(target=background_poller, daemon=True)
    poller.start()

    port = DEFAULT_PORT
    server = None
    for candidate in range(port, port + 10):
        try:
            server = QuietThreadingHTTPServer((BIND_HOST, candidate), NewsHandler)
            port = candidate
            break
        except OSError:
            continue

    if server is None:
        print("Could not bind to a local port.", file=sys.stderr)
        sys.exit(1)

    enc_label = "AES-256-GCM" if crypto_util.HAS_AESGCM else "HMAC-Stream (dev)"
    scheme = "http"
    display_host = "127.0.0.1" if BIND_HOST == "0.0.0.0" else BIND_HOST
    url = f"{scheme}://{display_host}:{port}"
    print(f"NXNative Commit News listening on {BIND_HOST}:{port} ({url}) [encryption: {enc_label}]", flush=True)

    no_browser = (
        "--no-browser" in sys.argv
        or os.environ.get("NXNATIVE_NEWS_NO_BROWSER", "").lower() in ("1", "true", "yes")
        or (sys.platform != "darwin" and not os.environ.get("DISPLAY"))
    )
    if not no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down NXNative Commit News.")
        server.shutdown()


if __name__ == "__main__":
    main()
