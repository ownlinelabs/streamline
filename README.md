# Streamline

> **Part of [Ownline Labs](https://github.com/ownlinelabs)** — *Local-first apps you actually own.*

**[View Full-Screen Screenshot Gallery](https://jackberrycarter.github.io/streamline/)**

A self-managing Plex media automation and curation toolkit — IMDb-powered
"Best Of TV" auto-curation, shared holiday episode collections, hardlink-safe
download reclaiming, delete-protection guardrails, and clean end-to-end show
removal, all written in standard-library Python with zero external packages.

## Why this exists

A big Plex library with family and friends quickly turns into a second job if
you have to babysit disk space, clear dead downloads, stop Radarr from
re-downloading movies you just deleted, or build seasonal collections by hand.
Streamline is the collection of small, focused, standard-library Python tools
I built to make a home media server take care of itself.

I'm not a professional programmer — every tool here was built by directing AI
coding assistants against my real Plex, Sonarr, Radarr, Seerr, and qBittorrent
stack, with strict dry-run modes and safety caps so nothing ever deletes the
wrong file.

## What's included

### `curator/` — Smart Plex Playlists & Shared Collections
- **`best_of_tv.py`** — Downloads official IMDb ratings and episode datasets,
  finds the top 5 highest-rated episodes from *every* TV show in your Plex
  library (verified by episode title), saves a durable manifest, and maintains
  both your admin playlist and a shared `"Best Of TV"` library collection for
  every Plex user.
- **`holiday_collections.py`** — Mirrors private admin episode playlists
  (Halloween, Thanksgiving, Christmas) into shared TV-library collections in
  place so every user on your server sees seasonal specials without losing
  artwork or collection IDs.
- **`halloween_playlist.py`, `thanksgiving_playlist.py`, `xmas_playlist.py`**
  — Curated seasonal episode playlist builders across classic and modern TV.

### `autopilot/` — Space Management & Guardrails
- **`downloads_janitor.py`** — Nightly downloads cleanup that respects active
  seeds, never touches manual downloads outside automated arr category folders,
  and understands hardlinks so linked library files stay untouched.
- **`reclaim_downloads.py`** — Hardlink-aware space reclaimer with a strict
  safety ceiling so an unexpected mount glitch or bad state can never wipe a
  folder.
- **`plex_cull_guard.py`** — Closes the annoying gap where deleting a movie
  directly inside Plex causes Radarr to silently re-download it before its
  daily disk scan notices.
- **`library_dupes.py`** — Finds duplicate episode/movie files in Plex with
  configurable skip-show lists, dry-run previews, and a hard safety cap.
- **`remove_show.py`** — Cleanly removes a retired show across Sonarr, Seerr,
  and Plex in one command — automatically aborting on fuzzy matches or active
  seeds.

## Running it

Every script uses Python 3 standard library only (no `pip install`). Copy
`.env.example`, export `PLEX_URL` and `PLEX_TOKEN` (and adjust your local arr
URLs/paths in the autopilot scripts), and test with `--dry-run` first:

```bash
export PLEX_URL="http://localhost:32400"
export PLEX_TOKEN="your-plex-token"

python3 curator/best_of_tv.py --refresh
python3 curator/holiday_collections.py
```

## The Ownline Labs Suite

Local-first, self-hosted apps built to run on hardware you own — no subscriptions, no cloud lock-in.

| App | Domain | What it does |
|---|---|---|
| **[Cashline](https://github.com/jackberrycarter/cashline)** | Money | Household cash-flow register, envelope budget, bank sync & AI Coach |
| **[Lifeline](https://github.com/jackberrycarter/lifeline)** | Health | Nutrition, weight & workout tracker with label scanning & AI Coach |
| **[Homeline](https://github.com/jackberrycarter/homeline)** | Home | Home Assistant live-wallpaper dashboard & local private voice stack |
| **Streamline** *(this app)* | Media | Self-managing Plex media autopilot, curation & safe space reclaimer |
| **[Playline](https://github.com/jackberrycarter/playline)** | Gaming | PlayStation playtime tracker, trophy face-offs & squad leaderboard |

## License

MIT — see `LICENSE`.
