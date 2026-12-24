#!/usr/bin/env python3
"""downloads-janitor: nightly cleanup of /mnt/media/downloads on your media server.

Phases:
  1. Build protected set: files of active qBittorrent torrents + arr import queues
     + anything younger than AGE_DAYS.
  2. For orphaned video files (hardlink count == 1, not protected), try importing
     via Radarr/Sonarr manual-import API (their quality profiles decide keep/reject).
  3. Rejected/unmatched orphans move to quarantine: .quarantine/YYYY-MM-DD/
  4. Quarantine dirs older than PURGE_DAYS are deleted permanently.
  5. ntfy summary.

--dry-run: report everything, change nothing.
Never touches /mnt/media/Movies or /mnt/media/TV. Only operates under downloads/.
"""
import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path

DOWNLOADS = Path("/mnt/media/downloads")
QUARANTINE = DOWNLOADS / ".quarantine"
POOL = Path("/mnt/media")
# mergerfs branches. Quarantine renames inside the branch: a cross-branch move
# copies, then fails EPERM on ntfs-3g metadata and leaves a copy every night.
BRANCHES = [Path("/mnt/plex_media_12tb"), Path("/mnt/plex_media_2tb")]
LOCK = Path("~/scripts/.downloads-cleanup.lock")  # shared with reclaim-downloads.py
AGE_DAYS = 7
PURGE_DAYS = 7
VIDEO_EXT = {".mkv", ".mp4", ".avi", ".m4v", ".ts", ".wmv", ".mov", ".mpg", ".mpeg"}
RADARR_URL, RADARR_KEY = "http://localhost:7878", "3772208277414071b95f191a77388977"
SONARR_URL, SONARR_KEY = "http://localhost:8989", "0680f926da1f4747bd9a98e2ab0a1386"
NTFY_URL = "http://localhost:8800/mediaserver-janitor"
NOTIFY_EMAIL = os.environ.get("NOTIFY_EMAIL", "")
# arr-managed category folders; anything OUTSIDE these was added manually by the user
# and is never quarantined or purged (import attempts are fine - non-destructive).
ARR_CATEGORIES = {"radarr", "tv-sonarr"}
# paths of manually-added torrents seen in qBittorrent, remembered forever so
# protection survives torrent removal
PROTECT_STATE = Path("~/scripts/janitor-protected.json")


def qbit_api(path):
    out = subprocess.run(
        ["docker", "exec", "gluetun", "wget", "-qO-", f"http://localhost:8080/api/v2/{path}"],
        capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"qbit api {path} failed: {out.stderr.strip()}")
    return json.loads(out.stdout)


def arr_api(base, key, path, payload=None, method="GET"):
    url = f"{base}/api/v3/{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"X-Api-Key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        body = r.read()
    return json.loads(body) if body else None


def human(nbytes):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if nbytes < 1024 or unit == "TB":
            return f"{nbytes:.1f}{unit}" if unit != "B" else f"{nbytes}B"
        nbytes /= 1024


def build_protected():
    """Paths owned by active torrents or arr queues. Deleting these breaks things.
    Also updates the persistent manual-download protect list."""
    protected = set()
    manual = set()
    if PROTECT_STATE.is_file():
        manual.update(json.loads(PROTECT_STATE.read_text()))
    for t in qbit_api("torrents/info"):
        cp = t.get("content_path") or ""
        if cp:
            protected.add(os.path.normpath(cp))
            # no arr category = the user added it himself = protected forever
            if t.get("category", "") not in ARR_CATEGORIES:
                manual.add(os.path.normpath(cp))
    PROTECT_STATE.write_text(json.dumps(sorted(manual), indent=1))
    for base, key in ((RADARR_URL, RADARR_KEY), (SONARR_URL, SONARR_KEY)):
        q = arr_api(base, key, "queue?pageSize=1000")
        for item in q.get("records", []):
            op = item.get("outputPath") or ""
            if op:
                protected.add(os.path.normpath(op))
    return protected, manual


def is_manual(path):
    """Manual download: outside the arr category folders, or on the remembered
    manual-torrent list. Never quarantined/purged."""
    rel = Path(path).relative_to(DOWNLOADS)
    return bool(rel.parts) and rel.parts[0] not in ARR_CATEGORIES


def is_protected(fpath, protected):
    p = os.path.normpath(str(fpath))
    for prot in protected:
        if p == prot or p.startswith(prot + os.sep):
            return True
    return False


def scan_orphans(protected):
    """Video files under downloads/ with link count 1, old enough, not protected."""
    orphans, skipped_young, skipped_prot = [], [], []
    cutoff = time.time() - AGE_DAYS * 86400
    for root, dirs, files in os.walk(DOWNLOADS):
        if os.path.normpath(root).startswith(str(QUARANTINE)):
            dirs[:] = []
            continue
        for name in files:
            fp = Path(root) / name
            if fp.suffix.lower() not in VIDEO_EXT:
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_nlink > 1:
                continue  # hardlinked into library - costs nothing
            if is_protected(fp, protected):
                skipped_prot.append((fp, st.st_size))
                continue
            if st.st_mtime > cutoff:
                skipped_young.append((fp, st.st_size))
                continue
            orphans.append((fp, st.st_size))
    return orphans, skipped_young, skipped_prot


def in_library(arr_name, base, key, item):
    """True if the library already has a real file for this import candidate.
    Re-importing those is never safe: the arr deletes the library copy FIRST,
    then copies. Any doubt (API error) counts as in-library, so no import."""
    def on_disk(path):
        return bool(path) and os.path.isfile(path) and os.path.getsize(path) > 0
    try:
        if arr_name == "Radarr":
            mid = (item.get("movie") or {}).get("id")
            if not mid:
                return True
            m = arr_api(base, key, f"movie/{mid}")
            return on_disk((m.get("movieFile") or {}).get("path"))
        eps = item.get("episodes") or []
        if not eps:
            return True
        for e in eps:
            full = arr_api(base, key, f"episode/{e['id']}")
            if full.get("hasFile") and on_disk((full.get("episodeFile") or {}).get("path")):
                return True
        return False
    except Exception as ex:
        print(f"library check failed, not importing {item.get('path')}: {ex}", file=sys.stderr)
        return True


def classify_imports(orphans, manual_paths):
    """Ask the right arr what it would do with each orphan folder.
    Returns (importable, rejected, manual_keep). Manual downloads are never
    quarantined: import attempts are fine (hardlinks, non-destructive), but a
    rejected manual item just stays where it is."""
    importable, rejected, manual_keep = [], [], []
    # group orphan files by their release folder (or the file itself if loose)
    folders = {}
    for fp, size in orphans:
        rel = fp.relative_to(DOWNLOADS)
        if len(rel.parts) == 1:
            key = fp  # loose file in downloads root
        elif rel.parts[0] in ("radarr", "tv-sonarr", "Movies", "TV") and len(rel.parts) == 2:
            key = fp  # loose file in category root
        else:
            # release folder: downloads/<cat>/<release>/... or downloads/<release>/...
            idx = 1 if rel.parts[0] in ("radarr", "tv-sonarr", "Movies", "TV") else 0
            key = DOWNLOADS / Path(*rel.parts[:idx + 1])
        folders.setdefault(key, []).append((fp, size))

    for folder, files in sorted(folders.items()):
        total = sum(s for _, s in files)
        rel = folder.relative_to(DOWNLOADS)
        top = rel.parts[0] if rel.parts else ""
        fnorm = os.path.normpath(str(folder))
        manual = is_manual(folder) or any(
            fnorm == m or fnorm.startswith(m + os.sep) for m in manual_paths)
        if top == "tv-sonarr":
            arrs = [("Sonarr", SONARR_URL, SONARR_KEY)]
        elif top == "radarr":
            arrs = [("Radarr", RADARR_URL, RADARR_KEY)]
        else:  # manual pack - try radarr first, then sonarr
            arrs = [("Radarr", RADARR_URL, RADARR_KEY), ("Sonarr", SONARR_URL, SONARR_KEY)]
        decided = False
        for arr_name, base, key in arrs:
            try:
                q = urllib.parse.quote(str(folder))
                items = arr_api(base, key, f"manualimport?folder={q}&filterExistingFiles=false")
            except Exception as e:
                continue
            if not items:
                continue
            ok = [i for i in items if not i.get("rejections")]
            rej = [i for i in items if i.get("rejections")]
            dup = [i for i in ok if in_library(arr_name, base, key, i)]
            ok = [i for i in ok if i not in dup]
            if dup and not ok:
                r0 = "already in library"
                if manual:
                    manual_keep.append((folder, files, total, f"manual download - kept ({arr_name}: {r0})"))
                else:
                    rejected.append((folder, files, total, f"{arr_name}: {r0}"))
                decided = True
                break
            if ok:
                reasons = f"{arr_name}: {len(ok)}/{len(items)} files importable"
                importable.append((folder, files, total, arr_name, base, key, ok, reasons))
                decided = True
                break
            elif rej:
                r0 = rej[0]["rejections"][0].get("reason", "?")
                if manual:
                    manual_keep.append((folder, files, total,
                                        f"manual download - kept ({arr_name}: {r0})"))
                else:
                    reasons = f"{arr_name}: rejected ({r0})"
                    rejected.append((folder, files, total, reasons))
                decided = True
                break
        if not decided:
            if manual:
                manual_keep.append((folder, files, total, "manual download - kept"))
            else:
                rejected.append((folder, files, total, "no arr recognized it"))
    return importable, rejected, manual_keep


def purge_candidates():
    out = []
    if not QUARANTINE.is_dir():
        return out
    cutoff = time.time() - PURGE_DAYS * 86400
    for d in sorted(QUARANTINE.iterdir()):
        if d.is_dir() and d.stat().st_mtime < cutoff:
            size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            out.append((d, size))
    return out


def do_import(entry):
    folder, files, total, arr_name, base, key, ok_items, _ = entry
    payload = {
        "name": "ManualImport",
        "importMode": "auto",
        "files": [
            {k: i[k] for k in
             ("path", "quality", "languages") if k in i} |
            ({"movieId": i["movie"]["id"]} if i.get("movie") else {}) |
            ({"seriesId": i["series"]["id"],
              "episodeIds": [e["id"] for e in i.get("episodes", [])]} if i.get("series") else {})
            for i in ok_items
        ],
    }
    arr_api(base, key, "command", payload=payload, method="POST")


def do_quarantine(folder_or_file):
    """Rename into .quarantine on the branch(es) that hold it. Never copies."""
    rel = Path(folder_or_file).relative_to(POOL)
    moved = 0
    for br in BRANCHES:
        src = br / rel
        if not os.path.ismount(br) or not src.exists():
            continue
        dest = (br / QUARANTINE.relative_to(POOL) / date.today().isoformat()
                / Path(folder_or_file).relative_to(DOWNLOADS))
        if dest.exists():
            raise RuntimeError(f"{dest} already exists")
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dest)
        moved += 1
    if not moved:
        raise RuntimeError("not found on any pool branch")


def cleanup_empty_dirs():
    for root, dirs, files in os.walk(DOWNLOADS, topdown=False):
        rp = os.path.normpath(root)
        if rp == str(DOWNLOADS) or rp.startswith(str(QUARANTINE)):
            continue
        # keep the category roots even when empty
        if Path(rp).parent == DOWNLOADS:
            continue
        try:
            if not os.listdir(rp):
                os.rmdir(rp)
        except OSError:
            pass


def notify(title, msg):
    """Email via msmtp when configured; fall back to ntfy."""
    if Path.home().joinpath(".msmtprc").is_file():
        mail = f"To: {NOTIFY_EMAIL}\nSubject: {title}\n\n{msg}\n"
        try:
            subprocess.run(["msmtp", NOTIFY_EMAIL], input=mail.encode(),
                           timeout=60, check=True)
            return
        except Exception:
            pass
    try:
        req = urllib.request.Request(NTFY_URL, data=msg.encode(),
                                     headers={"Title": title})
        urllib.request.urlopen(req, timeout=15)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    dry = args.dry_run
    tag = "[DRY RUN] " if dry else ""

    lock = open(LOCK, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)   # held until exit

    protected, manual_paths = build_protected()
    orphans, young, prot = scan_orphans(protected)
    importable, rejected, manual_keep = classify_imports(orphans, manual_paths)
    purges = purge_candidates()

    print(f"=== downloads-janitor {tag}{datetime.now():%Y-%m-%d %H:%M} ===\n")
    print(f"protected (active torrent / arr queue): {len(prot)} files, "
          f"{human(sum(s for _, s in prot))}")
    for fp, s in prot:
        print(f"  KEEP(active)  {human(s):>8}  {fp.relative_to(DOWNLOADS)}")
    print(f"\ntoo young (< {AGE_DAYS}d): {len(young)} files, "
          f"{human(sum(s for _, s in young))}")
    for fp, s in young:
        print(f"  KEEP(young)   {human(s):>8}  {fp.relative_to(DOWNLOADS)}")

    print(f"\nMANUAL downloads - never touched ({len(manual_keep)} groups):")
    for folder, files, total, reasons in manual_keep:
        print(f"  MANUAL  {human(total):>8}  {folder.relative_to(DOWNLOADS)}  [{reasons}]")

    print(f"\nwould IMPORT via arr ({len(importable)} groups):")
    for folder, files, total, arr_name, *_ , reasons in importable:
        print(f"  IMPORT  {human(total):>8}  {folder.relative_to(DOWNLOADS)}  [{reasons}]")

    print(f"\nwould QUARANTINE ({len(rejected)} groups):")
    qtotal = 0
    for folder, files, total, reasons in rejected:
        qtotal += total
        print(f"  QUAR    {human(total):>8}  {folder.relative_to(DOWNLOADS)}  [{reasons}]")
    print(f"  quarantine total: {human(qtotal)}")

    print(f"\nwould PURGE (quarantine > {PURGE_DAYS}d old):")
    for d, size in purges:
        print(f"  PURGE   {human(size):>8}  {d}")
    if not purges:
        print("  (nothing)")

    if dry:
        print("\ndry run - nothing changed.")
        return

    imported_n = 0
    for entry in importable:
        try:
            do_import(entry)
            imported_n += 1
        except Exception as e:
            print(f"import failed for {entry[0]}: {e}", file=sys.stderr)
    # give the arrs a moment to grab files before we move anything
    if imported_n:
        time.sleep(120)
    failed = []
    for folder, files, total, reasons in rejected:
        try:
            do_quarantine(folder)
        except Exception as e:
            failed.append(folder)
            print(f"quarantine failed for {folder}: {e}", file=sys.stderr)
    for d, size in purges:
        shutil.rmtree(d, ignore_errors=True)
    cleanup_empty_dirs()

    quar_list = "\n".join(f"  {str(f.relative_to(DOWNLOADS))} ({human(t)})"
                          for f, _, t, _ in rejected) or "  (none)"
    if not rejected and not purges:   # the user 2026-11-07: email only when something was quarantined/purged
        return
    notify("MediaServer downloads janitor",
           f"imported {imported_n} groups, quarantined {len(rejected)} groups "
           f"({human(qtotal)} pending purge in {PURGE_DAYS}d), "
           + (f"QUARANTINE FAILED for {len(failed)}, see janitor.log. " if failed else "") +
           f"purged {len(purges)} old quarantine dirs "
           f"({human(sum(s for _, s in purges))} freed)\n\n"
           f"quarantined (rescue window {PURGE_DAYS} days):\n{quar_list}")


if __name__ == "__main__":
    main()
