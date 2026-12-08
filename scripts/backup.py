#!/usr/bin/env python3
"""A copy of coppermind (the catalogue and the journal of messages) in a folder of your choice,
for example one that a cloud client syncs. It runs on this computer, not in the container, and
the agent can keep running: SQLite's backup API takes a consistent copy even while it writes.

- The folder is `directory` in the [backup] section of config.toml; `keep` says how many copies
  stay (14 by default). If the folder is missing but its parent exists, it is created.
- Each copy is coppermind-YYYY-MM-DD.db.gz, checked (PRAGMA integrity_check) before it goes there,
  readable only by you. It is prepared next to the database and moved into the folder in one
  step, so a sync client never sees half a file; a second copy on the same day replaces the first.
- Beyond `keep`, the oldest copies go away; other files in the folder are never touched.
- Secrets, models and configuration are not copied.

To restore a copy: systemctl --user stop sazed-agent; then, in this folder,
  gunzip -c <copy> > data/coppermind.db && rm -f data/coppermind.db-wal data/coppermind.db-shm
and systemctl --user start sazed-agent.

Usage: scripts/backup.py [config.toml]   (scripts/install-backup.sh runs it every day)
Only Python's standard library: it needs nothing installed.
"""

import datetime
import gzip
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import tomllib
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent.parent
COPY = re.compile(r"coppermind-\d{4}-\d{2}-\d{2}\.db\.gz")
KEEP = 14


class BackupError(Exception):
    """The copy could not be made: the message says why, and what to do."""


def backup(config_path, today=None):
    """Makes today's copy and removes the oldest ones beyond keep. Returns (copy, items, copies kept)."""
    config_path = Path(config_path)
    try:
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as err:
        raise BackupError(f"{config_path} cannot be read: {err}") from None
    section = config.get("backup") or {}
    directory = section.get("directory")
    if not isinstance(directory, str) or not directory.strip():
        raise BackupError(f"{config_path} has no [backup] directory: set the folder for the copies there")
    keep = section.get("keep", KEEP)
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 1:
        raise BackupError("[backup] keep must be a whole number, 1 or more")
    target = Path(directory).expanduser()
    if not target.is_dir():
        if not target.parent.is_dir():
            raise BackupError(f"{target.parent} does not exist: fix [backup] directory in {config_path}")
        target.mkdir(mode=0o700)
    data_dir = config_path.parent / ((config.get("storage") or {}).get("data_dir") or "data")
    source = data_dir / "coppermind.db"
    if not source.is_file():
        raise BackupError(f"{source} does not exist: there is nothing to copy yet")

    name = f"coppermind-{(today or datetime.date.today()).isoformat()}.db.gz"
    with tempfile.TemporaryDirectory(dir=data_dir, prefix=".backup-") as work:
        snapshot = Path(work) / "coppermind.db"
        live = sqlite3.connect(source, timeout=30)
        try:
            copy = sqlite3.connect(snapshot)
            try:
                live.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise BackupError("the copy did not pass SQLite's integrity check: nothing was saved")
                items = copy.execute("SELECT COUNT(*) FROM items").fetchone()[0] if copy.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'items'").fetchone() else 0
            finally:
                copy.close()
        finally:
            live.close()
        packed = Path(work) / name
        with open(snapshot, "rb") as raw, gzip.open(packed, "wb") as out:
            shutil.copyfileobj(raw, out)
        packed.chmod(0o600)
        final = target / name
        try:
            os.replace(packed, final)  # same disk: in one step
        except OSError:  # another disk: a hidden copy first, then the name
            _move_across(packed, target, final)

    copies = sorted(p for p in target.iterdir() if COPY.fullmatch(p.name))
    for old in copies[:-keep]:
        old.unlink()
    return final, items, min(len(copies), keep)


def _move_across(packed, target, final):
    """Copies packed into the folder under a hidden name of its own, private from the start
    (mkstemp: 0600, never an existing file), then gives it the final name in one step. If anything
    fails, the hidden file goes away."""
    fd, partial = tempfile.mkstemp(dir=target, prefix=f".{final.name}.", suffix=".part")
    try:
        with open(fd, "wb") as out, open(packed, "rb") as raw:
            shutil.copyfileobj(raw, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, final)
    except BaseException:
        try:
            os.unlink(partial)
        except FileNotFoundError:
            pass
        raise


def main(argv):
    config_path = Path(argv[1]) if len(argv) > 1 else AGENT_DIR / "config.toml"
    try:
        final, items, kept = backup(config_path)
    except (BackupError, OSError, sqlite3.Error) as err:
        print(f"No copy of coppermind: {err}", file=sys.stderr)
        return 1
    print(f"Copy of coppermind ({items} items) saved as {final}; {kept} {'copy' if kept == 1 else 'copies'} kept.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
