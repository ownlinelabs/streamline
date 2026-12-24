#!/usr/bin/env python3
"""Reclaim space from orphaned files under /mnt/media/downloads.

An "orphan" here is a file that:
  * lives under an arr category folder (radarr / tv-sonarr) -- anything else is
    a manual download of the user's and is NEVER touched,
  * has st_nlink == 1, so no library item in TV/ or Movies/ hardlinks to it,
  * is not part of any torrent currently known to qBittorrent,
  * is not on the janitor's persistent manual protect list,
  * is not inside .quarantine (the janitor owns that).

Deleting such a file frees real space. Deleting a file with nlink >= 2 would
free NOTHING (the library holds the other link) so those are always kept.

DRY RUN BY DEFAULT. --execute to delete.
  --only-shows "A,B,C"   restrict to folders matching these names
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DOWNLOADS = Path("/mnt/media/downloads")
QUARANTINE = DOWNLOADS / ".quarantine"
ARR_CATEGORIES = {"radarr", "tv-sonarr"}
PROTECT_STATE = Path("~/scripts/janitor-protected.json")

# Unattended-run guardrails.
AGE_DAYS = 7          # never touch an orphan younger than this
MAX_DELETE_GB = 500   # refuse + notify above this; a human should look first

NTFY_URL = "http://localhost:8800/mediaserver-janitor"
NOTIFY_EMAIL = os.environ.get("NOTIFY_EMAIL", "")


def notify(title, msg):
    """Email via msmtp when configured; fall back to ntfy. Same as the janitor."""
    if Path.home().joinpath(".msmtprc").is_file():
        mail = f"To: {NOTIFY_EMAIL}\nSubject: {title}\n\n{msg}\n"
        try:
            subprocess.run(["msmtp", NOTIFY_EMAIL], input=mail.encode(),
                           timeout=60, check=True)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        req = urllib.request.Request(NTFY_URL, data=msg.encode(),
                                     headers={"Title": title})
        urllib.request.urlopen(req, timeout=15)
    except Exception:  # noqa: BLE001
        pass


LOCK = Path("~/scripts/.downloads-cleanup.lock")  # shared with downloads-janitor.py
ARRS = (("radarr", 7878), ("sonarr", 8989))
IMPORT_CMDS = {"ManualImport", "DownloadedMoviesScan", "DownloadedEpisodesScan",
               "ProcessMonitoredDownloads"}
IMPORT_WAIT_S = 3 * 3600


def importing():
    """Names of queued/started import commands in Radarr/Sonarr. Raises if unreachable."""
    busy = []
    for name, port in ARRS:
        cfg = Path(f"~/docker/{name}/config/config.xml").read_text()
        key = re.search(r"<ApiKey>([^<]+)", cfg).group(1)
        req = urllib.request.Request(f"http://localhost:{port}/api/v3/command",
                                     headers={"X-Api-Key": key})
        for c in json.load(urllib.request.urlopen(req, timeout=60)):
            if c["name"] in IMPORT_CMDS and c["status"] in ("queued", "started"):
                busy.append(f"{name}:{c['name']}")
    return busy


def wait_for_imports():
    """Deleting a download while an arr copies it can destroy the only copy:
    the arr has already removed the library file. Wait, or refuse."""
    deadline = time.time() + IMPORT_WAIT_S
    while True:
        try:
            busy = importing()
        except Exception as e:  # noqa: BLE001
            busy = [f"cannot check imports: {e}"]
        if not busy:
            return
        if time.time() > deadline:
            msg = "imports still running or unverifiable, nothing deleted: " + ", ".join(busy)
            print("!! " + msg)
            notify("Streamline: reclaim-downloads skipped", msg)
            sys.exit(5)
        time.sleep(30)


def human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or u == "TB":
            return f"{n:.1f}{u}"
        n /= 1000.0


def qbt_paths():
    """content_path of every torrent qBittorrent knows about."""
    try:
        out = subprocess.run(
            ["docker", "exec", "gluetun", "wget", "-qO-",
             "http://localhost:8080/api/v2/torrents/info"],
            capture_output=True, text=True, timeout=60).stdout
        tors = json.loads(out)
    except Exception as e:  # noqa: BLE001
        print(f"!! could not reach qBittorrent ({e}) -- REFUSING to delete, "
              f"cannot verify what is seeding", file=sys.stderr)
        sys.exit(1)
    # ONLY content_path. save_path is the *category root*
    # (/mnt/media/downloads/tv-sonarr), so treating it as a protected prefix
    # marks the entire download tree as protected and finds zero orphans.
    paths = set()
    for t in tors:
        p = t.get("content_path")
        if p:
            p = os.path.normpath(p)
            # refuse to accept a category root as a protect entry
            if Path(p).parent == DOWNLOADS and Path(p).name in ARR_CATEGORIES:
                continue
            if p == str(DOWNLOADS):
                continue
            paths.add(p)
    return paths, tors


def protected_manual():
    if PROTECT_STATE.is_file():
        try:
            return {os.path.normpath(p) for p in json.loads(PROTECT_STATE.read_text())}
        except Exception:  # noqa: BLE001
            return set()
    return set()


def covered(path, protset):
    p = os.path.normpath(str(path))
    return any(p == q or p.startswith(q + os.sep) for q in protset)


def main():
    args = sys.argv[1:]
    execute = "--execute" in args
    only = None
    if "--only-shows" in args:
        only = [s.strip().lower() for s in
                args[args.index("--only-shows") + 1].split(",") if s.strip()]
    age_days = AGE_DAYS
    if "--age-days" in args:
        age_days = float(args[args.index("--age-days") + 1])
    cap_gb = MAX_DELETE_GB
    if "--max-delete-gb" in args:
        cap_gb = float(args[args.index("--max-delete-gb") + 1])
    quiet = "--quiet" in args   # cron: suppress the per-group listing

    if execute:
        lock = open(LOCK, "w")
        fcntl.flock(lock, fcntl.LOCK_EX)   # held until exit
        wait_for_imports()
    qpaths, tors = qbt_paths()
    manual = protected_manual()
    protset = qpaths | manual
    print(f"qBittorrent knows {len(tors)} torrents; "
          f"{len(qpaths)} protected paths, {len(manual)} on manual protect list\n")

    groups = {}   # top-level folder under a category -> stats
    skipped_linked = 0
    skipped_prot = 0
    skipped_young = 0
    age_cut = time.time() - age_days * 86400

    for cat in sorted(ARR_CATEGORIES):
        root = DOWNLOADS / cat
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            if os.path.normpath(dirpath).startswith(str(QUARANTINE)):
                dirnames[:] = []
                continue
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    st = fp.lstat()
                except OSError:
                    continue
                if not os.path.isfile(fp):
                    continue
                rel = fp.relative_to(DOWNLOADS)
                # group = category/first-level entry
                key = "/".join(rel.parts[:2]) if len(rel.parts) > 1 else str(rel)
                if st.st_nlink >= 2:
                    skipped_linked += st.st_size
                    continue
                if covered(fp, protset):
                    skipped_prot += st.st_size
                    continue
                # Age guard: anything recent could still be mid-import or a
                # torrent qBittorrent has not registered yet.
                if max(st.st_mtime, st.st_ctime) > age_cut:
                    skipped_young += st.st_size
                    continue
                g = groups.setdefault(key, {"files": [], "size": 0})
                g["files"].append(fp)
                g["size"] += st.st_size

    if only:
        groups = {k: v for k, v in groups.items()
                  if any(o in k.lower() for o in only)}

    if not groups:
        print("no orphans matched.")
        print(f"kept: {human(skipped_linked)} still hardlinked into the library")
        print(f"kept: {human(skipped_prot)} protected (active torrent / manual list)")
        print(f"kept: {human(skipped_young)} younger than {age_days:g}d")
        return 0

    ordered = sorted(groups.items(), key=lambda kv: -kv[1]["size"])
    total = sum(v["size"] for _, v in ordered)
    nfiles = sum(len(v["files"]) for _, v in ordered)

    if not quiet:
        print(f"{'ORPHAN GROUP':<62} {'SIZE':>9}  FILES")
        print("-" * 82)
        for k, v in ordered:
            print(f"{k[:60]:<62} {human(v['size']):>9}  {len(v['files'])}")
        print("-" * 82)
    print(f"{'TOTAL RECLAIMABLE':<62} {human(total):>9}  {nfiles}")
    print(f"\nkept: {human(skipped_linked)} still hardlinked into the library")
    print(f"kept: {human(skipped_prot)} protected (active torrent / manual list)")
    print(f"kept: {human(skipped_young)} younger than {age_days:g}d")

    if not execute:
        print("\nDRY RUN -- nothing deleted. Re-run with --execute.")
        return 0

    # Anomaly brake. A normal nightly run is small; a huge one means something
    # changed upstream (hardlinks disabled, qBittorrent DB lost, a big manual
    # cull). Report instead of deleting and let a human look.
    if total > cap_gb * 1e9:
        msg = (f"reclaim-downloads REFUSED to run: would delete {human(total)} "
               f"across {nfiles} files, over the {cap_gb:g}GB safety cap.\n\n"
               f"Top groups:\n" +
               "\n".join(f"  {human(v['size']):>9}  {k}" for k, v in ordered[:15]) +
               f"\n\nRun by hand to approve:\n"
               f"  python3 ~/scripts/reclaim-downloads.py --execute "
               f"--max-delete-gb {int(total/1e9)+1}")
        print("\n" + msg)
        notify("Streamline: reclaim-downloads hit safety cap", msg)
        return 4

    print(f"\n>>> DELETING {human(total)} across {nfiles} files")
    freed = 0
    errs = 0
    for k, v in ordered:
        for fp in v["files"]:
            try:
                st = fp.lstat()
                if st.st_nlink >= 2:   # imported since the scan
                    continue
                sz = st.st_size
                fp.unlink()
                freed += sz
            except OSError as e:
                errs += 1
                print(f"  ERR {fp}: {e}")
    # prune now-empty dirs, but never the category roots themselves
    for cat in sorted(ARR_CATEGORIES):
        root = DOWNLOADS / cat
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            p = Path(dirpath)
            if p == root or str(p).startswith(str(QUARANTINE)):
                continue
            try:
                if not any(p.iterdir()):
                    p.rmdir()
            except OSError:
                pass
    df = subprocess.run(["df", "-h", "/mnt/media"],
                        capture_output=True, text=True).stdout.strip()
    print(f"\nfreed {human(freed)}, {errs} errors")
    print(df)
    if freed > 0 or errs:
        notify(f"Streamline: reclaimed {human(freed)} from downloads",
               f"Deleted {nfiles} orphaned files ({human(freed)}), {errs} errors.\n\n"
               f"Top groups:\n" +
               "\n".join(f"  {human(v['size']):>9}  {k}" for k, v in ordered[:10]) +
               f"\n\n{df}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
