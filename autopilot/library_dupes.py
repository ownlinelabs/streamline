#!/usr/bin/env python3
"""Monthly library-duplicate scan/cleanup (Plex "2 versions" on one item).

Dry-run by default; --execute deletes. Keeper is always the file Sonarr/Radarr
links to, so the arrs never re-grab. Never touches 2160p copies (manual 4K is
deliberate), Archive/, or the known mismatched-content shows.
"""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

PLEX = "http://localhost:32400"
SONARR = "http://localhost:8989/api/v3"
RADARR = "http://localhost:7878/api/v3"
PLEX_PREFS = "/path/to/plex/Preferences.xml"
TV_SECTION, MOVIE_SECTION = 5, 6
# Combined/mismatched episodes, not true dupes (2026-10-05 cleanup notes)
SKIP_SHOWS = ("Ren & Stimpy", "Beavis", "Aqua Teen", "Adventure Time", "Regular Show")
SAFE_ROOTS = ("/mnt/media/TV/", "/mnt/media/Movies/")
RUNTIME_TOL = 0.10  # extra copy must be within 10% of the keeper's runtime
MAX_DELETE_GB = 300  # anomaly brake: report and refuse instead of deleting

NOTIFY_EMAIL = os.environ.get("NOTIFY_EMAIL", "")

EXECUTE = "--execute" in sys.argv
OUT = []


def say(line):
    print(line)
    OUT.append(line)


def notify(title):
    """Email via msmtp, same relay as the janitor/reclaimer."""
    mail = f"To: {NOTIFY_EMAIL}\nSubject: {title}\n\n" + "\n".join(OUT) + "\n"
    try:
        subprocess.run(["msmtp", NOTIFY_EMAIL], input=mail.encode(), timeout=60, check=True)
    except Exception as e:  # noqa: BLE001
        print(f"email failed: {e}")


def arr_key(container):
    out = subprocess.run(["docker", "exec", container, "cat", "/config/config.xml"],
                         capture_output=True, text=True, check=True).stdout
    return re.search(r"<ApiKey>([^<]+)</ApiKey>", out).group(1)


def plex_token():
    with open(PLEX_PREFS) as f:
        return re.search(r'PlexOnlineToken="([^"]+)"', f.read()).group(1)


def req(url, headers=None, method="GET"):
    r = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})},
                               method=method)
    with urllib.request.urlopen(r, timeout=120) as resp:
        body = resp.read()
        return json.loads(body) if body else None


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def same_runtime(a, b):
    a, b = a.get("duration") or 0, b.get("duration") or 0
    return a and b and abs(a - b) <= RUNTIME_TOL * max(a, b)


def gb(n):
    return f"{n / 1e9:.1f} GB"


def plex_multi(pt, section, typ):
    data = req(f"{PLEX}/library/sections/{section}/all?type={typ}&X-Plex-Token={pt}")
    for item in data["MediaContainer"].get("Metadata", []):
        media = item.get("Media", [])
        if len(media) > 1:
            yield item, media


def parts(media):
    for m in media:
        for p in m.get("Part", []):
            yield m, p


def main():
    pt = plex_token()
    sk, rk = arr_key("sonarr"), arr_key("radarr")
    sh, rh = {"X-Api-Key": sk}, {"X-Api-Key": rk}

    plan = []  # (kind, path, size, detail)
    skipped = []

    # ---- TV ----
    series = {s["path"].rstrip("/") + "/": s for s in req(f"{SONARR}/series", sh)}
    cache = {}
    for ep, media in plex_multi(pt, TV_SECTION, 4):
        show = ep.get("grandparentTitle", "")
        label = f"{show} S{ep.get('parentIndex', 0):02d}E{ep.get('index', 0):02d}"
        if any(s.lower() in show.lower() for s in SKIP_SHOWS):
            skipped.append(f"{label}: on skip list")
            continue
        files = list(parts(media))
        sample = files[0][1]["file"]
        s = next((v for k, v in series.items() if sample.startswith(k)), None)
        if not s:
            skipped.append(f"{label}: series not in Sonarr")
            continue
        if s["id"] not in cache:
            eps = req(f"{SONARR}/episode?seriesId={s['id']}", sh)
            efs = req(f"{SONARR}/episodefile?seriesId={s['id']}", sh)
            cache[s["id"]] = (eps, {f["id"]: f for f in efs})
        eps, efs = cache[s["id"]]
        linked = {e["episodeFileId"] for e in eps if e.get("episodeFileId")}
        keep_paths, titles = set(), []
        for e in eps:
            if (e["seasonNumber"], e["episodeNumber"]) == (ep.get("parentIndex"), ep.get("index")):
                titles.append(norm(e.get("title", "")))
                if e.get("episodeFileId") in efs:
                    keep_paths.add(efs[e["episodeFileId"]]["path"])
        keeper = next((p for _, p in files if p["file"] in keep_paths), None)
        if not keeper:
            skipped.append(f"{label}: Sonarr's linked file isn't one of Plex's versions")
            continue
        for m, p in files:
            if p["file"] in keep_paths:
                continue
            if m.get("videoResolution") == "4k":
                skipped.append(f"{label}: extra copy is 4K, kept")
                continue
            name = norm(os.path.basename(p["file"]))
            if not any(t and t in name for t in titles):
                skipped.append(f"{label}: extra copy's filename doesn't match the episode title")
                continue
            if not same_runtime(p, keeper):
                skipped.append(f"{label}: runtimes differ, probably different content")
                continue
            orphan = next((f for f in efs.values() if f["id"] not in linked and
                           f["path"].endswith(p["file"].split("/mnt/media/TV/", 1)[-1])), None)
            plan.append(("tv", p["file"], p.get("size", 0),
                         {"label": label, "episodefile": orphan["id"] if orphan else None}))

    # ---- Movies ----
    movies = req(f"{RADARR}/movie", rh)
    by_path = {}
    for mv in movies:
        if mv.get("movieFile"):
            by_path[mv["movieFile"]["path"]] = mv
    for item, media in plex_multi(pt, MOVIE_SECTION, 1):
        label = f"{item.get('title')} ({item.get('year')})"
        files = list(parts(media))
        keep = [p["file"] for _, p in files if p["file"] in by_path]
        if len(keep) != 1:
            skipped.append(f"{label}: can't tell which copy Radarr owns ({len(keep)} linked)")
            continue
        for m, p in files:
            if p["file"] == keep[0]:
                continue
            if m.get("videoResolution") == "4k":
                skipped.append(f"{label}: extra copy is 4K, kept")
                continue
            if "{edition-" in p["file"].lower():
                skipped.append(f"{label}: extra copy is a tagged edition, kept")
                continue
            keeper = next(q for _, q in files if q["file"] == keep[0])
            if not same_runtime(p, keeper):
                skipped.append(f"{label}: runtimes differ (different cut?), kept")
                continue
            plan.append(("movie", p["file"], p.get("size", 0), {"label": label}))

    # ---- safety filter ----
    final = []
    for kind, path, size, d in plan:
        if not path.startswith(SAFE_ROOTS) or "/Archive/" in path:
            skipped.append(f"{d['label']}: outside TV/Movies roots, kept")
        elif not os.path.exists(path):
            skipped.append(f"{d['label']}: file already gone")
        else:
            final.append((kind, path, size, d))

    total = sum(x[2] for x in final)
    say(f"{'EXECUTE' if EXECUTE else 'DRY RUN'}: {len(final)} duplicate files, {gb(total)}")
    for kind, path, size, d in final:
        say(f"  [{kind}] {d['label']}  {gb(size)}  {path}")
    say(f"skipped {len(skipped)}:")
    for s in skipped:
        say(f"  - {s}")

    if not EXECUTE:
        return
    if total > MAX_DELETE_GB * 1e9:
        say(f"REFUSING: {gb(total)} exceeds {MAX_DELETE_GB} GB brake")
        notify("Streamline library dupes: REFUSED, too big, check it")
        sys.exit(2)
    if not final:
        return
    for kind, path, size, d in final:
        if kind == "tv" and d.get("episodefile"):
            req(f"{SONARR}/episodefile/{d['episodefile']}", sh, method="DELETE")
        if os.path.exists(path):
            os.remove(path)
        say(f"deleted {path}")
    for sec in (TV_SECTION, MOVIE_SECTION):
        req(f"{PLEX}/library/sections/{sec}/refresh?X-Plex-Token={pt}")
    notify(f"Streamline library dupes: removed {len(final)} files, {gb(total)}")


if __name__ == "__main__":
    main()
