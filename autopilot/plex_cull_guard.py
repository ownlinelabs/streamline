#!/usr/bin/env python3
# Plex cull guard (cron */10, 2026-11-16). When you delete a movie in Plex, Radarr only notices at its daily
# Refresh Movie; until then an RSS upgrade can re-grab it. This finds Radarr movies whose file is gone,
# unmonitors them (so nothing re-grabs) and refreshes them so Radarr drops the file record. Logs to plex-cull-guard.log.
import json,os,re,time,urllib.request
HOME=os.path.expanduser("~"); LOG=HOME+"/scripts/plex-cull-guard.log"
RK=re.search(r"<ApiKey>([^<]+)",open(HOME+"/docker/radarr/config/config.xml").read()).group(1)
MAX=40   # brake: more than this at once = pool/mount problem, not a cull
def api(p,d=None,m=None):
    r=urllib.request.Request("http://localhost:7878/api/v3"+p,headers={"X-Api-Key":RK,"Content-Type":"application/json"},
        data=json.dumps(d).encode() if d is not None else None,method=m)
    b=urllib.request.urlopen(r,timeout=120).read(); return json.loads(b) if b else None
def log(*a): open(LOG,"a").write(time.strftime("%m-%d %H:%M ")+" ".join(map(str,a))+"\n")
try: ok=len(os.listdir("/mnt/media/Movies"))>50
except Exception: ok=False
if not ok: log("SKIP: /mnt/media/Movies missing or near-empty (pool down?)"); raise SystemExit
gone=[m for m in api("/movie") if m.get("hasFile") and not os.path.exists((m.get("movieFile") or {}).get("path",""))]
if not gone: raise SystemExit
if len(gone)>MAX: log("SKIP: %d files missing at once, over the brake - check the pool"%len(gone)); raise SystemExit
ids=[m["id"] for m in gone]
api("/movie/editor",{"movieIds":ids,"monitored":False},"PUT")
api("/command",{"name":"RefreshMovie","movieIds":ids},"POST")
for m in gone: log("culled -> unmonitored:",m["title"],m.get("year"))
