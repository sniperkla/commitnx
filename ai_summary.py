"""BYOK OpenAI-compatible AI game folder analyzer & summarizer for NXNative Commit News."""

import concurrent.futures
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import analyzer
import db

USER_AGENT = "NXNative-Commit-News/1.2"
APP_REFERER = "https://nx.eaqdragon.com"

AI_PRESETS = {
    "openrouter": {
        "name": "OpenRouter",
        "badge": "300+ models",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "default_model": "openrouter/free",
        "key_optional": False,
    },
    "openai": {
        "name": "OpenAI",
        "badge": "GPT-4o / o3",
        "endpoint": "https://api.openai.com/v1/chat/completions",
        "default_model": "gpt-4o-mini",
        "key_optional": False,
    },
    "gemini": {
        "name": "Google Gemini",
        "badge": "Gemini 2.5",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "default_model": "gemini-2.5-flash",
        "key_optional": False,
    },
    "groq": {
        "name": "Groq",
        "badge": "Ultra-fast",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "default_model": "llama-3.3-70b-versatile",
        "key_optional": False,
    },
    "deepseek": {
        "name": "DeepSeek",
        "badge": "V3 / R1",
        "endpoint": "https://api.deepseek.com/chat/completions",
        "default_model": "deepseek-chat",
        "key_optional": False,
    },
    "ollama": {
        "name": "Ollama (Local)",
        "badge": "Local · No key",
        "endpoint": "http://localhost:11434/v1/chat/completions",
        "default_model": "llama3.2",
        "key_optional": True,
    },
    "custom": {
        "name": "Custom",
        "badge": "OpenAI-compat",
        "endpoint": "",
        "default_model": "",
        "key_optional": False,
    },
}

TEXT_EXTENSIONS = (
    ".md", ".tsv", ".txt", ".ini", ".cfg", ".conf", ".json", ".toml",
    ".yaml", ".yml", ".sh", ".py", ".c", ".h", ".cpp", ".hpp",
    ".pchtxt", ".patch", ".diff", ".glsl", ".metal", ".msl", ".cmake",
)
MAX_FILE_BYTES = 8_000
MAX_TOTAL_CONTEXT_BYTES = 24_000
FOLDER_CACHE_TTL_SEC = 15 * 60
SUMMARY_CACHE_TTL_SEC = 30 * 60

_cache_lock = threading.Lock()
_folder_cache: dict[str, tuple[float, dict]] = {}
_summary_cache: dict[tuple[int, str, str, str], tuple[float, dict]] = {}

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


def normalize_endpoint(url: str) -> str:
    s = (url or "").strip()
    if not s:
        return ""
    stripped = s.rstrip("/")
    if stripped.endswith(("/v1", "/api/v1", "/openai", "/v1beta/openai")):
        return f"{stripped}/chat/completions"
    return s


def validate_endpoint_url(url: str) -> tuple[bool, str]:
    """Validate AI endpoint URL and block obvious SSRF targets (cloud metadata, link-local)."""
    s = normalize_endpoint(url)
    if not s:
        return False, "API endpoint URL is required."
    if len(s) > 300:
        return False, "API endpoint URL is too long."
    try:
        parsed = urllib.parse.urlparse(s)
    except Exception:
        return False, "Invalid API endpoint URL."

    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "API endpoint must include a valid hostname."

    if scheme == "http":
        if host not in LOCAL_HOSTS:
            return False, "HTTP is only allowed for localhost / local Ollama. Use HTTPS for remote endpoints."
    elif scheme != "https":
        return False, "API endpoint must use HTTPS (or HTTP for localhost)."

    # Block metadata & link-local IPs
    if host not in LOCAL_HOSTS:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
            for info in infos[:4]:
                ip_str = info[4][0]
                ip_obj = ipaddress.ip_address(ip_str)
                if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified:
                    return False, "Blocked endpoint address (link-local or reserved IP)."
                if str(ip_obj) == "169.254.169.254":
                    return False, "Blocked endpoint address."
        except socket.gaierror:
            return False, f"Could not resolve hostname: {host}"
        except ValueError:
            pass

    return True, s


def _github_get(url: str, token: str = "", timeout: int = 12) -> bytes:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _is_readable_text_file(name: str) -> bool:
    low = (name or "").lower()
    if low in ("makefile", "cmakelists.txt", "readme", "notes", "config"):
        return True
    return low.endswith(TEXT_EXTENSIONS)


def _file_priority(rel_path: str) -> tuple[int, str]:
    low = rel_path.lower()
    if low == "readme.md":
        return (0, low)
    if low == "game.tsv":
        return (1, low)
    if low.endswith((".md", ".txt", ".ini", ".cfg", ".toml", ".json", ".yaml", ".yml")):
        return (2, low)
    return (3, low)


def fetch_game_folder_context(title_id: str, repo: str, branch: str, token: str = "") -> dict:
    """Fetch file list and key text files from dm/games/<TITLE_ID> on GitHub."""
    tid = (title_id or "").strip().upper()
    cache_key = f"{repo}:{branch}:{tid}"
    now = time.time()
    with _cache_lock:
        cached = _folder_cache.get(cache_key)
        if cached and (now - cached[0]) < FOLDER_CACHE_TTL_SEC:
            return cached[1]

    api_url = f"https://api.github.com/repos/{repo}/contents/dm/games/{tid}?ref={urllib.parse.quote(branch)}"
    entries: list[dict] = []
    try:
        raw = _github_get(api_url, token=token, timeout=12)
        parsed = json.loads(raw.decode("utf-8"))
        if isinstance(parsed, list):
            entries = parsed
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": False, "error": f"Folder dm/games/{tid} was not found on {repo} ({branch})."}
        if e.code == 403:
            return {"ok": False, "error": "GitHub API rate limit reached while reading game folder."}
        return {"ok": False, "error": f"GitHub API HTTP {e.code} while reading game folder."}
    except Exception as e:
        return {"ok": False, "error": f"Could not fetch game folder from GitHub: {e}"}

    all_paths: list[str] = []
    text_targets: list[tuple[str, str]] = []  # (rel_path, download_url)
    subdirs: list[dict] = []

    for item in entries:
        name = item.get("name", "")
        itype = item.get("type", "")
        if not name:
            continue
        if itype == "dir":
            all_paths.append(f"{name}/")
            subdirs.append(item)
        elif itype == "file":
            all_paths.append(name)
            dl_url = item.get("download_url") or f"https://raw.githubusercontent.com/{repo}/{branch}/dm/games/{tid}/{urllib.parse.quote(name)}"
            size = int(item.get("size") or 0)
            if _is_readable_text_file(name) and size <= 120_000:
                text_targets.append((name, dl_url))

    # Inspect up to 4 subdirectories (1 level deep) so patches/configs inside subfolders are included
    for sd in subdirs[:4]:
        sd_url = sd.get("url")
        sd_name = sd.get("name", "")
        if not sd_url:
            continue
        try:
            sub_raw = _github_get(sd_url, token=token, timeout=8)
            sub_items = json.loads(sub_raw.decode("utf-8"))
            if isinstance(sub_items, list):
                for si in sub_items[:20]:
                    sname = si.get("name", "")
                    if not sname:
                        continue
                    rel = f"{sd_name}/{sname}"
                    if si.get("type") == "dir":
                        all_paths.append(f"{rel}/")
                    elif si.get("type") == "file":
                        all_paths.append(rel)
                        dl_url = si.get("download_url") or ""
                        size = int(si.get("size") or 0)
                        if dl_url and _is_readable_text_file(sname) and size <= 80_000:
                            text_targets.append((rel, dl_url))
        except Exception:
            continue

    text_targets.sort(key=lambda pair: _file_priority(pair[0]))
    text_targets = text_targets[:10]

    def _download(pair: tuple[str, str]) -> tuple[str, str]:
        rel, dl_url = pair
        try:
            data = _github_get(dl_url, timeout=8)
            text = data[:MAX_FILE_BYTES].decode("utf-8", errors="replace").strip()
            if len(data) > MAX_FILE_BYTES:
                text += "\n... [truncated]"
            return rel, text
        except Exception:
            return rel, ""

    file_contents: list[tuple[str, str]] = []
    if text_targets:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for rel, txt in pool.map(_download, text_targets):
                if txt:
                    file_contents.append((rel, txt))

    # Enforce total byte cap across all files
    selected_contents: list[tuple[str, str]] = []
    used = 0
    for rel, txt in file_contents:
        if used >= MAX_TOTAL_CONTEXT_BYTES:
            break
        remaining = MAX_TOTAL_CONTEXT_BYTES - used
        if len(txt) > remaining:
            txt = txt[:remaining] + "\n... [truncated]"
        selected_contents.append((rel, txt))
        used += len(txt)

    result = {
        "ok": True,
        "title_id": tid,
        "github_url": f"https://github.com/{repo}/tree/{urllib.parse.quote(branch)}/dm/games/{tid}",
        "all_paths": sorted(all_paths),
        "files": selected_contents,
    }
    with _cache_lock:
        _folder_cache[cache_key] = (now, result)
    return result


def call_chat_completion(
    endpoint: str,
    api_key: str,
    model: str,
    messages: list[dict],
    provider: str = "openrouter",
    max_tokens: int = 750,
    timeout: int = 45,
) -> tuple[bool, str]:
    """Call any OpenAI-compatible Chat Completions endpoint using Python stdlib."""
    ok, norm_url = validate_endpoint_url(endpoint)
    if not ok:
        return False, norm_url
    model = (model or "").strip()
    if not model:
        return False, "Model name is required."

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    is_openrouter = provider == "openrouter" or "openrouter.ai" in norm_url.lower()
    if is_openrouter:
        headers["HTTP-Referer"] = APP_REFERER
        headers["X-Title"] = "NXNative News"

    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.25,
        "max_tokens": max_tokens,
    }
    if is_openrouter:
        payload["reasoning"] = {"effort": "low"}
    req = urllib.request.Request(
        norm_url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_raw = e.read().decode("utf-8", errors="replace")
            err_json = json.loads(err_raw)
            err_obj = err_json.get("error")
            if isinstance(err_obj, dict):
                err_body = err_obj.get("message") or err_obj.get("code") or ""
            elif isinstance(err_obj, str):
                err_body = err_obj
        except Exception:
            pass
        detail = f": {err_body[:180]}" if err_body else ""
        if e.code == 401:
            return False, f"AI authentication failed (HTTP 401){detail}"
        if e.code == 402:
            return False, f"AI provider billing/credits required (HTTP 402){detail}"
        if e.code == 429:
            return False, f"AI rate limit reached (HTTP 429){detail}"
        return False, f"AI endpoint returned HTTP {e.code}{detail}"
    except urllib.error.URLError as e:
        return False, f"Could not reach AI endpoint: {e.reason}"
    except TimeoutError:
        return False, "AI request timed out. Try a faster model or retry."
    except Exception as e:
        return False, f"AI request failed: {e}"

    choices = data.get("choices") or []
    if not choices:
        return False, "AI provider returned no completion choices."
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("text")]
        content = "\n".join(parts)
    text = re.sub(r"(?is)<think>.*?</think>\s*", "", (content or "")).strip()
    if not text:
        if msg.get("reasoning"):
            return False, "Model used its full token budget on internal reasoning before writing the summary. Click Regenerate or pick a faster non-reasoning model."
        return False, "AI provider returned an empty response."
    return True, text


def test_ai_connection(endpoint: str, api_key: str, model: str, provider: str = "openrouter") -> tuple[bool, str]:
    ok, res = call_chat_completion(
        endpoint=endpoint,
        api_key=api_key,
        model=model,
        provider=provider,
        messages=[{"role": "user", "content": "Reply with OK."}],
        max_tokens=16,
        timeout=20,
    )
    if not ok:
        return False, res
    return True, f"Connected ({model})"


def _format_device_context(device_info: dict | None) -> tuple[str, str]:
    """Sanitize client-detected device info into a display label and prompt context block."""
    if not isinstance(device_info, dict):
        return "", ""

    def clean(k: str, maxlen: int = 80) -> str:
        v = device_info.get(k)
        if v is None or v == "":
            return ""
        return str(v).replace("\r", " ").replace("\n", " ").strip()[:maxlen]

    custom = clean("custom_label", 120)
    dtype = clean("device_type", 32)
    os_str = clean("os", 48)
    arch = clean("arch", 24)
    gpu = clean("gpu", 96)
    cores = clean("cpu_cores", 16)
    mem = clean("memory_gb", 24)
    screen = clean("screen", 32)
    label = custom or clean("label", 120)

    details = []
    if custom:
        details.append(f"User-specified device: {custom}")
    if dtype:
        details.append(f"Device type: {dtype}")
    if os_str:
        details.append(f"OS: {os_str}")
    if arch:
        details.append(f"CPU architecture: {arch}")
    if gpu:
        details.append(f"GPU / SoC renderer: {gpu}")
    if cores:
        details.append(f"Logical CPU cores: {cores}")
    if mem:
        details.append(f"Memory: {mem}")
    if screen:
        details.append(f"Display: {screen}")

    if not details:
        return "", ""
    if not label:
        label = " · ".join(p for p in (dtype or os_str, gpu, f"{cores} cores" if cores else "") if p)[:120]
    block = "User's Target Device (auto-detected from browser):\n" + "\n".join(f"- {d}" for d in details)
    return label, block


_STATUS_LINE_RE = re.compile(r"^[\s>*_`#-]*STATUS\s*[:\-]\s*[*_`\[]*([^\r\n*_`\]]+)[*_`\]]*\s*$", re.IGNORECASE)
_STATUS_REASON_RE = re.compile(r"^[\s>*_`#-]*STATUS[_\s]?REASON\s*[:\-]\s*(.+?)\s*$", re.IGNORECASE)

_STATUS_LABELS = {
    "playable": "Playable",
    "ingame": "In-Game",
    "bootable": "Bootable",
    "unplayable": "Not Playable",
    "unknown": "Unknown",
}


def _normalize_status_value(raw: str) -> tuple[str, str]:
    if "|" in (raw or ""):
        return "unknown", _STATUS_LABELS["unknown"]
    low = re.sub(r"\s+", " ", (raw or "").strip().lower())
    if any(k in low for k in ("not playable", "unplayable", "doesn't boot", "does not boot", "won't boot", "fails to boot", "broken", "crash")):
        return "unplayable", _STATUS_LABELS["unplayable"]
    if any(k in low for k in ("in-game", "in game", "ingame", "partial")):
        return "ingame", _STATUS_LABELS["ingame"]
    if any(k in low for k in ("bootable", "boots", "intro", "menu", "title screen")):
        return "bootable", _STATUS_LABELS["bootable"]
    if "playable" in low:
        return "playable", _STATUS_LABELS["playable"]
    return "unknown", _STATUS_LABELS["unknown"]


def _extract_playability_status(text: str) -> tuple[str, str, str, str]:
    """Parse `STATUS:` and `STATUS_REASON:` lines from AI output and strip them from Markdown."""
    raw_text = (text or "").strip()
    if not raw_text:
        return "unknown", _STATUS_LABELS["unknown"], "", ""

    lines = raw_text.splitlines()
    code = ""
    label = ""
    reason = ""
    remove_indices: set[int] = set()
    checked = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if not code:
            m = _STATUS_LINE_RE.match(stripped)
            if m and "|" not in m.group(1):
                code, label = _normalize_status_value(m.group(1))
                remove_indices.add(idx)
                continue
        if not reason:
            rm = _STATUS_REASON_RE.match(stripped)
            if rm:
                reason = rm.group(1).strip().strip("*` ")[:260]
                remove_indices.add(idx)
                continue
        checked += 1
        if checked >= 4:
            break

    if remove_indices:
        cleaned = "\n".join(l for i, l in enumerate(lines) if i not in remove_indices).lstrip("\r\n ")
    else:
        cleaned = raw_text

    if code:
        return code, label, reason, cleaned

    # Fallback: scan the Playability & Status section only (ignoring any lines with '|')
    sec_match = re.search(r"(?is)###\s*playability\s*&?\s*status(.*?)(?:\n###\s|$)", cleaned)
    raw_sample = sec_match.group(1) if sec_match else ""
    sample = "\n".join(l for l in raw_sample.splitlines() if "|" not in l).lower()
    if re.search(r"\b(not\s+playable|unplayable|doesn't\s+boot|does\s+not\s+boot|won't\s+boot|fails\s+to\s+boot|crashes\s+(?:on|at)\s+launch)\b", sample):
        return "unplayable", _STATUS_LABELS["unplayable"], reason, cleaned
    if re.search(r"\b(in-game|in\s+game|reaches\s+gameplay|enters\s+gameplay)\b", sample):
        return "ingame", _STATUS_LABELS["ingame"], reason, cleaned
    if re.search(r"\b(bootable|boots\s+to|reaches\s+(?:title|menu|intro))\b", sample):
        return "bootable", _STATUS_LABELS["bootable"], reason, cleaned
    if re.search(r"\bplayable\b", sample):
        return "playable", _STATUS_LABELS["playable"], reason, cleaned
    return "unknown", _STATUS_LABELS["unknown"], reason, cleaned


def summarize_game(
    user_id: int,
    title_id: str,
    ai_cfg: dict,
    force_refresh: bool = False,
    device_info: dict | None = None,
) -> dict:
    """Fetch dm/games/<TITLE_ID> + recent commits and generate a practical AI summary."""
    tid = (title_id or "").strip().upper()
    if not analyzer.TITLE_ID_RE.fullmatch(tid):
        return {"ok": False, "error": "Invalid Title ID."}

    provider = (ai_cfg.get("provider") or "openrouter").strip().lower()
    endpoint = (ai_cfg.get("endpoint") or "").strip()
    model = (ai_cfg.get("model") or "").strip()
    api_key = (ai_cfg.get("api_key") or "").strip()
    key_optional = bool(AI_PRESETS.get(provider, {}).get("key_optional"))

    if not endpoint or not model or (not api_key and not key_optional):
        return {
            "ok": False,
            "code": "AI_NOT_CONFIGURED",
            "error": "Configure your AI provider, model, and API key in Settings first.",
        }

    device_label, device_block = _format_device_context(device_info)
    cache_key = (user_id, tid, model, device_label[:80])
    now = time.time()
    if not force_refresh:
        with _cache_lock:
            cached = _summary_cache.get(cache_key)
            if cached and (now - cached[0]) < SUMMARY_CACHE_TTL_SEC:
                return {**cached[1], "cached": True}

    settings = db.get_settings(decrypt_secrets=True)
    repo = settings.get("repo", "seedds/nxnative").strip()
    branch = settings.get("branch", "main").strip()
    gh_token = settings.get("github_token", "").strip()

    games = db.get_all_games()
    game_info = games.get(tid, {"name": f"Title {tid}", "platform": "Switch 2" if tid.startswith("0400") else "Switch"})
    game_name = game_info.get("name") or f"Title {tid}"
    platform = game_info.get("platform") or ("Switch 2" if tid.startswith("0400") else "Switch")

    folder = fetch_game_folder_context(tid, repo, branch, token=gh_token)
    if not folder.get("ok"):
        return {"ok": False, "error": folder.get("error", "Could not fetch game folder.")}

    recent_commits = db.get_commits(limit=8, game=tid, include_files=False)
    commit_lines = [
        f"- {c['short_sha']} ({c['date'][:10]}): {c['subject']}" + (f" — {c['summary']}" if c.get("summary") else "")
        for c in recent_commits
    ]

    files_block_parts = []
    for rel, txt in folder["files"]:
        files_block_parts.append(f"### File: {rel}\n```\n{txt}\n```")

    user_prompt = (
        f"Game: {game_name}\n"
        f"Title ID: {tid}\n"
        f"Platform: {platform}\n"
        f"GitHub Folder: {folder['github_url']}\n"
        f"All files in folder: {', '.join(folder['all_paths']) or '(none)'}\n\n"
        + (device_block + "\n\n" if device_block else "")
        + ("Recent commits affecting this game:\n" + "\n".join(commit_lines) + "\n\n" if commit_lines else "")
        + ("\n\n".join(files_block_parts) if files_block_parts else "No readable text files found in this folder.")
    )

    system_prompt = (
        "You are an expert analyst for the nxnative Nintendo Switch / Switch 2 static recompiler project (macOS Apple Silicon & iOS/iPadOS Metal). "
        "Given the real files from dm/games/<TITLE_ID>, recent commits, and the user's detected device, write a concise, practical guide.\n"
        "Start your response with EXACTLY these two lines (no preamble):\n"
        "STATUS: <one of: Playable, In-Game, Bootable, Not Playable, Unknown>\n"
        "STATUS_REASON: <one short sentence explaining why you chose this status for the user's device, citing the repo evidence>\n\n"
        "Then use these exact Markdown headings (keep each section tight, 2-4 bullets max, no fluff):\n"
        "### Playability & Status\n"
        "### How to Run Well (For Your Device)\n"
        "### Key Files & Patches\n"
        "### Recent Progress\n\n"
        "Status criteria (judge specifically for the user's detected device, e.g. Mac vs iPhone):\n"
        "- Playable: Runs through gameplay well on the user's device with no major blockers.\n"
        "- In-Game: Enters gameplay on the user's device, but has notable issues, crashes, or later areas remain untested/WIP.\n"
        "- Bootable: Only boots to intro, title screen, or menus without reaching gameplay.\n"
        "- Not Playable: Fails to boot or crashes immediately on launch on the user's device.\n"
        "- Unknown: Playability status is not documented in the repo files or commits yet.\n\n"
        "Rules:\n"
        "- Ground every flag, setting, patch, FPS/resolution note, and issue strictly in the provided files and commits.\n"
        "- Tailor 'How to Run Well (For Your Device)' to the user's detected device (e.g. Mac Apple Silicon vs iPhone/iPad: Metal shader compilation, memory/RAM headroom on iPhone vs Mac, resolution/FPS trade-offs, and any device-relevant workarounds).\n"
        "- Highlight any build/runtime flags, game.tsv settings, shader/audio/controller workarounds, or known crashes.\n"
        "- If a detail is not mentioned in the files, say it is not documented in the repo yet — never invent game flags or unverified performance claims."
    )

    ok, summary_text = call_chat_completion(
        endpoint=endpoint,
        api_key=api_key,
        model=model,
        provider=provider,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=2400,
        timeout=60,
    )
    if not ok:
        return {"ok": False, "error": summary_text}

    status_code, status_label, status_reason, cleaned_summary = _extract_playability_status(summary_text)

    result = {
        "ok": True,
        "title_id": tid,
        "game_name": game_name,
        "model": model,
        "provider": provider,
        "device_label": device_label,
        "status": status_code,
        "status_label": status_label,
        "status_reason": status_reason,
        "github_url": folder["github_url"],
        "files_analyzed": [rel for rel, _ in folder["files"]],
        "summary": cleaned_summary,
        "cached": False,
    }
    with _cache_lock:
        _summary_cache[cache_key] = (now, result)
    return result
