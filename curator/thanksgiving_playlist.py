#!/usr/bin/env python3
"""(Re)build the Plex playlist "Thanksgiving Episodes" on your Plex admin account.
Episodes are listed as (show, season, episode) so the playlist can be rebuilt if Plex
re-adds files with new ratingKeys. Run: python3 ~/scripts/thanksgiving-playlist.py
Add an episode = add a line to EPS and re-run (it replaces the playlist's contents).
Movies are a Kometa collection instead: ~/docker/kometa/config/thanksgiving-movies.yml."""
import re, json, urllib.request, urllib.parse
NAME = "Thanksgiving Episodes"
EPS = """
3rd Rock from the Sun|2|10
American Dad!|7|6
American Dad!|10|5
Aqua Teen Hunger Force|2|21
Bob's Burgers|3|5
Bob's Burgers|4|5
Bob's Burgers|5|4
Bob's Burgers|6|4
Bob's Burgers|7|6
Bob's Burgers|8|5
Bob's Burgers|10|8
Bob's Burgers|11|7
Bob's Burgers|12|8
Bob's Burgers|13|8
Everybody Loves Raymond|1|10
Everybody Loves Raymond|3|10
Everybody Loves Raymond|4|9
Everybody Loves Raymond|5|9
Everybody Loves Raymond|6|9
Everybody Loves Raymond|8|9
Everybody Loves Raymond|9|7
Family Guy|10|6
Family Guy|13|5
Family Guy|14|6
Family Guy|18|8
Friends|1|9
Friends|3|9
Friends|4|8
Friends|5|8
Friends|6|9
Friends|7|8
Friends|8|9
Friends|9|8
Friends|10|8
In Living Color|2|10
King of the Hill|4|7
King of the Hill|5|4
King of the Hill|7|4
Malcolm in the Middle|5|4
Married... with Children|11|6
Regular Show|5|12
Rick and Morty|5|6
Rick and Morty|6|3
Rocko's Modern Life|4|13
Rocko's Modern Life|4|25
Roseanne|4|10
Roseanne|6|10
Roseanne|7|10
Roseanne|8|8
Roseanne|9|10
Scrubs|1|9
South Park|1|8
South Park|15|13
South Park|17|7
South Park|17|8
South Park|17|9
Squidbillies|10|9
That '70s Show|1|9
That '70s Show|5|8
That '70s Show|7|9
Tosh.0|4|28
Tosh.0|5|28
Tosh.0|9|29
Two and a Half Men|1|10
Workaholics|2|10
"""
import os
tok = os.environ.get('PLEX_TOKEN') or re.search(r'token:\s*(\S+)', open(os.environ.get('KOMETA_CFG', os.path.expanduser('~/docker/kometa/config/config.yml'))).read()).group(1)
B = os.environ.get('PLEX_URL', 'http://localhost:32400')
def call(path, method='GET'):
    sep = '&' if '?' in path else '?'
    r = urllib.request.Request(B + path + sep + 'X-Plex-Token=' + tok, method=method, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(r, timeout=120) as f:
        b = f.read()
    return json.loads(b)['MediaContainer'] if b else {}
mid = call('/identity')['machineIdentifier']
tv = [s['key'] for s in call('/library/sections')['Directory'] if s['type'] == 'show'][0]
idx = {}
for e in call(f'/library/sections/{tv}/all?type=4').get('Metadata', []):
    idx[(e.get('grandparentTitle'), e.get('parentIndex'), e.get('index'))] = e['ratingKey']
keys, missing = [], []
for line in EPS.strip().splitlines():
    show, s, e = line.rsplit('|', 2)
    k = idx.get((show, int(s), int(e)))
    (keys.append(k) if k else missing.append(line))
old = [p for p in call('/playlists?playlistType=video').get('Metadata', []) if p['title'] == NAME]
for p in old:
    call(f"/playlists/{p['ratingKey']}", 'DELETE')
uri = urllib.parse.quote(f"server://{mid}/com.plexapp.plugins.library/library/metadata/{','.join(keys)}", safe='')
pl = call(f"/playlists?type=video&title={urllib.parse.quote(NAME)}&smart=0&uri={uri}", 'POST')['Metadata'][0]
print(f"{NAME}: {pl.get('leafCount')} episodes (ratingKey {pl['ratingKey']}), replaced {len(old)} old")
for m in missing: print('NOT IN LIBRARY:', m)
