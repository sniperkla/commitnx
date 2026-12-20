"""Analyze nxnative commits to identify affected games, shader-chain impact, and plain-English news."""

import re

# Regex matching Switch 1 (0100...) and Switch 2 (0400...) 16-hex Title IDs
TITLE_ID_RE = re.compile(r"\b(0[14]00[0-9A-Fa-f]{12})\b")
GAME_PATH_RE = re.compile(r"(?:^|/)dm/games/(0[14]00[0-9A-Fa-f]{12})(?:/|$)")
GAME_TSV_PATH_RE = re.compile(r"(?:^|/)dm/games/(0[14]00[0-9A-Fa-f]{12})/game\.tsv$", re.I)

# Common short names / aliases used in nxnative commit messages -> canonical display name
GAME_ALIASES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:totk|tears of the kingdom)\b", re.I), "The Legend of Zelda: Tears of the Kingdom"),
    (re.compile(r"\b(?:botw|breath of the wild)\b", re.I), "The Legend of Zelda: Breath of the Wild"),
    (re.compile(r"\b(?:oot|ocarina of time)\b", re.I), "The Legend of Zelda: Ocarina of Time"),
    (re.compile(r"\b(?:link'?s awakening)\b", re.I), "The Legend of Zelda: Link's Awakening"),
    (re.compile(r"\b(?:echoes of wisdom)\b", re.I), "The Legend of Zelda: Echoes of Wisdom"),
    (re.compile(r"\b(?:mhs3|monster hunter stories 3|twisted reflection)\b", re.I), "Monster Hunter Stories 3: Twisted Reflection"),
    (re.compile(r"\b(?:mhr|mh rise|monster hunter rise)\b", re.I), "Monster Hunter Rise"),
    (re.compile(r"\b(?:dk bananza|donkey kong bananza|bananza)\b", re.I), "Donkey Kong Bananza"),
    (re.compile(r"\b(?:mario odyssey|super mario odyssey|smo)\b", re.I), "Super Mario Odyssey"),
    (re.compile(r"\b(?:mario wonder|super mario bros\.? wonder)\b", re.I), "Super Mario Bros. Wonder"),
    (re.compile(r"\b(?:mario galaxy|super mario galaxy)\b", re.I), "Super Mario Galaxy"),
    (re.compile(r"\b(?:mario kart world|mk world)\b", re.I), "Mario Kart World"),
    (re.compile(r"\b(?:mario kart 8|mk8d)\b", re.I), "Mario Kart 8 Deluxe"),
    (re.compile(r"\b(?:luigi'?s mansion 3|lm3)\b", re.I), "Luigi's Mansion 3"),
    (re.compile(r"\b(?:luigi'?s mansion 2)\b", re.I), "Luigi's Mansion 2 HD"),
    (re.compile(r"\b(?:metroid prime 4|mp4)\b", re.I), "Metroid Prime 4: Beyond"),
    (re.compile(r"\b(?:metroid prime remastered)\b", re.I), "Metroid Prime Remastered"),
    (re.compile(r"\b(?:metroid dread)\b", re.I), "Metroid Dread"),
    (re.compile(r"\b(?:xenoblade(?: chronicles)? 3|xc3)\b", re.I), "Xenoblade Chronicles 3"),
    (re.compile(r"\b(?:xenoblade(?: chronicles)? x|xcx)\b", re.I), "Xenoblade Chronicles X"),
    (re.compile(r"\b(?:xenoblade(?: chronicles)? 2|xc2)\b", re.I), "Xenoblade Chronicles 2"),
    (re.compile(r"\b(?:fire emblem engage|fe engage)\b", re.I), "Fire Emblem Engage"),
    (re.compile(r"\b(?:fire emblem three houses|fe3h)\b", re.I), "Fire Emblem: Three Houses"),
    (re.compile(r"\b(?:pokemon legends z-?a|legends z-?a)\b", re.I), "Pokémon Legends: Z-A"),
    (re.compile(r"\b(?:pokemon scarlet|pokemon violet|scarlet/violet)\b", re.I), "Pokémon Scarlet / Violet"),
    (re.compile(r"\b(?:animal crossing|acnh)\b", re.I), "Animal Crossing: New Horizons"),
    (re.compile(r"\b(?:smash ultimate|ssbu)\b", re.I), "Super Smash Bros. Ultimate"),
    (re.compile(r"\b(?:splatoon 3)\b", re.I), "Splatoon 3"),
    (re.compile(r"\b(?:pikmin 4)\b", re.I), "Pikmin 4"),
    (re.compile(r"\b(?:nier:? ?automata)\b", re.I), "NieR:Automata"),
    (re.compile(r"\b(?:bayonetta 3)\b", re.I), "Bayonetta 3"),
    (re.compile(r"\b(?:astral chain)\b", re.I), "Astral Chain"),
    (re.compile(r"\b(?:hollow knight|silksong)\b", re.I), "Hollow Knight / Silksong"),
    (re.compile(r"\b(?:cuphead)\b", re.I), "Cuphead"),
    (re.compile(r"\b(?:balatro)\b", re.I), "Balatro"),
    (re.compile(r"\b(?:hades(?: ii| 2)?)\b", re.I), "Hades"),
    (re.compile(r"\b(?:persona 5|p5r)\b", re.I), "Persona 5 Royal"),
    (re.compile(r"\b(?:octopath traveler)\b", re.I), "Octopath Traveler"),
    (re.compile(r"\b(?:dragon quest)\b", re.I), "Dragon Quest"),
    (re.compile(r"\b(?:final fantasy resonance)\b", re.I), "FINAL FANTASY RESONANCE"),
    (re.compile(r"\b(?:tomodachi life)\b", re.I), "Tomodachi Life: Living the Dream"),
    (re.compile(r"\b(?:kirby and the forgotten land|kirby)\b", re.I), "Kirby and the Forgotten Land"),
    (re.compile(r"\b(?:doom 3)\b", re.I), "DOOM 3"),
    (re.compile(r"\b(?:diablo ii|d2r)\b", re.I), "Diablo II: Resurrected"),
    (re.compile(r"\b(?:resident evil)\b", re.I), "Resident Evil"),
]

# Paths & keywords that indicate a shader translation chain change (forces shader rebuild)
SHADER_CHAIN_PATH_PATTERNS = (
    "dm/gfx/xlate",
    "dm/gfx/shader",
    "dm/gfx/tools/shader",
    "dm/gfx/tools/dmsh",
    "dm/chain/",
    "shader_split",
    "dmsh_build",
    "dmsh_mesh",
    "spirv",
    "nvn_shader",
    "maxwell",
    "ampere",
    "shader_facts_manual.tsv",
)

SHADER_CHAIN_SUBJECT_RE = re.compile(
    r"(?:^|\b)(?:chain/shaders?|gfx/xlate|gfx/shaders?|dmsh|shader[\s_-]?(?:chain|xlate|split|compiler|ir|translate|translation|retranslate))",
    re.I,
)


def parse_game_tsv_header(content: str, title_id: str) -> dict:
    """Extract human-readable game name and platform from a dm/games/<id>/game.tsv file."""
    platform = "Switch 2" if title_id.upper().startswith("0400") else "Switch"
    name = ""
    raw_header = ""

    lines = content.splitlines()
    for line in lines[:12]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            clean = stripped.lstrip("#").strip()
            if not raw_header and clean:
                raw_header = clean
            # Common pattern: "Game profile of Luigi's Mansion 3 (Switch, update 1.4.0...)"
            m = re.match(r"Game profile (?:of|for)\s+(.+?)(?:\s*\(|$)", clean, re.I)
            if m:
                name = m.group(1).strip()
                if "switch 2" in clean.lower():
                    platform = "Switch 2"
                break
            # Fallback: "# Super Mario Odyssey — ..."
            if not name and not clean.lower().startswith("format:"):
                candidate = re.split(r"\s*[\(\—\–\|]", clean)[0].strip()
                if 2 <= len(candidate) <= 80:
                    name = candidate
        else:
            # Key-value TSV line, e.g. "name\tSuper Mario Odyssey" or "title\t..."
            parts = stripped.split("\t", 1)
            if len(parts) == 2 and parts[0].strip().lower() in ("name", "title", "game_name", "display_name"):
                name = parts[1].strip()
                break

    if not name:
        name = f"Title {title_id.upper()}"

    return {
        "title_id": title_id.upper(),
        "name": name,
        "platform": platform,
        "raw_header": raw_header,
    }


def _detect_category(subject: str, files: list[dict], affected_games: list[dict], shader_changed: bool) -> str:
    subj_low = subject.lower()
    paths = [f.get("filename", "").lower() for f in files]

    # Check explicit prefix first
    if subj_low.startswith(("games/", "profile/", "profiles/")):
        return "Game Profile"
    if shader_changed or subj_low.startswith(("chain/", "gfx/xlate", "gfx/shader")):
        return "Shader Chain"
    if subj_low.startswith(("gfx/", "nvn/", "metal/", "vk/", "gl/")):
        return "Graphics / Metal"
    if subj_low.startswith(("host/", "hle/", "horizon/", "kernel/", "audio/", "fs/", "hid/", "input/")):
        return "Host / Horizon"
    if subj_low.startswith(("nso/", "rewriter/", "patch_nso", "jit/", "cpu/")):
        return "NSO Rewriter"
    if subj_low.startswith(("gui/", "launcher/", "app/", "ios/", "macos/")):
        return "Launcher / GUI"
    if subj_low.startswith(("ci/", "build/", "scripts/", "tools/", "win/")):
        return "Build / Tools"
    if subj_low.startswith(("docs/", "readme")):
        return "Docs"

    # Fall back to file paths
    if paths:
        if all(p.startswith("dm/games/") for p in paths):
            return "Game Profile"
        if any("dm/games/" in p for p in paths) and affected_games:
            return "Game Profile"
        if any(p.startswith(("dm/gfx/", "nvn", "metal")) or "nvn" in p for p in paths):
            return "Graphics / Metal"
        if any(p.startswith(("dm/host/", "host/", "hle/")) for p in paths):
            return "Host / Horizon"
        if any("nso" in p or "rewriter" in p for p in paths):
            return "NSO Rewriter"
        if any(p.startswith(("gui/", "launcher/", "ios/", "macos/")) for p in paths):
            return "Launcher / GUI"
        if all(p.startswith("docs/") or p.endswith(".md") for p in paths):
            return "Docs"
        if any(p.startswith((".github/", "scripts/", "tools/", "ci/")) for p in paths):
            return "Build / Tools"

    if affected_games:
        return "Game Profile"
    return "Core / Engine"


def _describe_game_files(game_files: list[str]) -> str:
    tags = []
    joined = " ".join(game_files).lower()
    if "game.tsv" in joined:
        tags.append("profile config")
    if "pso_manifest" in joined:
        tags.append("shader prewarm list")
    if "shader_facts" in joined:
        tags.append("manual shader translation rules")
    if "validated.tsv" in joined:
        tags.append("validation status")
    if "geo_mesh" in joined:
        tags.append("geometry/mesh shader pairs")
    if "vk_capture" in joined or "gl_capture" in joined:
        tags.append("captured runtime shaders")
    if "readme.md" in joined:
        tags.append("game notes")
    if "bench.tsv" in joined:
        tags.append("benchmark route")
    if not tags:
        return "game profile files"
    if len(tags) == 1:
        return tags[0]
    return ", ".join(tags[:-1]) + f" & {tags[-1]}"


def analyze_commit(commit_raw: dict, games_registry: dict[str, dict]) -> dict:
    """
    Enrich a commit dictionary with:
    - affected_games: list of {"name": ..., "title_id": ..., "platform": ..., "source": "files"|"message", "is_new": bool}
    - has_new_game: bool (True when a brand-new dm/games/<tid>/game.tsv is added)
    - shader_chain_changed: bool
    - is_global_impact: bool
    - category: str
    - headline: str
    - summary: str
    """
    subject = (commit_raw.get("subject") or "").strip()
    body = (commit_raw.get("body") or "").strip()
    files = commit_raw.get("files") or []
    full_text = f"{subject}\n{body}"

    found_by_key: dict[str, dict] = {}
    game_file_map: dict[str, list[str]] = {}
    added_game_tids: set[str] = set()

    # 1. Exact Title IDs from modified file paths (highest confidence)
    for f in files:
        fname = f.get("filename", "")
        if (f.get("status") or "").lower() == "added":
            m_tsv = GAME_TSV_PATH_RE.search(fname)
            if m_tsv:
                added_game_tids.add(m_tsv.group(1).upper())
        m = GAME_PATH_RE.search(fname)
        if m:
            tid = m.group(1).upper()
            game_file_map.setdefault(tid, []).append(fname)
            reg = games_registry.get(tid)
            found_by_key[tid] = {
                "title_id": tid,
                "name": reg["name"] if reg else f"Title {tid}",
                "platform": reg["platform"] if reg else ("Switch 2" if tid.startswith("0400") else "Switch"),
                "source": "files",
            }

    # 2. Title IDs mentioned directly in commit message
    for m in TITLE_ID_RE.finditer(full_text):
        tid = m.group(1).upper()
        if tid not in found_by_key:
            reg = games_registry.get(tid)
            found_by_key[tid] = {
                "title_id": tid,
                "name": reg["name"] if reg else f"Title {tid}",
                "platform": reg["platform"] if reg else ("Switch 2" if tid.startswith("0400") else "Switch"),
                "source": "message",
            }

    # 3. Registry game names mentioned in commit message (skip generic single-word technical terms like "Dispatch")
    lower_text = full_text.lower()
    existing_names_lower = {g["name"].lower() for g in found_by_key.values()}
    for tid, reg in games_registry.items():
        gname = reg["name"]
        if gname.startswith("Title "):
            continue
        words = gname.split()
        if len(words) < 2 and len(gname) < 10:
            continue
        if len(gname) >= 6 and gname.lower() not in existing_names_lower:
            if re.search(r"\b" + re.escape(gname.lower()) + r"\b", lower_text):
                found_by_key[tid] = {
                    "title_id": tid,
                    "name": gname,
                    "platform": reg["platform"],
                    "source": "message",
                }
                existing_names_lower.add(gname.lower())

    # 4. Known aliases (TotK, BotW, MHS3, DK Bananza, etc.)
    for pattern, canonical in GAME_ALIASES:
        if canonical.lower() in existing_names_lower:
            continue
        if pattern.search(full_text):
            # Try to link to a registry Title ID if we have one
            matched_tid = ""
            matched_platform = "Switch"
            for tid, reg in games_registry.items():
                if canonical.lower() in reg["name"].lower() or reg["name"].lower() in canonical.lower():
                    matched_tid = tid
                    matched_platform = reg["platform"]
                    break
            key = matched_tid or canonical.lower()
            if key not in found_by_key:
                found_by_key[key] = {
                    "title_id": matched_tid,
                    "name": canonical,
                    "platform": matched_platform,
                    "source": "message",
                }
                existing_names_lower.add(canonical.lower())

    affected_games = []
    for g in found_by_key.values():
        g["is_new"] = bool(g.get("title_id") and g["title_id"] in added_game_tids)
        affected_games.append(g)
    has_new_game = bool(added_game_tids)

    # 5. Detect shader chain changes
    shader_chain_changed = bool(SHADER_CHAIN_SUBJECT_RE.search(subject))
    if not shader_chain_changed and files:
        for f in files:
            fname = f.get("filename", "").lower()
            if any(pat in fname for pat in SHADER_CHAIN_PATH_PATTERNS):
                shader_chain_changed = True
                break

    category = _detect_category(subject, files, affected_games, shader_chain_changed)

    # Determine if this commit has broad/global impact across games
    is_global_impact = (
        category in ("Shader Chain", "Graphics / Metal", "Host / Horizon", "NSO Rewriter", "Core / Engine")
        and (not affected_games or any(not f.get("filename", "").startswith("dm/games/") for f in files))
    )

    # 6. Build a clear plain-English headline & summary
    # Strip technical prefix for cleaner news headline
    clean_subj = re.sub(r"^[a-z0-9_./-]+:\s*", "", subject, flags=re.I).strip()
    if clean_subj:
        clean_subj = clean_subj[0].upper() + clean_subj[1:]
    else:
        clean_subj = subject

    if affected_games:
        game_names = [g["name"] for g in affected_games]
        if len(game_names) == 1:
            headline = f"{game_names[0]} — {clean_subj}"
        elif len(game_names) <= 3:
            headline = f"{', '.join(game_names)} — {clean_subj}"
        else:
            headline = f"{game_names[0]} & {len(game_names) - 1} more games — {clean_subj}"
    else:
        headline = clean_subj

    summary_parts = []
    if has_new_game:
        new_names = [g["name"] for g in affected_games if g.get("is_new")]
        if len(new_names) == 1:
            summary_parts.append(f"Adds new game profile for {new_names[0]}.")
        elif len(new_names) <= 3:
            summary_parts.append(f"Adds new game profiles for {', '.join(new_names)}.")
        else:
            summary_parts.append(f"Adds {len(new_names)} new game profiles.")
    elif affected_games and game_file_map:
        all_gfiles = [fn for flist in game_file_map.values() for fn in flist]
        what = _describe_game_files(all_gfiles)
        if len(affected_games) == 1:
            summary_parts.append(f"Directly updates {what} for {affected_games[0]['name']}.")
        else:
            summary_parts.append(f"Directly updates {what} across {len(affected_games)} games.")
    elif affected_games:
        names_str = ", ".join(g["name"] for g in affected_games[:3])
        summary_parts.append(f"Mentions or targets {names_str}.")

    if shader_chain_changed:
        if affected_games and all(f.get("filename", "").startswith("dm/games/") for f in files) and files:
            summary_parts.append("Modifies per-game shader rules (re-translates shaders only for this game).")
        else:
            summary_parts.append("Changes the shared shader translation chain — rebuilding any game will re-translate its shaders.")
    elif category == "Graphics / Metal":
        summary_parts.append("Updates the NVN/Vulkan-to-Metal graphics layer; can fix rendering glitches or crashes across multiple games.")
    elif category == "Host / Horizon":
        summary_parts.append("Updates the Horizon OS HLE host layer (kernel, filesystem, audio, or input) shared by games.")
    elif category == "NSO Rewriter":
        summary_parts.append("Updates the ARM64 NSO binary rewriter used when packaging games.")
    elif category == "Launcher / GUI":
        summary_parts.append("Updates the macOS/iOS app shell or launcher interface.")
    elif category == "Build / Tools":
        summary_parts.append("Updates build scripts, packaging tools, or CI checks.")
    elif category == "Docs":
        summary_parts.append("Documentation or game compatibility notes update (no rebuild needed).")

    # Include first concise sentence of body if helpful
    if body:
        first_para = body.split("\n\n")[0].replace("\n", " ").strip()
        if first_para and not first_para.lower().startswith(("signed-off-by", "co-authored-by")):
            if len(first_para) > 220:
                first_para = first_para[:217].rstrip() + "..."
            summary_parts.append(first_para)

    enriched = dict(commit_raw)
    enriched["affected_games"] = affected_games
    enriched["has_new_game"] = has_new_game
    enriched["shader_chain_changed"] = shader_chain_changed
    enriched["is_global_impact"] = is_global_impact
    enriched["category"] = category
    enriched["headline"] = headline
    enriched["summary"] = " ".join(summary_parts) if summary_parts else clean_subj
    return enriched
