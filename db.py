"""SQLite persistence layer with encrypted secrets & authenticated sessions for NXNative Commit News."""

import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import crypto_util

DB_PATH = os.environ.get(
    "NXNATIVE_NEWS_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "nxnative_news.db"),
)
_lock = threading.RLock()

SECRET_SETTINGS = {"github_token", "telegram_bot_token", "telegram_chat_id"}
SESSION_TTL_DAYS = 7


def get_conn() -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(DB_PATH))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS games (
                    title_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    platform TEXT DEFAULT 'Switch',
                    raw_header TEXT DEFAULT '',
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS commits (
                    sha TEXT PRIMARY KEY,
                    short_sha TEXT NOT NULL,
                    author TEXT NOT NULL,
                    author_avatar TEXT DEFAULT '',
                    date TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body TEXT DEFAULT '',
                    html_url TEXT NOT NULL,
                    files_json TEXT DEFAULT '[]',
                    details_fetched INTEGER DEFAULT 0,
                    category TEXT DEFAULT 'Core',
                    headline TEXT DEFAULT '',
                    summary TEXT DEFAULT '',
                    affected_games_json TEXT DEFAULT '[]',
                    shader_chain_changed INTEGER DEFAULT 0,
                    is_global_impact INTEGER DEFAULT 0,
                    is_read INTEGER DEFAULT 0,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_commits_date ON commits(date DESC);

                CREATE TABLE IF NOT EXISTS watchlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query TEXT UNIQUE NOT NULL,
                    label TEXT NOT NULL,
                    title_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    csrf_token TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                """
            )
            defaults = {
                "repo": "seedds/nxnative",
                "branch": "main",
                "github_token": "",
                "telegram_enabled": "false",
                "telegram_mode": "priority",
                "telegram_bot_token": "",
                "telegram_chat_id": "",
                "poll_minutes": "10",
                "macos_notifications": "true",
                "last_sync": "",
                "last_games_sync": "",
                "rate_limit_remaining": "",
                "rate_limit_reset": "",
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (k, v),
                )

            # Auto-encrypt any legacy plaintext secrets in SQLite
            for skey in SECRET_SETTINGS:
                row = conn.execute("SELECT value FROM settings WHERE key = ?", (skey,)).fetchone()
                if row and row["value"] and not row["value"].startswith("enc:v1:"):
                    enc = crypto_util.encrypt_secret(row["value"], aad=skey)
                    conn.execute("UPDATE settings SET value = ? WHERE key = ?", (enc, skey))

            conn.commit()
        finally:
            conn.close()


def get_settings(decrypt_secrets: bool = True) -> dict:
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            out = {}
            for r in rows:
                k, v = r["key"], r["value"]
                if k in SECRET_SETTINGS and decrypt_secrets and v:
                    try:
                        out[k] = crypto_util.decrypt_secret(v, aad=k)
                    except Exception:
                        out[k] = ""
                else:
                    out[k] = v
            return out
        finally:
            conn.close()


def update_settings(updates: dict) -> None:
    with _lock:
        conn = get_conn()
        try:
            for k, v in updates.items():
                val = str(v)
                if k in SECRET_SETTINGS and val:
                    val = crypto_util.encrypt_secret(val, aad=k)
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, val),
                )
            conn.commit()
        finally:
            conn.close()


# ---- Users & Sessions ----

def has_any_user() -> bool:
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            return bool(row and row["cnt"] > 0)
        finally:
            conn.close()


def create_user(username: str, password: str) -> dict:
    uname = username.strip().lower()
    now = datetime.now(timezone.utc).isoformat()
    pw_hash = crypto_util.hash_password(password)
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                (uname, pw_hash, now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT id, username, created_at FROM users WHERE username = ?", (uname,)
            ).fetchone()
            return dict(row)
        finally:
            conn.close()


def ensure_env_admin(username: str, password: str) -> None:
    """Create admin from env vars if no user exists yet."""
    if not username or not password:
        return
    if not has_any_user():
        create_user(username, password)


def authenticate_user(username: str, password: str) -> dict | None:
    uname = username.strip().lower()
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT id, username, password_hash FROM users WHERE username = ?", (uname,)
            ).fetchone()
            if not row:
                # Constant-ish work even when username doesn't exist
                crypto_util.hash_password("dummy-timing-pad")
                return None
            if not crypto_util.verify_password(password, row["password_hash"]):
                return None
            return {"id": row["id"], "username": row["username"]}
        finally:
            conn.close()


def create_session(user_id: int) -> tuple[str, str]:
    """Create a session in SQLite (storing only SHA-256 token hash). Returns (raw_token, csrf_token)."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = crypto_util.hash_session_token(raw_token)
    csrf_token = secrets.token_urlsafe(24)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=SESSION_TTL_DAYS)
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                "DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),)
            )
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (token_hash, user_id, csrf_token, expires.isoformat(), now.isoformat()),
            )
            conn.commit()
            return raw_token, csrf_token
        finally:
            conn.close()


def get_session(raw_token: str) -> dict | None:
    if not raw_token:
        return None
    token_hash = crypto_util.hash_session_token(raw_token)
    now_iso = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute(
                """
                SELECT s.user_id, s.csrf_token, s.expires_at, u.username
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ?
                """,
                (token_hash, now_iso),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def delete_session(raw_token: str) -> None:
    if not raw_token:
        return
    token_hash = crypto_util.hash_session_token(raw_token)
    with _lock:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            conn.commit()
        finally:
            conn.close()


# ---- Games & Commits ----

def upsert_games(games: list[dict]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = get_conn()
        try:
            conn.executemany(
                """
                INSERT INTO games (title_id, name, platform, raw_header, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(title_id) DO UPDATE SET
                    name = excluded.name,
                    platform = excluded.platform,
                    raw_header = excluded.raw_header,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        g["title_id"].upper(),
                        g["name"],
                        g.get("platform", "Switch"),
                        g.get("raw_header", ""),
                        now,
                    )
                    for g in games
                ],
            )
            conn.commit()
        finally:
            conn.close()


def get_all_games() -> dict[str, dict]:
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT title_id, name, platform, raw_header FROM games ORDER BY name ASC"
            ).fetchall()
            return {
                r["title_id"].upper(): {
                    "title_id": r["title_id"].upper(),
                    "name": r["name"],
                    "platform": r["platform"],
                    "raw_header": r["raw_header"],
                }
                for r in rows
            }
        finally:
            conn.close()


def get_existing_commit_shas() -> set[str]:
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute("SELECT sha FROM commits").fetchall()
            return {r["sha"] for r in rows}
        finally:
            conn.close()


def get_commits_missing_details(limit: int = 25) -> list[dict]:
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM commits WHERE details_fetched = 0 ORDER BY date DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def upsert_commit(commit: dict) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = get_conn()
        try:
            existing = conn.execute(
                "SELECT sha, is_read FROM commits WHERE sha = ?", (commit["sha"],)
            ).fetchone()
            is_new = existing is None
            is_read = existing["is_read"] if existing else commit.get("is_read", 0)
            conn.execute(
                """
                INSERT INTO commits (
                    sha, short_sha, author, author_avatar, date, subject, body,
                    html_url, files_json, details_fetched, category, headline,
                    summary, affected_games_json, shader_chain_changed,
                    is_global_impact, is_read, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sha) DO UPDATE SET
                    files_json = excluded.files_json,
                    details_fetched = excluded.details_fetched,
                    category = excluded.category,
                    headline = excluded.headline,
                    summary = excluded.summary,
                    affected_games_json = excluded.affected_games_json,
                    shader_chain_changed = excluded.shader_chain_changed,
                    is_global_impact = excluded.is_global_impact
                """,
                (
                    commit["sha"],
                    commit["short_sha"],
                    commit["author"],
                    commit.get("author_avatar", ""),
                    commit["date"],
                    commit["subject"],
                    commit.get("body", ""),
                    commit["html_url"],
                    json.dumps(commit.get("files", [])),
                    1 if commit.get("details_fetched") else 0,
                    commit.get("category", "Core"),
                    commit.get("headline", commit["subject"]),
                    commit.get("summary", ""),
                    json.dumps(commit.get("affected_games", [])),
                    1 if commit.get("shader_chain_changed") else 0,
                    1 if commit.get("is_global_impact") else 0,
                    is_read,
                    now,
                ),
            )
            conn.commit()
            return is_new
        finally:
            conn.close()


def get_commits(
    limit: int = 100,
    category: str = "",
    game: str = "",
    search: str = "",
    unread_only: bool = False,
    shader_only: bool = False,
) -> list[dict]:
    with _lock:
        conn = get_conn()
        try:
            clauses = []
            params: list = []

            if category and category != "All":
                clauses.append("category = ?")
                params.append(category)
            if unread_only:
                clauses.append("is_read = 0")
            if shader_only:
                clauses.append("shader_chain_changed = 1")
            if game:
                clauses.append("LOWER(affected_games_json) LIKE ?")
                params.append(f"%{game.lower()}%")
            if search:
                like = f"%{search.lower()}%"
                clauses.append(
                    "(LOWER(subject) LIKE ? OR LOWER(body) LIKE ? OR "
                    "LOWER(summary) LIKE ? OR LOWER(affected_games_json) LIKE ? OR "
                    "LOWER(files_json) LIKE ? OR LOWER(short_sha) LIKE ?)"
                )
                params.extend([like, like, like, like, like, like])

            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM commits {where} ORDER BY date DESC LIMIT ?",
                (*params, limit),
            ).fetchall()

            result = []
            for r in rows:
                d = dict(r)
                d["files"] = json.loads(d.pop("files_json") or "[]")
                d["affected_games"] = json.loads(d.pop("affected_games_json") or "[]")
                d["shader_chain_changed"] = bool(d["shader_chain_changed"])
                d["is_global_impact"] = bool(d["is_global_impact"])
                d["is_read"] = bool(d["is_read"])
                d["details_fetched"] = bool(d["details_fetched"])
                result.append(d)
            return result
        finally:
            conn.close()


def mark_commits_read(shas: list[str] | None = None) -> int:
    with _lock:
        conn = get_conn()
        try:
            if shas:
                placeholders = ",".join("?" for _ in shas)
                cur = conn.execute(
                    f"UPDATE commits SET is_read = 1 WHERE sha IN ({placeholders})",
                    shas,
                )
            else:
                cur = conn.execute("UPDATE commits SET is_read = 1 WHERE is_read = 0")
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


def mark_commit_unread(sha: str) -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.execute("UPDATE commits SET is_read = 0 WHERE sha = ?", (sha,))
            conn.commit()
        finally:
            conn.close()


def get_watchlist() -> list[dict]:
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT id, query, label, title_id, created_at FROM watchlist ORDER BY label ASC"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def add_watchlist_item(label: str, title_id: str = "") -> dict:
    now = datetime.now(timezone.utc).isoformat()
    query = (title_id or label).strip().lower()
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO watchlist (query, label, title_id, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(query) DO UPDATE SET label = excluded.label, title_id = excluded.title_id
                """,
                (query, label.strip(), title_id.strip().upper(), now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT id, query, label, title_id, created_at FROM watchlist WHERE query = ?",
                (query,),
            ).fetchone()
            return dict(row)
        finally:
            conn.close()


def remove_watchlist_item(item_id: int) -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM watchlist WHERE id = ?", (item_id,))
            conn.commit()
        finally:
            conn.close()
