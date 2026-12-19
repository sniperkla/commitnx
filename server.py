#!/usr/bin/env python3
"""Hardened HTTP server + background poller for NXNative Commit News."""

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

import crypto_util
import db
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

# Sliding-window login rate limiter: ip -> list of failed timestamps
_rate_lock = threading.Lock()
_login_failures: dict[str, list[float]] = {}
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_SEC = 15 * 60


def _check_login_rate_limit(ip: str) -> tuple[bool, int]:
    now = time.time()
    with _rate_lock:
        fails = [t for t in _login_failures.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
        _login_failures[ip] = fails
        if len(fails) >= LOGIN_MAX_FAILS:
            retry_after = max(1, int(LOGIN_WINDOW_SEC - (now - fails[0])))
            return False, retry_after
        return True, 0


def _record_login_failure(ip: str) -> None:
    now = time.time()
    with _rate_lock:
        fails = [t for t in _login_failures.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
        fails.append(now)
        _login_failures[ip] = fails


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


def background_poller() -> None:
    """Periodically check GitHub for new nxnative commits."""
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
    return {
        "unread_count": len(unread),
        "shader_chain_commits": shader_commits,
        "global_impact_commits": global_commits,
        "games_updated": games_updated,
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
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )

    def _send_json(self, data: dict | list, status: int = 200, extra_headers: list[tuple[str, str]] | None = None) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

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

    def _require_auth(self) -> dict | None:
        sess = self._get_current_session()
        if not sess:
            self._send_json({"ok": False, "error": "Login required."}, status=401)
            return None
        csrf_hdr = self.headers.get("X-CSRF-Token", "")
        if not csrf_hdr or not hmac.compare_digest(csrf_hdr, sess["csrf_token"]):
            self._send_json({"ok": False, "error": "Invalid or missing CSRF token."}, status=403)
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
        self.send_response(200)
        self._send_security_headers()
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/health":
            self._send_json({"ok": True})
            return

        if path == "/api/auth/me":
            sess = self._get_current_session()
            self._send_json(
                {
                    "authenticated": bool(sess),
                    "username": sess["username"] if sess else "",
                    "csrf_token": sess["csrf_token"] if sess else "",
                    "needs_setup": not db.has_any_user(),
                    "encryption": "AES-256-GCM" if crypto_util.HAS_AESGCM else "HMAC-Stream (dev)",
                }
            )
            return

        if path == "/api/feed":
            category = qs.get("category", [""])[0]
            game = qs.get("game", [""])[0]
            search = qs.get("search", [""])[0]
            unread_only = qs.get("unread", ["false"])[0].lower() == "true"
            shader_only = qs.get("shader", ["false"])[0].lower() == "true"
            watchlist_only = qs.get("watchlist", ["false"])[0].lower() == "true"

            all_commits = db.get_commits(limit=150)
            watchlist = db.get_watchlist()
            digest = build_digest(all_commits, watchlist)

            filtered = db.get_commits(
                limit=150,
                category=category,
                game=game,
                search=search,
                unread_only=unread_only,
                shader_only=shader_only,
            )

            if watchlist_only and watchlist:
                terms = [(w["query"].lower(), w["title_id"].lower()) for w in watchlist]
                matched = []
                for c in filtered:
                    hay = (
                        c["subject"].lower()
                        + " "
                        + c["summary"].lower()
                        + " "
                        + " ".join((g["name"] + " " + g.get("title_id", "")).lower() for g in c["affected_games"])
                    )
                    if any((tid and tid in hay) or (q and q in hay) for q, tid in terms):
                        matched.append(c)
                filtered = matched

            raw_settings = db.get_settings(decrypt_secrets=True)
            safe_settings = {
                "repo": raw_settings.get("repo", "seedds/nxnative"),
                "branch": raw_settings.get("branch", "main"),
                "poll_minutes": raw_settings.get("poll_minutes", "10"),
                "macos_notifications": raw_settings.get("macos_notifications", "true"),
                "telegram_enabled": raw_settings.get("telegram_enabled", "false"),
                "telegram_mode": raw_settings.get("telegram_mode", "priority"),
                "last_sync": raw_settings.get("last_sync", ""),
                "rate_limit_remaining": raw_settings.get("rate_limit_remaining", ""),
                "has_token": bool(raw_settings.get("github_token", "").strip()),
                "has_telegram_token": bool(raw_settings.get("telegram_bot_token", "").strip()),
                "has_telegram_chat_id": bool(raw_settings.get("telegram_chat_id", "").strip()),
                "telegram_chat_hint": crypto_util.mask_value(raw_settings.get("telegram_chat_id", "").strip()),
                "encryption": "AES-256-GCM" if crypto_util.HAS_AESGCM else "HMAC-Stream (dev)",
            }

            sess = self._get_current_session()
            self._send_json(
                {
                    "commits": filtered,
                    "digest": digest,
                    "watchlist": watchlist,
                    "settings": safe_settings,
                    "auth": {
                        "authenticated": bool(sess),
                        "username": sess["username"] if sess else "",
                        "csrf_token": sess["csrf_token"] if sess else "",
                        "needs_setup": not db.has_any_user(),
                    },
                    "syncing": _sync_status["running"],
                    "last_sync_result": _sync_status["last_result"],
                }
            )
            return

        if path == "/api/games":
            games = list(db.get_all_games().values())
            self._send_json({"games": games})
            return

        if path == "/api/watchlist":
            self._send_json({"watchlist": db.get_watchlist()})
            return

        self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()
        if body is None:
            self._send_json({"ok": False, "error": "Invalid or oversized JSON payload."}, status=400)
            return

        # ---- Auth endpoints ----
        if path == "/api/auth/setup":
            if db.has_any_user():
                self._send_json({"ok": False, "error": "Admin account already exists."}, status=403)
                return
            username = (body.get("username") or "").strip()
            password = body.get("password") or ""
            if not USERNAME_RE.fullmatch(username):
                self._send_json(
                    {"ok": False, "error": "Username must be 3-32 characters (letters, numbers, _, ., -)."},
                    status=400,
                )
                return
            if len(password) < 10:
                self._send_json(
                    {"ok": False, "error": "Password must be at least 10 characters."},
                    status=400,
                )
                return
            user = db.create_user(username, password)
            token, csrf = db.create_session(user["id"])
            self._send_json(
                {"ok": True, "username": user["username"], "csrf_token": csrf},
                extra_headers=[self._session_cookie_header(token)],
            )
            return

        if path == "/api/auth/login":
            ip = self._client_ip()
            allowed, retry_after = _check_login_rate_limit(ip)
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
                _record_login_failure(ip)
                self._send_json({"ok": False, "error": "Invalid username or password."}, status=401)
                return

            _clear_login_failures(ip)
            token, csrf = db.create_session(user["id"])
            self._send_json(
                {"ok": True, "username": user["username"], "csrf_token": csrf},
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

        # ---- Protected Admin Endpoints (require valid session + CSRF token) ----
        if path == "/api/sync":
            if not self._require_auth():
                return
            force_games = bool(body.get("force_games", False))
            if force_games:
                github_sync.sync_games_registry(force=True)
                github_sync.reanalyze_all_commits()
            res = run_sync_safe(notify=False, per_page=30)
            self._send_json(res)
            return

        if path == "/api/mark-read":
            if not self._require_auth():
                return
            shas = body.get("shas")
            count = db.mark_commits_read(shas if isinstance(shas, list) else None)
            self._send_json({"ok": True, "marked": count})
            return

        if path == "/api/mark-unread":
            if not self._require_auth():
                return
            sha = (body.get("sha") or "").strip()
            if sha:
                db.mark_commit_unread(sha)
            self._send_json({"ok": True})
            return

        if path == "/api/watchlist":
            if not self._require_auth():
                return
            label = (body.get("label") or "").strip()[:120]
            title_id = (body.get("title_id") or "").strip()[:24]
            if not label:
                self._send_json({"ok": False, "error": "Game name is required."}, status=400)
                return
            item = db.add_watchlist_item(label, title_id)
            self._send_json({"ok": True, "item": item})
            return

        if path == "/api/watchlist/delete":
            if not self._require_auth():
                return
            item_id = body.get("id")
            if item_id is not None:
                db.remove_watchlist_item(int(item_id))
            self._send_json({"ok": True})
            return

        if path == "/api/settings":
            if not self._require_auth():
                return
            allowed = {
                "repo",
                "branch",
                "github_token",
                "poll_minutes",
                "macos_notifications",
                "telegram_enabled",
                "telegram_mode",
                "telegram_bot_token",
                "telegram_chat_id",
            }
            updates = {}
            for k, v in body.items():
                if k not in allowed:
                    continue
                val = str(v).strip()
                if k in ("github_token", "telegram_bot_token", "telegram_chat_id") and val == "__KEEP__":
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
                if k == "telegram_mode" and val not in ("priority", "all"):
                    val = "priority"
                updates[k] = val

            if updates:
                db.update_settings(updates)
            self._send_json({"ok": True})
            return

        if path == "/api/telegram/test":
            if not self._require_auth():
                return
            s = db.get_settings(decrypt_secrets=True)
            bot_token = (body.get("telegram_bot_token") or "").strip()
            chat_id = (body.get("telegram_chat_id") or "").strip()
            if not bot_token or bot_token == "__KEEP__":
                bot_token = s.get("telegram_bot_token", "")
            if not chat_id or chat_id == "__KEEP__":
                chat_id = s.get("telegram_chat_id", "")

            ok, msg = telegram_notify.send_telegram_message(
                bot_token,
                chat_id,
                "✅ <b>NXNative News</b> Telegram alert connected!\nYour bot token &amp; chat ID are stored encrypted at rest.",
            )
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        self.send_error(404, "Unknown API endpoint")


def main() -> None:
    db.init_db()

    # Bootstrap admin user from env vars if provided and no user exists yet
    env_user = os.environ.get("ADMIN_USERNAME", "").strip()
    env_pass = os.environ.get("ADMIN_PASSWORD", "")
    if env_user and env_pass:
        db.ensure_env_admin(env_user, env_pass)

    # Apply optional environment overrides (secrets are encrypted automatically by db.update_settings)
    env_updates = {}
    for env_k, db_k in (
        ("GITHUB_TOKEN", "github_token"),
        ("TELEGRAM_BOT_TOKEN", "telegram_bot_token"),
        ("TELEGRAM_CHAT_ID", "telegram_chat_id"),
        ("NXNATIVE_REPO", "repo"),
        ("NXNATIVE_BRANCH", "branch"),
        ("NXNATIVE_POLL_MINUTES", "poll_minutes"),
    ):
        val = os.environ.get(env_k, "").strip()
        if val:
            env_updates[db_k] = val
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
        env_updates.setdefault("telegram_enabled", "true")
    if env_updates:
        db.update_settings(env_updates)

    poller = threading.Thread(target=background_poller, daemon=True)
    poller.start()

    port = DEFAULT_PORT
    server = None
    for candidate in range(port, port + 10):
        try:
            server = ThreadingHTTPServer((BIND_HOST, candidate), NewsHandler)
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
