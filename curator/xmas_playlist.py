#!/usr/bin/env python3
"""(Re)build the Plex playlist "Christmas Episodes" on your Plex admin account.
Episodes are listed as (show, season, episode) so the playlist can be rebuilt if Plex
re-adds files with new ratingKeys. Run: python3 ~/scripts/xmas-playlist.py
Add an episode = add a line to EPS and re-run (it replaces the playlist's contents).
Movies are a Kometa collection instead: ~/docker/kometa/config/christmas-movies.yml."""
import re, json, urllib.request, urllib.parse
NAME = "Christmas Episodes"
EPS = """
3rd Rock from the Sun|2|12
Adventure Time|3|19
Adventure Time|3|20
American Dad!|3|9
American Dad!|4|8
American Dad!|6|9
American Dad!|7|8
American Dad!|8|7
American Dad!|10|8
American Dad!|12|6
American Dad!|13|20
American Dad!|14|7
American Dad!|15|1
American Dad!|17|24
American Dad!|19|22
American Dad!|20|22
American Dad!|21|9
Aqua Teen Hunger Force|1|18
Aqua Teen Hunger Force|4|3
Aqua Teen Hunger Force|4|4
Aqua Teen Hunger Force|7|1
Beavis and Butt-Head|3|26
Beavis and Butt-Head|6|7
Bob's Burgers|3|9
Bob's Burgers|4|8
Bob's Burgers|5|6
Bob's Burgers|6|5
Bob's Burgers|7|7
Bob's Burgers|10|10
Bob's Burgers|11|10
Bob's Burgers|12|10
Bob's Burgers|13|10
Bob's Burgers|14|10
Bob's Burgers|15|9
Bob's Burgers|16|9
Daria|3|4
Everybody Loves Raymond|1|12
Everybody Loves Raymond|2|12
Everybody Loves Raymond|3|12
Everybody Loves Raymond|4|11
Everybody Loves Raymond|5|11
Everybody Loves Raymond|6|12
Everybody Loves Raymond|7|11
Family Guy|3|16
Family Guy|9|7
Family Guy|11|8
Family Guy|12|8
Family Guy|15|9
Family Guy|16|9
Family Guy|18|9
Family Guy|19|9
Family Guy|20|10
Family Guy|22|9
Friends|2|9
Friends|3|10
Friends|7|10
Friends|9|10
Futurama|2|8
Futurama|4|2
Futurama|8|6
In Living Color|3|13
In Living Color|4|11
Invader ZIM|2|1
It's Always Sunny in Philadelphia|6|13
Kevin Spencer|3|14
King of the Hill|3|9
King of the Hill|4|19
King of the Hill|5|8
King of the Hill|6|4
Love, Death & Robots|2|6
Malcolm in the Middle|3|7
Malcolm in the Middle|5|7
Malcolm in the Middle|6|6
Married... with Children|2|13
Married... with Children|7|12
Married... with Children|8|13
Married... with Children|10|13
Married... with Children|11|8
Metalocalypse|3|4
Misfits|2|7
Moral Orel|1|1
My Name Is Earl|1|10
My Name Is Earl|3|11
Peep Show|7|5
President Curtis|1|9
Regular Show|4|9
Regular Show|6|10
Regular Show|8|23
Reno 911!|6|12
Reno 911!|6|14
Rick and Morty|1|3
Rick and Morty|6|10
Robot Chicken|3|14
Robot Chicken|5|1
Robot Chicken|6|13
Robot Chicken|8|7
Robot Chicken|9|1
Robot Chicken|10|11
Rocko's Modern Life|2|10
Roseanne|4|12
Roseanne|5|12
Roseanne|6|12
Roseanne|9|12
Scrubs|1|11
South Park|1|9
South Park|2|16
South Park|3|15
South Park|4|17
South Park|6|17
South Park|7|15
South Park|8|14
South Park|21|3
South Park|22|10
South Park|23|10
South Park|28|5
SpongeBob SquarePants|2|9
SpongeBob SquarePants|9|4
SpongeBob SquarePants|13|17
SpongeBob SquarePants|14|23
Squidbillies|2|14
Squidbillies|11|9
Supernatural|3|8
That '70s Show|1|12
That '70s Show|3|9
That '70s Show|4|12
That '70s Show|6|7
That '70s Show|7|11
The Marvelous Misadventures of Flapjack|2|23
The Office (US)|2|10
The Office (US)|3|10
The Office (US)|5|10
The Office (US)|6|12
The Office (US)|7|11
The Office (US)|8|10
The Office (US)|9|9
The Venture Bros.|0|2
Two and a Half Men|3|11
Two and a Half Men|4|11
Two and a Half Men|10|11
Two and a Half Men|11|10
Two and a Half Men|12|8
What If…?|2|3
Xena: Warrior Princess|2|9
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
