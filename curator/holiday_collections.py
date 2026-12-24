#!/usr/bin/env python3
"""Mirror the holiday episode playlists into TV-library collections so every Plex user sees them
(playlists are private to the admin account; library collections are shared).
Playlists stay the source of truth: edit EPS in xmas/halloween/thanksgiving-playlist.py, run that, then run this.
Updates collections in place (add/remove diffs) so their ratingKeys and settings survive."""
import re, json, urllib.request, urllib.parse
NAMES = ["Christmas Episodes", "Halloween Episodes", "Thanksgiving Episodes"]
import os
tok = os.environ.get("PLEX_TOKEN") or re.search(r"token:\s*(\S+)", open(os.environ.get("KOMETA_CFG", os.path.expanduser("~/docker/kometa/config/config.yml"))).read()).group(1)
B = os.environ.get("PLEX_URL", "http://localhost:32400")
def call(path, method="GET"):
    sep = "&" if "?" in path else "?"
    r = urllib.request.Request(B + path + sep + "X-Plex-Token=" + tok, method=method, headers={"Accept": "application/json"})
    with urllib.request.urlopen(r, timeout=120) as f:
        b = f.read()
    return json.loads(b)["MediaContainer"] if b else {}
q = lambda s: urllib.parse.quote(s, safe="")
mid = call("/identity")["machineIdentifier"]
tv = [s["key"] for s in call("/library/sections")["Directory"] if s["type"] == "show"][0]
uri = lambda keys: q(f"server://{mid}/com.plexapp.plugins.library/library/metadata/{','.join(keys)}")
pls = {p["title"]: p for p in call("/playlists?playlistType=video").get("Metadata", [])}
cols = {c["title"]: c for c in call(f"/library/sections/{tv}/collections").get("Metadata", [])}
for name in NAMES:
    if name not in pls:
        print(f"{name}: no playlist, skipped"); continue
    want = [i["ratingKey"] for i in call(f"/playlists/{pls[name]['ratingKey']}/items").get("Metadata", [])]
    c = cols.get(name)
    if not c:
        c = call(f"/library/collections?type=4&title={q(name)}&smart=0&sectionId={tv}&uri={uri(want[:1])}", "POST")["Metadata"][0]
        call(f"/library/sections/{tv}/all?type=18&id={c['ratingKey']}&titleSort.value={q('!' + name)}&titleSort.locked=1", "PUT")
    have = [i["ratingKey"] for i in call(f"/library/collections/{c['ratingKey']}/children").get("Metadata", [])]
    add = [k for k in want if k not in have]
    rm = [k for k in have if k not in want]
    for i in range(0, len(add), 100):
        call(f"/library/collections/{c['ratingKey']}/items?uri={uri(add[i:i+100])}", "PUT")
    for k in rm:
        call(f"/library/collections/{c['ratingKey']}/items/{k}", "DELETE")
    n = len(call(f"/library/collections/{c['ratingKey']}/children").get("Metadata", []))
    print(f"{name}: collection {c['ratingKey']} = {n} episodes (playlist {len(want)}), +{len(add)} -{len(rm)}")
