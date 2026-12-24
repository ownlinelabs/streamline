#!/usr/bin/env python3
"""(Re)build the Plex playlist "Halloween Episodes" on your Plex admin account.
Episodes are listed as (show, season, episode) so the playlist can be rebuilt if Plex
re-adds files with new ratingKeys. Run: python3 ~/scripts/halloween-playlist.py
Add an episode = add a line to EPS and re-run (it replaces the playlist's contents).
Movies are a Kometa collection instead: ~/docker/kometa/config/halloween-movies.yml."""
import re, json, urllib.request, urllib.parse
NAME = "Halloween Episodes"
EPS = """
3rd Rock from the Sun|3|5
American Dad!|7|3
American Dad!|20|15
Aqua Teen Hunger Force|2|15
Beavis and Butt-Head|6|1
Bob's Burgers|3|2
Bob's Burgers|4|2
Bob's Burgers|6|3
Bob's Burgers|7|3
Bob's Burgers|8|3
Bob's Burgers|9|4
Bob's Burgers|10|4
Bob's Burgers|11|4
Bob's Burgers|12|3
Bob's Burgers|13|6
Bob's Burgers|16|3
Daria|3|4
Everybody Loves Raymond|3|6
Family Guy|9|4
Family Guy|20|3
Freaks and Geeks|1|3
Friends|8|6
Gravity Falls|1|12
Home Movies|3|13
Invader ZIM|1|22
It's Always Sunny in Philadelphia|6|7
Kevin Spencer|3|9
Kevin Spencer|4|11
Key & Peele|2|6
King of the Hill|2|4
Malcolm in the Middle|2|2
Malcolm in the Middle|7|4
Married... with Children|8|7
Moral Orel|1|7
My Name Is Earl|1|4
My Name Is Earl|4|8
Regular Show|3|4
Regular Show|4|3
Regular Show|5|8
Regular Show|6|4
Regular Show|7|9
Regular Show|8|19
Regular Show: The Lost Tapes|1|13
Reno 911!|1|14
Rick and Morty|7|10
Robot Chicken|3|3
Robot Chicken|11|13
Rocko's Modern Life|3|3
Roseanne|2|7
Roseanne|3|7
Roseanne|4|6
Roseanne|5|7
Roseanne|6|6
Roseanne|7|6
Roseanne|8|5
Roseanne|9|7
RuPaul's Drag Race|11|5
Scrubs (2026)|2|6
Smiling Friends|1|4
Smiling Friends|3|4
South Park|1|7
South Park|2|15
South Park|3|10
South Park|10|11
South Park|16|12
South Park|21|6
South Park|22|5
South Park|23|5
SpongeBob SquarePants|1|26
SpongeBob SquarePants|11|7
Squidbillies|2|7
Supernatural|4|7
That '70s Show|2|5
That '70s Show|3|4
The Office (US)|2|5
The Office (US)|5|5
The Office (US)|7|6
The Office (US)|8|5
The Office (US)|9|5
The Ren & Stimpy Show|2|7
The Simpsons|36|5
The Simpsons|36|7
The Simpsons|37|3
The Simpsons|38|3
The Simpsons|38|4
Tosh.0|4|26
Tosh.0|10|17
Trailer Park Boys|6|5
Two and a Half Men|12|1
Ugly Americans|1|11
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
