"""Multi-user SQLite persistence layer with AES-256-GCM encrypted secrets for NXNative Commit News."""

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
_shared_conn: sqlite3.Connection | None = None
_shared_conn_path: str = ""

SECRET_SETTINGS = {"github_token"}
SESSION_TTL_DAYS = 7


class _NonClosingConn:
    """Thin proxy so existing `conn.close()` calls reuse the persistent SQLite connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def close(self) -> None:
        return None

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


def get_conn() -> _NonClosingConn:
    global _shared_conn, _shared_conn_path
    with _lock:
        if _shared_conn is not None and _shared_conn_path == DB_PATH:
            return _NonClosingConn(_shared_conn)
        if _shared_conn is not None:
            try:
                _shared_conn.close()
            except Exception:
                pass
        parent = os.path.dirname(os.path.abspath(DB_PATH))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA foreign_keys=ON;")
        _shared_conn = conn
        _shared_conn_path = DB_PATH
        return _NonClosingConn(conn)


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
                    has_new_game INTEGER DEFAULT 0,
                    shader_chain_changed INTEGER DEFAULT 0,
                    is_global_impact INTEGER DEFAULT 0,
                    is_read INTEGER DEFAULT 0,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_commits_date ON commits(date DESC);
                CREATE INDEX IF NOT EXISTS idx_commits_new_game ON commits(has_new_game, date DESC);
                CREATE INDEX IF NOT EXISTS idx_commits_details ON commits(details_fetched);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT DEFAULT 'user',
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

                CREATE TABLE IF NOT EXISTS user_watchlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    query TEXT NOT NULL,
                    label TEXT NOT NULL,
                    title_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, query),
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS user_reads (
                    user_id INTEGER NOT NULL,
                    sha TEXT NOT NULL,
                    read_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, sha),
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS user_telegram (
                    user_id INTEGER PRIMARY KEY,
                    enabled INTEGER DEFAULT 0,
                    mode TEXT DEFAULT 'priority',
                    bot_token_enc TEXT DEFAULT '',
                    chat_id_enc TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS user_ai_settings (
                    user_id INTEGER PRIMARY KEY,
                    provider TEXT DEFAULT 'openrouter',
                    endpoint TEXT DEFAULT '',
                    model TEXT DEFAULT 'openrouter/free',
                    api_key_enc TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                """
            )

            # Safe migration: add `role` column to legacy `users` table if missing
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "role" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'user'")
                conn.execute("UPDATE users SET role = 'admin' WHERE id = (SELECT MIN(id) FROM users)")

            # Safe migration: add `has_new_game` column to legacy `commits` table if missing
            commit_cols = {r["name"] for r in conn.execute("PRAGMA table_info(commits)").fetchall()}
            if "has_new_game" not in commit_cols:
                conn.execute("ALTER TABLE commits ADD COLUMN has_new_game INTEGER DEFAULT 0")

            defaults = {
                "repo": "seedds/nxnative",
                "branch": "main",
                "github_token": "",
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

            # Auto-encrypt any legacy plaintext github_token
            row = conn.execute("SELECT value FROM settings WHERE key = 'github_token'").fetchone()
            if row and row["value"] and not row["value"].startswith("enc:v1:"):
                enc = crypto_util.encrypt_secret(row["value"], aad="github_token")
                conn.execute("UPDATE settings SET value = ? WHERE key = 'github_token'", (enc,))

            conn.commit()
        finally:
            conn.close()


# ---- Global Server Settings (Shared Repo Sync) ----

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


# ---- Multi-User Accounts & Sessions ----

def has_any_user() -> bool:
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            return bool(row and row["cnt"] > 0)
        finally:
            conn.close()


def user_exists(username: str) -> bool:
    uname = username.strip().lower()
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT 1 FROM users WHERE username = ?", (uname,)).fetchone()
            return row is not None
        finally:
            conn.close()


def create_user(username: str, password: str, role: str | None = None) -> dict:
    uname = username.strip().lower()
    now = datetime.now(timezone.utc).isoformat()
    pw_hash = crypto_util.hash_password(password)
    with _lock:
        conn = get_conn()
        try:
            if role is None:
                cnt = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
                role = "admin" if cnt == 0 else "user"
            conn.execute(
                "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                (uname, pw_hash, role, now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT id, username, role, created_at FROM users WHERE username = ?", (uname,)
            ).fetchone()
            return dict(row)
        finally:
            conn.close()


def ensure_env_admin(username: str, password: str) -> None:
    if not username or not password:
        return
    if not user_exists(username):
        create_user(username, password, role="admin")


def authenticate_user(username: str, password: str) -> dict | None:
    uname = username.strip().lower()
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT id, username, role, password_hash FROM users WHERE username = ?", (uname,)
            ).fetchone()
            if not row:
                crypto_util.hash_password("dummy-timing-pad")
                return None
            if not crypto_util.verify_password(password, row["password_hash"]):
                return None
            return {"id": row["id"], "username": row["username"], "role": row["role"] or "user"}
        finally:
            conn.close()


def create_session(user_id: int) -> tuple[str, str]:
    raw_token = secrets.token_urlsafe(32)
    token_hash = crypto_util.hash_session_token(raw_token)
    csrf_token = secrets.token_urlsafe(24)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=SESSION_TTL_DAYS)
    with _lock:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))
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
                SELECT s.user_id, s.csrf_token, s.expires_at, u.username, u.role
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


# ---- Per-User Encrypted Telegram Settings ----

def get_user_telegram(user_id: int, decrypt: bool = True) -> dict:
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT enabled, mode, bot_token_enc, chat_id_enc FROM user_telegram WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return {
                    "enabled": False,
                    "mode": "priority",
                    "bot_token": "",
                    "chat_id": "",
                    "has_token": False,
                    "has_chat_id": False,
                    "chat_hint": "",
                }
            bot_token = ""
            chat_id = ""
            if decrypt:
                try:
                    bot_token = crypto_util.decrypt_secret(row["bot_token_enc"], aad=f"tg:{user_id}:bot_token")
                except Exception:
                    bot_token = ""
                try:
                    chat_id = crypto_util.decrypt_secret(row["chat_id_enc"], aad=f"tg:{user_id}:chat_id")
                except Exception:
                    chat_id = ""
            return {
                "enabled": bool(row["enabled"]),
                "mode": row["mode"] or "priority",
                "bot_token": bot_token,
                "chat_id": chat_id,
                "has_token": bool(row["bot_token_enc"]),
                "has_chat_id": bool(row["chat_id_enc"]),
                "chat_hint": crypto_util.mask_value(chat_id) if decrypt else "",
            }
        finally:
            conn.close()


def update_user_telegram(
    user_id: int,
    enabled: bool,
    mode: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    if mode not in ("all", "all_games", "priority", "watchlist"):
        mode = "priority"
    with _lock:
        conn = get_conn()
        try:
            existing = conn.execute(
                "SELECT bot_token_enc, chat_id_enc FROM user_telegram WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            bot_enc = existing["bot_token_enc"] if existing else ""
            chat_enc = existing["chat_id_enc"] if existing else ""

            if bot_token is not None:
                bot_enc = crypto_util.encrypt_secret(bot_token, aad=f"tg:{user_id}:bot_token") if bot_token else ""
            if chat_id is not None:
                chat_enc = crypto_util.encrypt_secret(chat_id, aad=f"tg:{user_id}:chat_id") if chat_id else ""

            conn.execute(
                """
                INSERT INTO user_telegram (user_id, enabled, mode, bot_token_enc, chat_id_enc, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    mode = excluded.mode,
                    bot_token_enc = excluded.bot_token_enc,
                    chat_id_enc = excluded.chat_id_enc,
                    updated_at = excluded.updated_at
                """,
                (user_id, 1 if enabled else 0, mode, bot_enc, chat_enc, now),
            )
            conn.commit()
        finally:
            conn.close()


def get_all_enabled_telegram_subscribers() -> list[dict]:
    """Return all users who have enabled Telegram alerts, with their decrypted credentials and personal watchlist."""
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT user_id, mode, bot_token_enc, chat_id_enc FROM user_telegram WHERE enabled = 1"
            ).fetchall()
            subs = []
            for r in rows:
                uid = r["user_id"]
                try:
                    bot_token = crypto_util.decrypt_secret(r["bot_token_enc"], aad=f"tg:{uid}:bot_token")
                    chat_id = crypto_util.decrypt_secret(r["chat_id_enc"], aad=f"tg:{uid}:chat_id")
                except Exception:
                    continue
                if not bot_token or not chat_id:
                    continue
                wrows = conn.execute(
                    "SELECT id, query, label, title_id FROM user_watchlist WHERE user_id = ?", (uid,)
                ).fetchall()
                subs.append(
                    {
                        "user_id": uid,
                        "mode": r["mode"] or "priority",
                        "bot_token": bot_token,
                        "chat_id": chat_id,
                        "watchlist": [dict(w) for w in wrows],
                    }
                )
            return subs
        finally:
            conn.close()


# ---- Per-User Encrypted AI (BYOK) Settings ----

def get_user_ai_settings(user_id: int, decrypt: bool = True) -> dict:
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT provider, endpoint, model, api_key_enc FROM user_ai_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return {
                    "provider": "openrouter",
                    "endpoint": "https://openrouter.ai/api/v1/chat/completions",
                    "model": "openrouter/free",
                    "api_key": "",
                    "has_key": False,
                    "key_hint": "",
                }
            api_key = ""
            if decrypt and row["api_key_enc"]:
                try:
                    api_key = crypto_util.decrypt_secret(row["api_key_enc"], aad=f"ai:{user_id}:api_key")
                except Exception:
                    api_key = ""
            return {
                "provider": (row["provider"] or "openrouter").strip().lower(),
                "endpoint": (row["endpoint"] or "").strip(),
                "model": (row["model"] or "").strip(),
                "api_key": api_key,
                "has_key": bool(row["api_key_enc"]),
                "key_hint": crypto_util.mask_value(api_key) if (decrypt and api_key) else "",
            }
        finally:
            conn.close()


def update_user_ai_settings(
    user_id: int,
    provider: str,
    endpoint: str,
    model: str,
    api_key: str | None = None,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = get_conn()
        try:
            existing = conn.execute(
                "SELECT api_key_enc FROM user_ai_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            key_enc = existing["api_key_enc"] if existing else ""
            if api_key is not None:
                key_enc = crypto_util.encrypt_secret(api_key, aad=f"ai:{user_id}:api_key") if api_key else ""

            conn.execute(
                """
                INSERT INTO user_ai_settings (user_id, provider, endpoint, model, api_key_enc, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    provider = excluded.provider,
                    endpoint = excluded.endpoint,
                    model = excluded.model,
                    api_key_enc = excluded.api_key_enc,
                    updated_at = excluded.updated_at
                """,
                (user_id, provider.strip().lower(), endpoint.strip(), model.strip(), key_enc, now),
            )
            conn.commit()
        finally:
            conn.close()


# ---- Per-User Watchlist ----

def get_watchlist(user_id: int | None) -> list[dict]:
    if not user_id:
        return []
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT id, query, label, title_id, created_at FROM user_watchlist WHERE user_id = ? ORDER BY label ASC",
                (user_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def add_watchlist_item(user_id: int, label: str, title_id: str = "") -> dict:
    now = datetime.now(timezone.utc).isoformat()
    query = (title_id or label).strip().lower()
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO user_watchlist (user_id, query, label, title_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, query) DO UPDATE SET label = excluded.label, title_id = excluded.title_id
                """,
                (user_id, query, label.strip(), title_id.strip().upper(), now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT id, query, label, title_id, created_at FROM user_watchlist WHERE user_id = ? AND query = ?",
                (user_id, query),
            ).fetchone()
            return dict(row)
        finally:
            conn.close()


def remove_watchlist_item(user_id: int, item_id: int) -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                "DELETE FROM user_watchlist WHERE id = ? AND user_id = ?",
                (item_id, user_id),
            )
            conn.commit()
        finally:
            conn.close()


# ---- Per-User Read/Unread State ----

def get_user_read_shas(user_id: int | None) -> set[str]:
    if not user_id:
        return set()
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute("SELECT sha FROM user_reads WHERE user_id = ?", (user_id,)).fetchall()
            return {r["sha"] for r in rows}
        finally:
            conn.close()


def mark_commits_read(user_id: int, shas: list[str] | None = None) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = get_conn()
        try:
            if not shas:
                rows = conn.execute("SELECT sha FROM commits").fetchall()
                shas = [r["sha"] for r in rows]
            conn.executemany(
                "INSERT OR IGNORE INTO user_reads (user_id, sha, read_at) VALUES (?, ?, ?)",
                [(user_id, s, now) for s in shas],
            )
            conn.commit()
            return len(shas)
        finally:
            conn.close()


def mark_commit_unread(user_id: int, sha: str) -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM user_reads WHERE user_id = ? AND sha = ?", (user_id, sha))
            conn.commit()
        finally:
            conn.close()


# ---- Shared Games & Commits ----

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


def get_games_count() -> int:
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM games").fetchone()
            return int(row["cnt"]) if row else 0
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
            existing = conn.execute("SELECT sha FROM commits WHERE sha = ?", (commit["sha"],)).fetchone()
            is_new = existing is None
            conn.execute(
                """
                INSERT INTO commits (
                    sha, short_sha, author, author_avatar, date, subject, body,
                    html_url, files_json, details_fetched, category, headline,
                    summary, affected_games_json, has_new_game, shader_chain_changed,
                    is_global_impact, is_read, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(sha) DO UPDATE SET
                    files_json = excluded.files_json,
                    details_fetched = excluded.details_fetched,
                    category = excluded.category,
                    headline = excluded.headline,
                    summary = excluded.summary,
                    affected_games_json = excluded.affected_games_json,
                    has_new_game = excluded.has_new_game,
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
                    1 if commit.get("has_new_game") else 0,
                    1 if commit.get("shader_chain_changed") else 0,
                    1 if commit.get("is_global_impact") else 0,
                    now,
                ),
            )
            conn.commit()
            return is_new
        finally:
            conn.close()


def upsert_commits_bulk(commits: list[dict]) -> None:
    """Upsert multiple commits in a single SQLite transaction."""
    if not commits:
        return
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = get_conn()
        try:
            conn.executemany(
                """
                INSERT INTO commits (
                    sha, short_sha, author, author_avatar, date, subject, body,
                    html_url, files_json, details_fetched, category, headline,
                    summary, affected_games_json, has_new_game, shader_chain_changed,
                    is_global_impact, is_read, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(sha) DO UPDATE SET
                    files_json = excluded.files_json,
                    details_fetched = excluded.details_fetched,
                    category = excluded.category,
                    headline = excluded.headline,
                    summary = excluded.summary,
                    affected_games_json = excluded.affected_games_json,
                    has_new_game = excluded.has_new_game,
                    shader_chain_changed = excluded.shader_chain_changed,
                    is_global_impact = excluded.is_global_impact
                """,
                [
                    (
                        c["sha"],
                        c["short_sha"],
                        c["author"],
                        c.get("author_avatar", ""),
                        c["date"],
                        c["subject"],
                        c.get("body", ""),
                        c["html_url"],
                        json.dumps(c.get("files", [])),
                        1 if c.get("details_fetched") else 0,
                        c.get("category", "Core"),
                        c.get("headline", c["subject"]),
                        c.get("summary", ""),
                        json.dumps(c.get("affected_games", [])),
                        1 if c.get("has_new_game") else 0,
                        1 if c.get("shader_chain_changed") else 0,
                        1 if c.get("is_global_impact") else 0,
                        now,
                    )
                    for c in commits
                ],
            )
            conn.commit()
        finally:
            conn.close()


def get_commit_files(sha: str) -> dict | None:
    """Fetch cached file diff metadata for a single commit SHA."""
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT sha, files_json FROM commits WHERE sha = ?", (sha,)).fetchone()
            if not row:
                return None
            all_files = json.loads(row["files_json"] or "[]")
            return {"sha": row["sha"], "files_count": len(all_files), "files": all_files[:100]}
        finally:
            conn.close()


def get_commits(
    limit: int = 100,
    user_id: int | None = None,
    category: str = "",
    game: str = "",
    search: str = "",
    shader_only: bool = False,
    new_game_only: bool = False,
    include_all_files: bool = False,
    include_files: bool = True,
) -> list[dict]:
    read_shas = get_user_read_shas(user_id) if user_id else set()
    with _lock:
        conn = get_conn()
        try:
            clauses = []
            params: list = []

            if category and category != "All":
                clauses.append("category = ?")
                params.append(category)
            if shader_only:
                clauses.append("shader_chain_changed = 1")
            if new_game_only:
                clauses.append("has_new_game = 1")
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
            for idx, r in enumerate(rows):
                d = dict(r)
                all_files = json.loads(d.pop("files_json") or "[]")
                d["files_count"] = len(all_files)
                if include_files:
                    d["files"] = all_files if include_all_files else all_files[:20]
                else:
                    d["files"] = None
                d["affected_games"] = json.loads(d.pop("affected_games_json") or "[]")
                d["has_new_game"] = bool(d.get("has_new_game"))
                d["shader_chain_changed"] = bool(d["shader_chain_changed"])
                d["is_global_impact"] = bool(d["is_global_impact"])
                d["details_fetched"] = bool(d["details_fetched"])
                # Logged-in users use per-user read state; anonymous visitors see latest 10 as "NEW"
                if user_id:
                    d["is_read"] = d["sha"] in read_shas
                else:
                    d["is_read"] = idx >= 10
                result.append(d)
            return result
        finally:
            conn.close()
