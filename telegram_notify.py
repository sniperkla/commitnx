"""Production-safe Telegram Bot alert sender for NXNative Commit News."""

import html
import json
import urllib.error
import urllib.request

TELEGRAM_API_BASE = "https://api.telegram.org"


def _redact_token(msg: str, token: str) -> str:
    if token:
        return msg.replace(token, "[REDACTED]")
    return msg


def send_telegram_message(bot_token: str, chat_id: str, html_text: str) -> tuple[bool, str]:
    """Send an HTML-formatted Telegram message without ever leaking the bot token in errors."""
    bot_token = (bot_token or "").strip()
    chat_id = (chat_id or "").strip()
    if not bot_token or not chat_id:
        return False, "Telegram bot token and chat ID are required."

    url = f"{TELEGRAM_API_BASE}/bot{bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": html_text[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "NXNative-Commit-News/2.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if data.get("ok"):
                return True, "Sent"
            return False, _redact_token(str(data.get("description", "Telegram API error")), bot_token)
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode("utf-8", errors="replace"))
            desc = err_body.get("description", f"HTTP {e.code}")
        except Exception:
            desc = f"HTTP {e.code}"
        return False, _redact_token(str(desc), bot_token)
    except Exception as e:
        return False, _redact_token(str(e), bot_token)


def build_commit_alert_html(new_commits: list[dict], watchlist: list[dict], repo: str) -> tuple[str | None, bool]:
    """
    Build a clean Telegram HTML digest for newly synced commits.
    Returns (html_text, is_priority_hit) where is_priority_hit is True if watchlist or shader chain matched.
    """
    if not new_commits:
        return None, False

    watch_terms = [
        (w["label"], (w.get("query") or "").lower(), (w.get("title_id") or "").lower())
        for w in watchlist
    ]

    watchlist_hits: list[str] = []
    new_games_added: list[str] = []
    updated_games: list[str] = []
    shader_changed = False

    for c in new_commits:
        if c.get("shader_chain_changed"):
            shader_changed = True
        for g in c.get("affected_games", []):
            tag = f"{g['name']} (Switch 2)" if g.get("platform") == "Switch 2" else g["name"]
            if g.get("is_new") and tag not in new_games_added:
                new_games_added.append(tag)
            if tag not in updated_games:
                updated_games.append(tag)

        hay = (
            c.get("subject", "")
            + " "
            + c.get("summary", "")
            + " "
            + " ".join(f"{g['name']} {g.get('title_id', '')}" for g in c.get("affected_games", []))
        ).lower()
        for label, q, tid in watch_terms:
            if (tid and tid in hay) or (q and q in hay):
                if label not in watchlist_hits:
                    watchlist_hits.append(label)

    is_priority = bool(watchlist_hits or shader_changed)
    n = len(new_commits)
    lines = [
        f"🎮 <b>NXNative News</b> — <b>{n}</b> new commit{'s' if n != 1 else ''} ({html.escape(repo)})"
    ]

    if new_games_added:
        lines.append(f"🆕 <b>New Game Added:</b> {html.escape(', '.join(new_games_added[:6]))}")

    if watchlist_hits:
        lines.append(f"⭐ <b>My Games Updated:</b> {html.escape(', '.join(watchlist_hits[:6]))}")

    if shader_changed:
        lines.append("⚠️ <b>Shader Chain Changed:</b> Rebuilding games will re-translate shaders.")

    if updated_games:
        lines.append(f"🕹 <b>Games Touched:</b> {html.escape(', '.join(updated_games[:8]))}")

    lines.append("")
    for c in new_commits[:5]:
        headline = html.escape(c.get("headline", c.get("subject", "")))
        sha = html.escape(c.get("short_sha", ""))
        url = c.get("html_url", "")
        if url.startswith("https://"):
            lines.append(f"• <a href=\"{html.escape(url, quote=True)}\">{sha}</a> {headline}")
        else:
            lines.append(f"• <code>{sha}</code> {headline}")

    if len(new_commits) > 5:
        lines.append(f"<i>…and {len(new_commits) - 5} more commits</i>")

    return "\n".join(lines), is_priority
