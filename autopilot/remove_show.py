#!/usr/bin/env python3
"""Remove a TV show from Sonarr (+files), Jellyseerr, and Plex.

Dry-run by default. Pass --execute to actually delete.
API keys are read from their live config files at runtime -- none are stored here.

Usage:
  remove-show.py "show name"              # recon only
  remove-show.py "show name" --execute    # delete
  remove-show.py "show name" --id 123 --execute   # disambiguate by sonarr series id
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SONARR = "http://localhost:8989/api/v3"
SEERR = "http://localhost:5055/api/v1"
PLEX = "http://localhost:32400"
PLEX_PREFS = "/path/to/plex/Preferences.xml"
SEERR_SETTINGS = "~/docker/jellyseerr/config/settings.json"


def sonarr_key():
    out = subprocess.run(
        ["docker", "exec", "sonarr", "cat", "/config/config.xml"],
        capture_output=True, text=True, check=True).stdout
    return re.search(r"<ApiKey>([^<]+)</ApiKey>", out).group(1)


def seerr_key():
    with open(SEERR_SETTINGS) as f:
        return json.load(f)["main"]["apiKey"]


def plex_token():
    with open(PLEX_PREFS) as f:
        return re.search(r'PlexOnlineToken="([^"]+)"', f.read()).group(1)


def req(url, headers=None, method="GET"):
    r = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            body = resp.read()
            if not body:
                return None
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                return body.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return {"__error__": f"HTTP {e.code}: {e.read()[:300].decode('utf-8','replace')}"}
    except Exception as e:  # noqa: BLE001
        return {"__error__": str(e)}


def gb(n):
    return f"{n / 1e9:.1f} GB"


def norm(s):
    """Unicode-aware: keep alphanumerics from ANY script.

    The old version was re.sub(r'[^a-z0-9]', ...) which collapsed non-Latin
    titles (e.g. The Boys' Russian alt title 'Пацаны') to '' -- and '' is a
    substring of every query, so such a series matched ANY search. That nearly
    deleted a 146GB show. Never let a candidate normalize to empty.
    """
    return "".join(ch for ch in s.lower() if ch.isalnum())


def candidates(s):
    """Normalized (title, source) pairs for a series, empties dropped."""
    out = [(norm(s["title"]), "title")]
    for a in s.get("alternateTitles", []) or []:
        t = (a.get("title") or "").strip()
        if t:
            out.append((norm(t), f"alt:{t}"))
    return [(n, src) for n, src in out if n]


def main():
    args = [a for a in sys.argv[1:]]
    execute = "--execute" in args
    force = "--force" in args
    args = [a for a in args if a not in ("--execute", "--force")]
    forced_id = None
    if "--id" in args:
        i = args.index("--id")
        forced_id = int(args[i + 1])
        del args[i:i + 2]
    if not args:
        print("usage: remove-show.py \"show name\" [--id N] [--execute]")
        return 2
    query = args[0]

    sk = sonarr_key()
    hdr = {"X-Api-Key": sk}
    series = req(f"{SONARR}/series", hdr)
    if isinstance(series, dict):
        print("Sonarr error:", series)
        return 1

    q = norm(query)
    if not q:
        print(f"query {query!r} normalizes to nothing -- refusing")
        return 2

    # Tiered match. tier is recorded because --execute is only allowed to act
    # on an EXACT match; fuzzy hits must be confirmed with --id or --force.
    tier = None
    if forced_id is not None:
        matches = [s for s in series if s["id"] == forced_id]
        tier = "explicit-id"
    else:
        matches = [s for s in series if q == norm(s["title"])]
        tier = "exact-title"
        if not matches:
            matches = [s for s in series
                       if any(n == q for n, _ in candidates(s))]
            tier = "exact-alt-title"
        if not matches:
            # Substring, both sides >=5 normalized chars so short/degenerate
            # strings can't sweep in unrelated series.
            matches = [s for s in series
                       if any(len(n) >= 5 and len(q) >= 5 and (q in n or n in q)
                              for n, _ in candidates(s))]
            tier = "FUZZY-substring"

    if not matches:
        print(f"NO SONARR MATCH for {query!r}")
        close = [s["title"] for s in series
                 if q[:5] and q[:5] in norm(s["title"])][:10]
        if close:
            print("  did you mean:", ", ".join(close))
        return 1
    if len(matches) > 1:
        print(f"AMBIGUOUS -- {len(matches)} matches, re-run with --id:")
        for s in matches:
            print(f"  id={s['id']:<5} {s['title']} ({s.get('year')})  "
                  f"{gb(s['statistics']['sizeOnDisk'])}  {s['path']}")
        return 1

    s = matches[0]
    st = s["statistics"]
    print("=" * 68)
    print(f"QUERY    {query!r}  ->  match tier: {tier}")
    print(f"SONARR   id={s['id']}  {s['title']} ({s.get('year')})")
    print(f"  tvdbId   {s.get('tvdbId')}   tmdbId {s.get('tmdbId')}  imdb {s.get('imdbId')}")
    print(f"  path     {s['path']}")
    print(f"  on disk  {gb(st['sizeOnDisk'])}  ({st['episodeFileCount']} files, "
          f"{st['seasonCount']} seasons)  monitored={s['monitored']}")

    # ---- disk sanity ----
    du = subprocess.run(["du", "-sh", "--", s["path"]], capture_output=True, text=True)
    print(f"  du       {du.stdout.strip() or du.stderr.strip()}")

    # ---- Jellyseerr ----
    sek = seerr_key()
    shdr = {"X-Api-Key": sek}
    seerr_hits = []
    search = req(f"{SEERR}/search?query={urllib.parse.quote(s['title'])}&page=1", shdr)
    tmdb_ids = []
    if isinstance(search, dict) and "results" in search:
        for r in search["results"]:
            if r.get("mediaType") == "tv" and norm(r.get("name", "")) == norm(s["title"]):
                tmdb_ids.append(r["id"])
    for tid in tmdb_ids[:3]:
        det = req(f"{SEERR}/tv/{tid}", shdr)
        if isinstance(det, dict) and det.get("mediaInfo"):
            mi = det["mediaInfo"]
            seerr_hits.append((mi["id"], tid, det.get("name"), mi.get("status")))
    print(f"JELLYSEERR  {'media records: ' + str(seerr_hits) if seerr_hits else 'no media record (nothing to remove)'}")

    # ---- Plex ----
    pt = plex_token()
    pjson = {"Accept": "application/json"}
    pres = req(f"{PLEX}/library/sections/5/all?X-Plex-Token={pt}&type=2", pjson)
    plex_hits = []
    if isinstance(pres, dict):
        for d in pres.get("MediaContainer", {}).get("Metadata", []):
            if norm(d.get("title", "")) == norm(s["title"]):
                plex_hits.append((d["ratingKey"], d.get("title"), d.get("year")))
    print(f"PLEX      {'items: ' + str(plex_hits) if plex_hits else 'no library item matched by title'}")
    print("=" * 68)

    if not execute:
        print("DRY RUN -- nothing deleted. Re-run with --execute to remove.")
        return 0

    # SAFETY GATE: only an exact title match may be deleted unhesitatingly.
    # A fuzzy match means the query didn't actually name this show, so acting
    # on it risks deleting something the user never asked for.
    if tier == "FUZZY-substring" and not force:
        print(f"\nREFUSING TO DELETE -- {query!r} only matched {s['title']!r} "
              f"by loose substring, not by name.")
        print(f"  If that is genuinely the show you meant, re-run with "
              f"--id {s['id']} --execute")
        return 3

    # ================= EXECUTE =================
    print("\n>>> EXECUTING")

    # 1. Jellyseerr media record first (so it can be re-requested cleanly)
    for mid, tid, name, status in seerr_hits:
        r = req(f"{SEERR}/media/{mid}", shdr, method="DELETE")
        print(f"  jellyseerr: DELETE media/{mid} ({name}) -> "
              f"{'error: ' + str(r['__error__']) if isinstance(r, dict) and '__error__' in r else 'ok'}")

    # 2. Sonarr series + files
    url = (f"{SONARR}/series/{s['id']}?deleteFiles=true"
           f"&addImportListExclusion=false")
    r = req(url, hdr, method="DELETE")
    if isinstance(r, dict) and "__error__" in r:
        print(f"  sonarr: DELETE FAILED -> {r['__error__']}")
        return 1
    print(f"  sonarr: deleted series {s['id']} + files")

    # 3. Confirm folder is gone. Sonarr's DELETE returns before the recursive
    #    unlink finishes, and mergerfs caches dir entries, so poll rather than
    #    checking once -- a single check reports a false leftover.
    still = True
    for _ in range(15):
        if not os.path.exists(s["path"]):
            still = False
            break
        time.sleep(1)
    print(f"  disk: {s['path']} -> {'STILL EXISTS after 15s (check manually)' if still else 'removed'}")

    # 4. Plex: delete item(s) then scan + empty trash
    for rk, title, year in plex_hits:
        r = req(f"{PLEX}/library/metadata/{rk}?X-Plex-Token={pt}", pjson, method="DELETE")
        print(f"  plex: DELETE metadata/{rk} ({title}) -> "
              f"{'error: ' + str(r['__error__']) if isinstance(r, dict) and '__error__' in r else 'ok'}")
    req(f"{PLEX}/library/sections/5/refresh?X-Plex-Token={pt}")
    req(f"{PLEX}/library/sections/5/emptyTrash?X-Plex-Token={pt}")
    print("  plex: section 5 refresh + emptyTrash triggered")

    free = subprocess.run(["df", "-h", "/mnt/media"], capture_output=True, text=True).stdout
    print("\n" + free.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
