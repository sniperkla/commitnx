"""GitHub API & raw.githubusercontent.com sync engine for NXNative Commit News."""

import concurrent.futures
import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import analyzer
import db

USER_AGENT = "NXNative-Commit-News/1.2"
_history_lock = threading.Lock()
_history_cache: dict[str, tuple[float, list[dict]]] = {}
HISTORY_CACHE_TTL_SEC = 15 * 60


def _http_get(url: str, token: str = "", timeout: int = 12) -> tuple[bytes, dict]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        return data, resp_headers


def _http_get_conditional(url: str, token: str = "", etag: str = "", timeout: int = 12) -> tuple[bytes | None, dict, bool]:
    """Conditional GET using If-None-Match so unchanged GitHub polls return 304 (0 quota cost)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return data, resp_headers, False
    except urllib.error.HTTPError as e:
        if e.code == 304:
            resp_headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
            return None, resp_headers, True
        raise


def _record_rate_limit(headers: dict) -> int | None:
    rem = headers.get("x-ratelimit-remaining")
    reset = headers.get("x-ratelimit-reset")
    updates = {}
    if rem is not None:
        updates["rate_limit_remaining"] = rem
    if reset is not None:
        updates["rate_limit_reset"] = reset
    if updates:
        db.update_settings(updates)
    try:
        return int(rem) if rem is not None else None
    except ValueError:
        return None


def _parse_readme_title(content: str, title_id: str) -> str:
    """Extract the game title from dm/games/<id>/README.md first heading."""
    for line in content.splitlines()[:10]:
        s = line.strip()
        if s.startswith("#"):
            title = s.lstrip("#").strip()
            # Remove trailing Title ID in parens if present
            title = re.sub(r"\s*\(0[14]00[0-9A-Fa-f]{12}\)\s*$", "", title).strip()
            if 2 <= len(title) <= 100 and not title.lower().startswith("title "):
                return title
    return ""


def fetch_game_metadata_for_ids(title_ids: list[str], repo: str, branch: str) -> list[dict]:
    """Fetch game.tsv (and README.md fallback) from raw.githubusercontent.com for specific Title IDs."""
    unique_ids = sorted({tid.upper() for tid in title_ids if analyzer.TITLE_ID_RE.fullmatch(tid)})
    if not unique_ids:
        return []

    def fetch_one(tid: str) -> dict | None:
        platform = "Switch 2" if tid.startswith("0400") else "Switch"
        result = {
            "title_id": tid,
            "name": f"Title {tid}",
            "platform": platform,
            "raw_header": "",
        }
        tsv_url = f"https://raw.githubusercontent.com/{repo}/{branch}/dm/games/{tid}/game.tsv"
        try:
            body, _ = _http_get(tsv_url, timeout=8)
            text = body.decode("utf-8", errors="replace")
            result = analyzer.parse_game_tsv_header(text, tid)
        except Exception:
            pass

        # Fallback to README.md if game.tsv didn't contain a human-readable title
        if result["name"].startswith("Title "):
            readme_url = f"https://raw.githubusercontent.com/{repo}/{branch}/dm/games/{tid}/README.md"
            try:
                rbody, _ = _http_get(readme_url, timeout=8)
                rtext = rbody.decode("utf-8", errors="replace")
                rtitle = _parse_readme_title(rtext, tid)
                if rtitle:
                    result["name"] = rtitle
            except Exception:
                pass

        return result

    fetched = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for res in pool.map(fetch_one, unique_ids):
            if res:
                fetched.append(res)

    if fetched:
        db.upsert_games(fetched)
    return fetched


def sync_games_registry(force: bool = False, switch2_only: bool = False) -> dict:
    """Fetch dm/games/<title_id> folders using Git Trees API (includes all Switch 1 & Switch 2 games)."""
    settings = db.get_settings()
    repo = settings.get("repo", "seedds/nxnative").strip()
    branch = settings.get("branch", "main").strip()
    token = settings.get("github_token", "").strip()

    existing = db.get_all_games()
    # Git Trees API has no 1,000-entry directory cap, so all Switch 2 (0400...) titles are included!
    tree_url = f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1"
    try:
        raw, headers = _http_get(tree_url, token=token, timeout=15)
        _record_rate_limit(headers)
        tree_data = json.loads(raw.decode("utf-8"))
        entries = tree_data.get("tree", [])
    except Exception as e:
        return {"synced": False, "count": len(existing), "error": f"Could not list dm/games tree: {e}"}

    title_ids = []
    seen = set()
    for e in entries:
        p = e.get("path", "")
        if p.startswith("dm/games/") and p.endswith(("/game.tsv", "/README.md")):
            parts = p.split("/")
            if len(parts) == 4 and analyzer.TITLE_ID_RE.fullmatch(parts[2]):
                tid = parts[2].upper()
                if switch2_only and not tid.startswith("0400"):
                    continue
                if tid not in seen:
                    seen.add(tid)
                    title_ids.append(tid)

    # Fetch Switch 2 titles first so they populate right away, plus any missing/placeholder titles
    to_fetch = [
        tid
        for tid in title_ids
        if force or tid not in existing or existing[tid]["name"].startswith("Title ")
    ]
    to_fetch.sort(key=lambda t: (0 if t.startswith("0400") else 1, t))

    fetched_games = fetch_game_metadata_for_ids(to_fetch, repo, branch) if to_fetch else []
    db.update_settings({"last_games_sync": datetime.now(timezone.utc).isoformat()})
    total = len(db.get_all_games())
    return {"synced": True, "added": len(fetched_games), "count": total}


def _send_macos_notification(title: str, subtitle: str, body: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        script = f'display notification "{esc(body)}" with title "{esc(title)}" subtitle "{esc(subtitle)}"'
        subprocess.run(["osascript", "-e", script], check=False, timeout=5)
    except Exception:
        pass


def reanalyze_all_commits() -> int:
    """Re-run analyzer on all cached commits using the latest game registry (single transaction)."""
    games = db.get_all_games()
    commits = db.get_commits(limit=500, include_all_files=True)
    enriched_list = [analyzer.analyze_commit(c, games) for c in commits]
    db.upsert_commits_bulk(enriched_list)
    return len(enriched_list)


def _fetch_commit_files(repo: str, sha: str, token: str) -> tuple[str, list[dict] | None, dict]:
    detail_url = f"https://api.github.com/repos/{repo}/commits/{sha}"
    try:
        d_raw, d_headers = _http_get(detail_url, token=token, timeout=10)
        detail_data = json.loads(d_raw.decode("utf-8"))
        files = [
            {
                "filename": f.get("filename", ""),
                "status": f.get("status", "modified"),
                "additions": f.get("additions", 0),
                "deletions": f.get("deletions", 0),
            }
            for f in (detail_data.get("files") or [])
        ]
        return sha, files, d_headers
    except Exception:
        return sha, None, {}


def sync_commits(per_page: int = 30, notify: bool = False) -> dict:
    """Fast commit sync: fetch commits first, fetch file diffs in parallel, resolve Switch 1 & 2 names."""
    settings = db.get_settings()
    repo = settings.get("repo", "seedds/nxnative").strip()
    branch = settings.get("branch", "main").strip()
    token = settings.get("github_token", "").strip()

    # If we have zero Switch 2 (0400...) games cached yet, sync Switch 2 titles quickly (usually small & fast)
    existing_games = db.get_all_games()
    has_switch2 = any(tid.startswith("0400") for tid in existing_games)
    if not has_switch2:
        sync_games_registry(force=False, switch2_only=True)

    list_url = f"https://api.github.com/repos/{repo}/commits?sha={branch}&per_page={per_page}"
    existing_shas_pre = db.get_existing_commit_shas()
    has_missing_details = bool(db.get_commits_missing_details(limit=1))
    cached_etag = settings.get("commits_etag", "") if (per_page == 30 and existing_shas_pre and not has_missing_details) else ""
    try:
        raw, headers, not_modified = _http_get_conditional(list_url, token=token, etag=cached_etag, timeout=12)
        remaining = _record_rate_limit(headers)
        if not_modified:
            now_iso = datetime.now(timezone.utc).isoformat()
            db.update_settings({"last_sync": now_iso})
            return {
                "ok": True,
                "new_count": 0,
                "not_modified": True,
                "details_fetched": 0,
                "games_count": len(existing_games),
                "last_sync": now_iso,
                "rate_limit_remaining": db.get_settings().get("rate_limit_remaining", ""),
            }
        new_etag = headers.get("etag", "")
        if per_page == 30 and new_etag:
            db.update_settings({"commits_etag": new_etag})
        items = json.loads((raw or b"[]").decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_msg = f"GitHub API HTTP {e.code}"
        if e.code == 403:
            err_msg = "GitHub API rate limit reached (60/hr without token). Add a GitHub token in Settings for 5,000/hr."
        return {"ok": False, "error": err_msg}
    except Exception as e:
        return {"ok": False, "error": str(e)}

    existing_shas = db.get_existing_commit_shas()
    is_initial_sync = len(existing_shas) == 0

    parsed_new: list[dict] = []
    for item in items:
        sha = item.get("sha", "")
        if not sha or sha in existing_shas:
            continue
        commit_obj = item.get("commit", {})
        full_msg = commit_obj.get("message", "")
        lines = full_msg.splitlines()
        subject = lines[0].strip() if lines else "(no message)"
        body = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""

        author_info = item.get("author") or {}
        commit_author = commit_obj.get("author") or {}
        author_name = author_info.get("login") or commit_author.get("name") or "unknown"
        author_avatar = author_info.get("avatar_url") or ""
        date_str = commit_author.get("date") or datetime.now(timezone.utc).isoformat()
        html_url = item.get("html_url") or f"https://github.com/{repo}/commit/{sha}"

        parsed_new.append(
            {
                "sha": sha,
                "short_sha": sha[:7],
                "author": author_name,
                "author_avatar": author_avatar,
                "date": date_str,
                "subject": subject,
                "body": body,
                "html_url": html_url,
                "files": [],
                "details_fetched": False,
                "is_read": 0 if (not is_initial_sync or len(parsed_new) < 10) else 1,
            }
        )

    max_detail_fetches = 25 if token else 12
    if remaining is not None and remaining < 10:
        max_detail_fetches = max(0, remaining - 2)

    shas_to_fetch = [c["sha"] for c in parsed_new[:max_detail_fetches]]
    if len(shas_to_fetch) < max_detail_fetches:
        missing = db.get_commits_missing_details(limit=max_detail_fetches - len(shas_to_fetch))
        missing_map = {m["sha"]: m for m in missing}
        shas_to_fetch.extend(m["sha"] for m in missing if m["sha"] not in shas_to_fetch)
    else:
        missing_map = {}

    files_by_sha: dict[str, list[dict]] = {}
    if shas_to_fetch:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(_fetch_commit_files, repo, sha, token) for sha in shas_to_fetch]
            for fut in concurrent.futures.as_completed(futures):
                sha, files, d_headers = fut.result()
                if d_headers:
                    _record_rate_limit(d_headers)
                if files is not None:
                    files_by_sha[sha] = files

    games_registry = db.get_all_games()
    unknown_tids: set[str] = set()

    def scan_tids(commit_dict: dict, files_list: list[dict]) -> None:
        for f in files_list:
            m = analyzer.GAME_PATH_RE.search(f.get("filename", ""))
            if m:
                tid = m.group(1).upper()
                if tid not in games_registry or games_registry[tid]["name"].startswith("Title "):
                    unknown_tids.add(tid)
        for m in analyzer.TITLE_ID_RE.finditer(f"{commit_dict.get('subject', '')}\n{commit_dict.get('body', '')}"):
            tid = m.group(1).upper()
            if tid not in games_registry or games_registry[tid]["name"].startswith("Title "):
                unknown_tids.add(tid)

    for c in parsed_new:
        if c["sha"] in files_by_sha:
            c["files"] = files_by_sha[c["sha"]]
            c["details_fetched"] = True
        scan_tids(c, c["files"])

    for sha, m in missing_map.items():
        if sha in files_by_sha:
            m["files"] = files_by_sha[sha]
            m["details_fetched"] = True
            scan_tids(m, m["files"])

    if unknown_tids:
        fetch_game_metadata_for_ids(list(unknown_tids), repo, branch)
        games_registry = db.get_all_games()

    new_commits: list[dict] = []
    for c in parsed_new:
        enriched = analyzer.analyze_commit(c, games_registry)
        db.upsert_commit(enriched)
        new_commits.append(enriched)

    for sha, m in missing_map.items():
        if sha in files_by_sha:
            enriched = analyzer.analyze_commit(m, games_registry)
            db.upsert_commit(enriched)

    # Re-analyze cached commits if Switch 2 games were just added
    if not has_switch2:
        reanalyze_all_commits()

    now_iso = datetime.now(timezone.utc).isoformat()
    db.update_settings({"last_sync": now_iso})

    if notify and not is_initial_sync and new_commits:
        if settings.get("macos_notifications") == "true":
            game_names = []
            shader_hit = False
            for c in new_commits:
                if c.get("shader_chain_changed"):
                    shader_hit = True
                for g in c.get("affected_games", []):
                    if g["name"] not in game_names:
                        game_names.append(g["name"])
            subtitle = f"{len(new_commits)} new nxnative commit{'s' if len(new_commits) != 1 else ''}"
            if game_names:
                body_text = f"Games updated: {', '.join(game_names[:3])}"
            elif shader_hit:
                body_text = "Shader chain changed — next rebuild will re-translate shaders."
            else:
                body_text = new_commits[0]["headline"]
            _send_macos_notification("NXNative Commit News", subtitle, body_text)

        # Fan out Telegram alerts to each subscribed user based on THEIR personal watchlist & mode
        import telegram_notify

        for sub in db.get_all_enabled_telegram_subscribers():
            html_msg, is_priority = telegram_notify.build_commit_alert_html(
                new_commits, sub["watchlist"], repo
            )
            if html_msg and (sub["mode"] == "all" or is_priority):
                telegram_notify.send_telegram_message(sub["bot_token"], sub["chat_id"], html_msg)

    return {
        "ok": True,
        "new_count": len(new_commits),
        "details_fetched": len(files_by_sha),
        "games_count": len(games_registry),
        "last_sync": now_iso,
        "rate_limit_remaining": db.get_settings().get("rate_limit_remaining", ""),
    }


def backfill_commits(days: int = 7) -> dict:
    """Backfill commits from the last N days (with file diffs and new-game detection) into SQLite."""
    days = max(1, min(int(days), 30))
    settings = db.get_settings()
    repo = settings.get("repo", "seedds/nxnative").strip()
    branch = settings.get("branch", "main").strip()
    token = settings.get("github_token", "").strip()

    since_iso = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    existing_shas = db.get_existing_commit_shas()
    parsed_new: list[dict] = []
    remaining: int | None = None

    for page in range(1, 6):
        params = urllib.parse.urlencode({
            "sha": branch,
            "since": since_iso,
            "per_page": "100",
            "page": str(page),
        })
        url = f"https://api.github.com/repos/{repo}/commits?{params}"
        try:
            raw, headers = _http_get(url, token=token, timeout=15)
            remaining = _record_rate_limit(headers)
            items = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_msg = f"GitHub API HTTP {e.code}"
            if e.code == 403:
                err_msg = "GitHub API rate limit reached (60/hr without token). Add a GitHub token in Settings for 5,000/hr."
            return {"ok": False, "error": err_msg}
        except Exception as e:
            return {"ok": False, "error": str(e)}

        if not isinstance(items, list) or not items:
            break

        for item in items:
            sha = item.get("sha", "")
            if not sha or sha in existing_shas:
                continue
            existing_shas.add(sha)
            commit_obj = item.get("commit", {})
            full_msg = commit_obj.get("message", "")
            lines = full_msg.splitlines()
            subject = lines[0].strip() if lines else "(no message)"
            body = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""

            author_info = item.get("author") or {}
            commit_author = commit_obj.get("author") or {}
            author_name = author_info.get("login") or commit_author.get("name") or "unknown"
            author_avatar = author_info.get("avatar_url") or ""
            date_str = commit_author.get("date") or datetime.now(timezone.utc).isoformat()
            html_url = item.get("html_url") or f"https://github.com/{repo}/commit/{sha}"

            parsed_new.append(
                {
                    "sha": sha,
                    "short_sha": sha[:7],
                    "author": author_name,
                    "author_avatar": author_avatar,
                    "date": date_str,
                    "subject": subject,
                    "body": body,
                    "html_url": html_url,
                    "files": [],
                    "details_fetched": False,
                }
            )

        if len(items) < 100:
            break

    # Fetch file diffs in parallel (capped safely if no token or low remaining quota)
    max_details = 300 if token else 20
    if remaining is not None and remaining < max_details + 20:
        max_details = max(0, remaining - 20)

    shas_to_fetch = [c["sha"] for c in parsed_new[:max_details]]
    missing_map: dict[str, dict] = {}
    if len(shas_to_fetch) < max_details:
        missing = db.get_commits_missing_details(limit=max_details - len(shas_to_fetch))
        missing_map = {m["sha"]: m for m in missing if m["sha"] not in shas_to_fetch}
        shas_to_fetch.extend(missing_map.keys())

    files_by_sha: dict[str, list[dict]] = {}
    if shas_to_fetch:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(_fetch_commit_files, repo, sha, token) for sha in shas_to_fetch]
            for fut in concurrent.futures.as_completed(futures):
                sha, files, d_headers = fut.result()
                if d_headers:
                    _record_rate_limit(d_headers)
                if files is not None:
                    files_by_sha[sha] = files

    games_registry = db.get_all_games()
    unknown_tids: set[str] = set()

    def scan_tids(commit_dict: dict, files_list: list[dict]) -> None:
        for f in files_list:
            m = analyzer.GAME_PATH_RE.search(f.get("filename", ""))
            if m:
                tid = m.group(1).upper()
                if tid not in games_registry or games_registry[tid]["name"].startswith("Title "):
                    unknown_tids.add(tid)
        for m in analyzer.TITLE_ID_RE.finditer(f"{commit_dict.get('subject', '')}\n{commit_dict.get('body', '')}"):
            tid = m.group(1).upper()
            if tid not in games_registry or games_registry[tid]["name"].startswith("Title "):
                unknown_tids.add(tid)

    for c in parsed_new:
        if c["sha"] in files_by_sha:
            c["files"] = files_by_sha[c["sha"]]
            c["details_fetched"] = True
        scan_tids(c, c["files"])

    for sha, m in missing_map.items():
        if sha in files_by_sha:
            m["files"] = files_by_sha[sha]
            m["details_fetched"] = True
            scan_tids(m, m["files"])

    if unknown_tids:
        fetch_game_metadata_for_ids(list(unknown_tids), repo, branch)
        games_registry = db.get_all_games()

    for c in parsed_new:
        enriched = analyzer.analyze_commit(c, games_registry)
        db.upsert_commit(enriched)

    for sha, m in missing_map.items():
        if sha in files_by_sha:
            enriched = analyzer.analyze_commit(m, games_registry)
            db.upsert_commit(enriched)

    now_iso = datetime.now(timezone.utc).isoformat()
    db.update_settings({"last_sync": now_iso})
    return {
        "ok": True,
        "days": days,
        "added_count": len(parsed_new),
        "details_fetched": len(files_by_sha),
        "games_count": len(games_registry),
        "last_sync": now_iso,
        "rate_limit_remaining": db.get_settings().get("rate_limit_remaining", ""),
    }


def fetch_game_history(title_id: str, limit: int = 30) -> dict:
    """Fetch all-time commit history for a single game folder via 1 lightweight GitHub API call."""
    tid = (title_id or "").strip().upper()
    if not analyzer.TITLE_ID_RE.fullmatch(tid):
        return {"ok": False, "error": "Invalid Title ID.", "commits": []}

    now = time.time()
    with _history_lock:
        cached = _history_cache.get(tid)
        if cached and (now - cached[0]) < HISTORY_CACHE_TTL_SEC:
            return {"ok": True, "title_id": tid, "commits": cached[1], "cached": True}

    settings = db.get_settings()
    repo = settings.get("repo", "seedds/nxnative").strip()
    branch = settings.get("branch", "main").strip()
    token = settings.get("github_token", "").strip()

    params = urllib.parse.urlencode({
        "sha": branch,
        "path": f"dm/games/{tid}",
        "per_page": str(max(1, min(limit, 50))),
    })
    url = f"https://api.github.com/repos/{repo}/commits?{params}"
    try:
        raw, headers = _http_get(url, token=token, timeout=12)
        _record_rate_limit(headers)
        items = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        msg = "GitHub API rate limit reached (60/hr without token)." if e.code == 403 else f"GitHub API HTTP {e.code}"
        return {"ok": False, "error": msg, "commits": []}
    except Exception as e:
        return {"ok": False, "error": str(e), "commits": []}

    commits: list[dict] = []
    for item in items if isinstance(items, list) else []:
        sha = item.get("sha", "")
        if not sha:
            continue
        commit_obj = item.get("commit") or {}
        full_msg = commit_obj.get("message") or ""
        lines = full_msg.splitlines()
        subject = lines[0].strip() if lines else "(no message)"
        body = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""
        author_info = item.get("author") or {}
        commit_author = commit_obj.get("author") or {}
        commits.append({
            "sha": sha,
            "short_sha": sha[:7],
            "author": author_info.get("login") or commit_author.get("name") or "unknown",
            "date": commit_author.get("date") or "",
            "subject": subject,
            "summary": body[:320] if body else subject,
            "html_url": item.get("html_url") or f"https://github.com/{repo}/commit/{sha}",
            "affected_games": [],
        })

    with _history_lock:
        _history_cache[tid] = (now, commits)
    return {"ok": True, "title_id": tid, "commits": commits, "cached": False}
