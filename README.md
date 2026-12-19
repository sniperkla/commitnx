# NXNative Commit News

A lightweight, zero-dependency local news dashboard for `seedds/nxnative` commits on macOS.

## What It Solves

When a launcher like NX Play tells you there are new `nxnative` commits, it can be hard to tell **which games actually got updated** and **what each commit changes**. This app:

- **Maps Title IDs to real game names** automatically by reading `dm/games/<title_id>/game.tsv` from the repository.
- **Identifies affected games** from both modified file paths (`dm/games/<title_id>/...`) and commit messages/aliases (Switch 1 & Switch 2).
- **Flags Shader Chain changes** so you immediately know whether rebuilding a game will trigger a full shader re-translation.
- **Summarizes commits into plain-English news** grouped by category (`Game Profile`, `Shader Chain`, `Graphics / Metal`, `Host / Horizon`, `NSO Rewriter`, `Launcher / GUI`, `Build / Tools`, `Docs`).
- **Tracks what's new since your last check** with a top digest banner, **My Games Watchlist**, and optional **macOS desktop notifications**.

## Quick Start

Double-click **`Start NXNative News.command`** in this folder, or run in Terminal:

```bash
cd "/Users/katanyoo/Desktop/nxnative commit"
python3 server.py
```

Your browser will open automatically to the local dashboard (default port `8765`).

## Optional: Higher GitHub Rate Limit

Without a token, GitHub allows 60 API requests/hour (which is enough for normal polling because commits and file lists are cached locally in `nxnative_news.db`, and game names are fetched via `raw.githubusercontent.com`).

To unlock 5,000 requests/hour for deeper commit file history, click the **⚙ Settings** button in the top-right corner and paste a read-only GitHub Personal Access Token.
