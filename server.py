#!/usr/bin/env python3
"""Local HTTP server + background poller for NXNative Commit News."""

import json
import mimetypes
import os
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import db
import github_sync

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DEFAULT_PORT = int(os.environ.get("NXNATIVE_NEWS_PORT", "8765"))
BIND_HOST = os.environ.get("NXNATIVE_NEWS_HOST", "127.0.0.1")

_sync_lock = threading.Lock()
_sync_status = {"running": False, "last_result": None}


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
        settings = db.get_settings()
        try:
            minutes = max(2, int(settings.get("poll_minutes", "10")))
        except ValueError:
            minutes = 10
        time.sleep(minutes * 60)
        run_sync_safe(notify=True)


def build_digest(commits: list[dict], watchlist: list[dict]) -> dict:
    """Summarize unread commits so the user immediately knows what changed since last check."""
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

    def _send_json(self, data: dict | list, status: int = 200) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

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
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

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

            settings = db.get_settings()
            safe_settings = dict(settings)
            safe_settings["has_token"] = bool(settings.get("github_token", "").strip())
            safe_settings.pop("github_token", None)

            self._send_json(
                {
                    "commits": filtered,
                    "digest": digest,
                    "watchlist": watchlist,
                    "settings": safe_settings,
                    "syncing": _sync_status["running"],
                    "last_sync_result": _sync_status["last_result"],
                }
            )
            return

        if path == "/api/games":
            games = list(db.get_all_games().values())
            self._send_json({"games": games})
            return

        if path == "/health":
            self._send_json({"ok": True})
            return

        if path == "/api/watchlist":
            self._send_json({"watchlist": db.get_watchlist()})
            return

        self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        if path == "/api/sync":
            force_games = bool(body.get("force_games", False))
            if force_games:
                github_sync.sync_games_registry(force=True)
                github_sync.reanalyze_all_commits()
            res = run_sync_safe(notify=False, per_page=30)
            self._send_json(res)
            return

        if path == "/api/mark-read":
            shas = body.get("shas")
            count = db.mark_commits_read(shas if isinstance(shas, list) else None)
            self._send_json({"ok": True, "marked": count})
            return

        if path == "/api/mark-unread":
            sha = body.get("sha", "")
            if sha:
                db.mark_commit_unread(sha)
            self._send_json({"ok": True})
            return

        if path == "/api/watchlist":
            label = (body.get("label") or "").strip()
            title_id = (body.get("title_id") or "").strip()
            if not label:
                self._send_json({"ok": False, "error": "Game name is required"}, status=400)
                return
            item = db.add_watchlist_item(label, title_id)
            self._send_json({"ok": True, "item": item})
            return

        if path == "/api/watchlist/delete":
            item_id = body.get("id")
            if item_id is not None:
                db.remove_watchlist_item(int(item_id))
            self._send_json({"ok": True})
            return

        if path == "/api/settings":
            allowed = {"repo", "branch", "github_token", "poll_minutes", "macos_notifications"}
            updates = {}
            for k, v in body.items():
                if k in allowed:
                    if k == "github_token" and v == "__KEEP__":
                        continue
                    updates[k] = str(v).strip()
            if updates:
                db.update_settings(updates)
            self._send_json({"ok": True})
            return

        self.send_error(404, "Unknown API endpoint")


def main() -> None:
    db.init_db()

    # Apply optional environment overrides for server / Docker deployments
    env_updates = {}
    if os.environ.get("GITHUB_TOKEN"):
        env_updates["github_token"] = os.environ["GITHUB_TOKEN"].strip()
    if os.environ.get("NXNATIVE_REPO"):
        env_updates["repo"] = os.environ["NXNATIVE_REPO"].strip()
    if os.environ.get("NXNATIVE_BRANCH"):
        env_updates["branch"] = os.environ["NXNATIVE_BRANCH"].strip()
    if os.environ.get("NXNATIVE_POLL_MINUTES"):
        env_updates["poll_minutes"] = os.environ["NXNATIVE_POLL_MINUTES"].strip()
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

    scheme = "http"
    display_host = "127.0.0.1" if BIND_HOST == "0.0.0.0" else BIND_HOST
    url = f"{scheme}://{display_host}:{port}"
    print(f"NXNative Commit News listening on {BIND_HOST}:{port} ({url})", flush=True)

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
