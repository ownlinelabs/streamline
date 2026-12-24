#!/usr/bin/env python3
"""Build and maintain the "Best Of TV" Plex playlist and shared TV episode collection.

Selects the top N highest-rated IMDb episodes (regular seasons, verified by title)
from EVERY TV show currently in Plex, saves the list to ~/scripts/best-of-tv.json
(keyed by show/season/episode so it survives Plex file re-adds), and syncs both:
  1. The admin video playlist "Best Of TV"
  2. The shared TV-library episode collection "Best Of TV" (sorted "!Best Of TV")

Usage:
  python3 ~/scripts/best-of-tv.py                 # rebuild Plex from saved list
  python3 ~/scripts/best-of-tv.py --refresh       # re-fetch IMDb ratings, rebuild list & Plex
"""
import argparse, gzip, json, os, re, subprocess, tempfile, unicodedata, urllib.parse, urllib.request
from collections import defaultdict
from datetime import datetime, timezone

NAME = "Best Of TV"
TOP_N = 5
DATA_PATH = os.path.expanduser("~/scripts/best-of-tv.json")
KOMETA_CFG = os.environ.get("KOMETA_CFG", os.path.expanduser("~/docker/kometa/config/config.yml"))
PLEX_BASE = os.environ.get("PLEX_URL", "http://localhost:32400")

IMDB_RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
IMDB_EPISODE_URL = "https://datasets.imdbws.com/title.episode.tsv.gz"
IMDB_BASICS_URL = "https://datasets.imdbws.com/title.basics.tsv.gz"


def plex_token():
    if os.environ.get("PLEX_TOKEN"):
        return os.environ["PLEX_TOKEN"]
    m = re.search(r"token:\s*(\S+)", open(KOMETA_CFG).read())
    if not m:
        raise RuntimeError(f"Could not read Plex token from {KOMETA_CFG}")
    return m.group(1)


def plex_call(tok, path, method="GET"):
    sep = "&" if "?" in path else "?"
    req = urllib.request.Request(
        PLEX_BASE + path + sep + "X-Plex-Token=" + tok,
        method=method,
        headers={"Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = resp.read()
    return json.loads(body)["MediaContainer"] if body else {}


def fetch_all_tv(tok):
    tv = [s["key"] for s in plex_call(tok, "/library/sections")["Directory"] if s["type"] == "show"][0]
    shows = plex_call(tok, f"/library/sections/{tv}/all?includeGuids=1").get("Metadata", [])
    episodes = []
    start = 0
    while True:
        mc = plex_call(
            tok,
            f"/library/sections/{tv}/all?type=4&includeGuids=1"
            f"&X-Plex-Container-Start={start}&X-Plex-Container-Size=2000",
        )
        batch = mc.get("Metadata", [])
        if not batch:
            break
        episodes.extend(batch)
        start += len(batch)
        if start >= mc.get("totalSize", 0):
            break
    return tv, shows, episodes


def norm(s):
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()
    s = s.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "", s)


def norm_parts(s):
    if not s:
        return set()
    parts = {norm(s)}
    for sep in ("/", ";"):
        if sep in s:
            for p in s.split(sep):
                np = norm(p)
                if len(np) >= 3:
                    parts.add(np)
    return {p for p in parts if p}


def load_imdb_data(want_parents, ep_tts_needed):
    with tempfile.TemporaryDirectory(prefix="imdb_bestof_") as td:
        r_path = os.path.join(td, "title.ratings.tsv.gz")
        e_path = os.path.join(td, "title.episode.tsv.gz")
        subprocess.run(["curl", "-sSL", "-o", r_path, IMDB_RATINGS_URL], check=True)
        subprocess.run(["curl", "-sSL", "-o", e_path, IMDB_EPISODE_URL], check=True)

        parent_to_tts = defaultdict(list)
        all_tts = set(ep_tts_needed)
        with gzip.open(e_path, "rt", encoding="utf-8") as f:
            f.readline()
            for line in f:
                tconst, parent, sn, en = line.rstrip("\n").split("\t")
                if parent in want_parents:
                    all_tts.add(tconst)
                    s_i = int(sn) if sn != "\\N" else None
                    e_i = int(en) if en != "\\N" else None
                    parent_to_tts[parent].append([tconst, s_i, e_i])

        ratings = {}
        with gzip.open(r_path, "rt", encoding="utf-8") as f:
            f.readline()
            for line in f:
                tconst, avg, votes = line.rstrip("\n").split("\t")
                if tconst in all_tts:
                    ratings[tconst] = [float(avg), int(votes)]

        titles = {}
        proc = subprocess.Popen(
            ["bash", "-c", f"curl -sSL {IMDB_BASICS_URL} | gzip -dc"],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        proc.stdout.readline()
        for line in proc.stdout:
            t1 = line.find("\t")
            tconst = line[:t1]
            if tconst in all_tts:
                titles[tconst] = line.split("\t", 4)[2]
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(f"Failed streaming {IMDB_BASICS_URL}")
        return ratings, titles, dict(parent_to_tts)


def refresh_list(tok, top_n):
    tv, shows, all_eps = fetch_all_tv(tok)
    show_imdb = {}
    for s in shows:
        show_imdb[s["ratingKey"]] = next(
            (g["id"].split("://")[1] for g in s.get("Guid", []) if g["id"].startswith("imdb://")),
            None,
        )
    want_parents = {v for v in show_imdb.values() if v}
    ep_tts_needed = set()
    for e in all_eps:
        for g in e.get("Guid", []):
            if g["id"].startswith("imdb://"):
                ep_tts_needed.add(g["id"].split("://")[1])

    ratings, titles, parent_to_tts = load_imdb_data(want_parents, ep_tts_needed)

    parent_se = {}
    parent_title = defaultdict(lambda: defaultdict(list))
    for parent, rows in parent_to_tts.items():
        for tt, sn, en in rows:
            if tt not in ratings:
                continue
            if sn is not None and en is not None:
                parent_se[(parent, sn, en)] = tt
            t = titles.get(tt, "")
            for np in norm_parts(t):
                parent_title[parent][np].append((tt, sn, en, t))

    def pick_best_cand(cands, sn, en):
        return max(cands, key=lambda r: (r[1] == sn and r[2] == en, r[1] == sn, ratings[r[0]][1]))[0]

    by_show = defaultdict(list)
    for e in all_eps:
        srk = str(e.get("grandparentRatingKey"))
        s_imdb = show_imdb.get(srk)
        ep_imdb = next(
            (g["id"].split("://")[1] for g in e.get("Guid", []) if g["id"].startswith("imdb://")),
            None,
        )
        sn, en = e.get("parentIndex"), e.get("index")
        if not sn or sn <= 0:
            continue
        ptitle = e.get("title") or ""
        np = norm(ptitle)
        src, tt = None, None
        title_cands = parent_title[s_imdb].get(np, []) if (s_imdb and np) else []

        if ep_imdb and ep_imdb in ratings:
            ititle = titles.get(ep_imdb, "")
            iparts = norm_parts(ititle)
            if np in iparts or norm(ititle) == np or re.match(r"^episode\s*\d+$", ptitle.strip(), re.I):
                tt, src = ep_imdb, "imdb_guid"
            elif title_cands:
                tt, src = pick_best_cand(title_cands, sn, en), "imdb_title"
            else:
                tt, src = ep_imdb, "imdb_guid_alt"
        elif title_cands:
            tt, src = pick_best_cand(title_cands, sn, en), "imdb_title"
        elif s_imdb and en is not None and (s_imdb, sn, en) in parent_se:
            cand = parent_se[(s_imdb, sn, en)]
            ititle = titles.get(cand, "")
            pwords = set(re.findall(r"[a-z0-9]{3,}", ptitle.lower()))
            iwords = set(re.findall(r"[a-z0-9]{3,}", ititle.lower()))
            if re.match(r"^episode\s*\d+$", ptitle.strip(), re.I) or (pwords and iwords and (pwords & iwords)):
                tt, src = cand, "imdb_se"

        if tt and tt in ratings:
            score, votes = float(ratings[tt][0]), int(ratings[tt][1])
        elif e.get("audienceRating") is not None:
            score, votes, src = float(e["audienceRating"]), 0, "plex_tmdb"
        else:
            score, votes, src = -1.0, 0, "unrated"

        by_show[srk].append(
            {
                "show": e.get("grandparentTitle"),
                "season": sn,
                "episode": en,
                "title": ptitle,
                "imdb_id": tt,
                "imdb_title": titles.get(tt, "") if tt else "",
                "rating": score,
                "votes": votes,
                "source": src,
            }
        )

    picks = []
    for s in sorted(shows, key=lambda x: x["title"].lower()):
        srk = s["ratingKey"]
        eps = by_show[srk]
        if not eps:
            eps = [
                {
                    "show": e.get("grandparentTitle"),
                    "season": e.get("parentIndex", 0),
                    "episode": e.get("index", 0),
                    "title": e.get("title") or "",
                    "imdb_id": None,
                    "imdb_title": "",
                    "rating": float(e.get("audienceRating") or 0),
                    "votes": 0,
                    "source": "special_fallback",
                }
                for e in all_eps
                if str(e.get("grandparentRatingKey")) == srk
            ]
        ranked = sorted(
            eps,
            key=lambda x: (x["source"].startswith("imdb"), x["rating"], x["votes"], -x["season"], -x["episode"]),
            reverse=True,
        )
        picks.extend(ranked[:top_n])

    payload = {
        "name": NAME,
        "top_n": top_n,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "show_count": len(shows),
        "episode_count": len(picks),
        "episodes": picks,
    }
    with open(DATA_PATH, "w") as f:
        json.dump(payload, f, indent=2)
    print(f"Saved {len(picks)} episodes across {len(shows)} shows to {DATA_PATH}")
    return payload, tv, all_eps


def sync_plex(tok, payload, tv=None, all_eps=None):
    if tv is None or all_eps is None:
        tv, _, all_eps = fetch_all_tv(tok)

    mid = plex_call(tok, "/identity")["machineIdentifier"]
    idx = {}
    for e in all_eps:
        idx[(e.get("grandparentTitle"), e.get("parentIndex"), e.get("index"))] = e["ratingKey"]

    keys, missing = [], []
    seen = set()
    for item in payload["episodes"]:
        k = idx.get((item["show"], int(item["season"]), int(item["episode"])))
        if k:
            if k not in seen:
                keys.append(k)
                seen.add(k)
        else:
            missing.append(f"{item['show']} S{item['season']:02d}E{item['episode']:02d} {item['title']}")

    def q(s):
        return urllib.parse.quote(s, safe="")

    def uri(ks):
        joined = ",".join(ks)
        return q(f"server://{mid}/com.plexapp.plugins.library/library/metadata/{joined}")

    # 1. Rebuild admin playlist (chunked so URL never exceeds server limit)
    old_pls = [p for p in plex_call(tok, "/playlists?playlistType=video").get("Metadata", []) if p["title"] == NAME]
    for p in old_pls:
        plex_call(tok, f"/playlists/{p['ratingKey']}", "DELETE")
    pl = plex_call(tok, f"/playlists?type=video&title={q(NAME)}&smart=0&uri={uri(keys[:50])}", "POST")["Metadata"][0]
    for i in range(50, len(keys), 100):
        plex_call(tok, f"/playlists/{pl['ratingKey']}/items?uri={uri(keys[i:i+100])}", "PUT")
    pl_items = plex_call(tok, f"/playlists/{pl['ratingKey']}/items").get("Metadata", [])
    print(f"Playlist {NAME!r} (ratingKey {pl['ratingKey']}): {len(pl_items)} episodes (replaced {len(old_pls)} old)")

    # 2. Sync shared TV-library episode collection in place (same pattern as holiday-collections.py)
    cols = {c["title"]: c for c in plex_call(tok, f"/library/sections/{tv}/collections").get("Metadata", [])}
    col = cols.get(NAME)
    if not col:
        col = plex_call(
            tok,
            f"/library/collections?type=4&title={q(NAME)}&smart=0&sectionId={tv}&uri={uri(keys[:1])}",
            "POST",
        )["Metadata"][0]
        plex_call(
            tok,
            f"/library/sections/{tv}/all?type=18&id={col['ratingKey']}&titleSort.value={q('!' + NAME)}&titleSort.locked=1",
            "PUT",
        )
    have = [i["ratingKey"] for i in plex_call(tok, f"/library/collections/{col['ratingKey']}/children").get("Metadata", [])]
    add = [k for k in keys if k not in have]
    rm = [k for k in have if k not in keys]
    for i in range(0, len(add), 100):
        plex_call(tok, f"/library/collections/{col['ratingKey']}/items?uri={uri(add[i:i+100])}", "PUT")
    for k in rm:
        plex_call(tok, f"/library/collections/{col['ratingKey']}/items/{k}", "DELETE")
    col_items = plex_call(tok, f"/library/collections/{col['ratingKey']}/children").get("Metadata", [])
    print(f"Collection {NAME!r} (ratingKey {col['ratingKey']}): {len(col_items)} episodes (+{len(add)} -{len(rm)})")
    if missing:
        print(f"MISSING ({len(missing)}):")
        for m in missing:
            print(" ", m)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="Re-download IMDb datasets and regenerate picks")
    ap.add_argument("--top", type=int, default=TOP_N, help="Episodes per show (default 5)")
    args = ap.parse_args()

    tok = plex_token()
    if args.refresh or not os.path.exists(DATA_PATH):
        payload, tv, all_eps = refresh_list(tok, args.top)
        sync_plex(tok, payload, tv, all_eps)
    else:
        with open(DATA_PATH) as f:
            payload = json.load(f)
        sync_plex(tok, payload)


if __name__ == "__main__":
    main()
