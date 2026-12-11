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
- A message forgotten with /dimentica leaves the older copies too: each copy that still holds one
  goes through the agent's own forget (its journal and coppermind code, which need nothing but
  the standard library), loses the traces and replaces the old one, keeping its date. A sync
  client may still keep earlier versions of a file for a while: that is up to its settings.
- Secrets, models and configuration are not copied.

To restore a copy: systemctl --user stop sazed-agent; then, in this folder,
  gunzip -c <copy> > data/coppermind.db && rm -f data/coppermind.db-wal data/coppermind.db-shm
and systemctl --user start sazed-agent.

Usage: scripts/backup.py [config.toml]   (scripts/install-backup.sh runs it every day)
Only Python's standard library: it needs nothing installed.
"""

import datetime
import gzip
import json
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


class ForgetError(Exception):
    """Some older copies could not forget what was forgotten after them: the message says which."""


def _settings(config_path):
    """From config.toml: the folder of the copies, how many to keep, the data folder."""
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
    data_dir = config_path.parent / ((config.get("storage") or {}).get("data_dir") or "data")
    return Path(directory).expanduser(), keep, data_dir


def backup(config_path, today=None):
    """Makes today's copy and removes the oldest ones beyond keep. Returns (copy, items, copies kept)."""
    target, keep, data_dir = _settings(config_path)
    if not target.is_dir():
        if not target.parent.is_dir():
            raise BackupError(f"{target.parent} does not exist: fix [backup] directory in {config_path}")
        target.mkdir(mode=0o700)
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


def forget_in_copies(config_path):
    """Copies made before a message was forgotten (/dimentica) forget it too. The forgotten messages
    come from the live database; each copy that still holds one of them is unpacked in a private
    folder next to the database, goes through the agent's own forget, loses the traces (text index
    compacted, VACUUM), is checked and replaces the old copy in one step, keeping its date. Copies
    that hold nothing are not touched. Returns the names of the copies rewritten; raises ForgetError
    naming those that could not be (they stay as they were)."""
    target, _, data_dir = _settings(config_path)
    source = data_dir / "coppermind.db"
    if not target.is_dir() or not source.is_file():
        return []
    live = sqlite3.connect(source, timeout=30)
    try:
        forgotten = _forgotten(live)
    finally:
        live.close()
    if not forgotten:
        return []
    rewritten, failed = [], []
    for path in sorted(p for p in target.iterdir() if COPY.fullmatch(p.name)):
        try:
            if _forget_in(path, forgotten, data_dir):
                rewritten.append(path.name)
        except Exception as err:  # one copy that cannot forget does not stop the others
            failed.append(f"{path.name} ({type(err).__name__}: {err})")
    if failed:
        raise ForgetError("these copies still hold forgotten messages: " + "; ".join(failed))
    return rewritten


def _forgotten(db):
    """The messages (chat, message_id) forgotten with /dimentica, in a database of the agent."""
    if "forgotten_at" not in {r[1] for r in db.execute("PRAGMA table_info(inbox)")}:
        return set()
    return {(c, m) for c, m in db.execute("SELECT DISTINCT chat_id, message_id FROM inbox"
                                           " WHERE lane = 'acquisition' AND forgotten_at IS NOT NULL")}


def _forget_in(path, forgotten, data_dir):
    """One copy forgets the messages it still holds. True if it was rewritten."""
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    from sazed_agent.coppermind import Coppermind  # the agent's own code: standard library only
    from sazed_agent.journal import Journal

    stat = path.stat()
    with tempfile.TemporaryDirectory(dir=data_dir, prefix=".forget-") as work:
        unpacked = Path(work) / "coppermind.db"
        with gzip.open(path, "rb") as packed, open(unpacked, "wb") as out:
            shutil.copyfileobj(packed, out)
        check = sqlite3.connect(unpacked)
        try:
            held = _held(check, forgotten)
        finally:
            check.close()
        if not held:
            return False
        journal = Journal(unpacked)  # opening it also reduces the quotes of what it had forgotten already
        try:
            memory = Coppermind(journal.db)
            for chat_id, message_id in sorted(held - {None}):
                journal.forget(chat_id, message_id)
                memory.forget(chat_id, message_id)
            memory.scrub()
            journal.db.execute("VACUUM")
            if journal.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ForgetError(f"{path.name} did not pass SQLite's integrity check after forgetting")
        finally:
            journal.close()
        repacked = Path(work) / path.name
        with open(unpacked, "rb") as raw, gzip.open(repacked, "wb") as out:
            shutil.copyfileobj(raw, out)
        repacked.chmod(0o600)
        try:
            os.replace(repacked, path)  # same disk: in one step
        except OSError:
            _move_across(repacked, path.parent, path)
    os.utime(path, (stat.st_atime, stat.st_mtime))  # still the copy of that day
    return True


def _held(db, forgotten):
    """What a copy still holds of the forgotten messages: the messages ((chat, message_id)) it has not
    forgotten yet, plus None if it only keeps whole quotes of them in other messages."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "inbox" not in tables:
        return set()
    marked = "forgotten_at" in {r[1] for r in db.execute("PRAGMA table_info(inbox)")}
    held = set()
    for chat_id, message_id in forgotten:
        rows = db.execute("SELECT 1 FROM inbox WHERE lane = 'acquisition' AND chat_id = ? AND message_id = ?"
                          + (" AND forgotten_at IS NULL" if marked else "") + " LIMIT 1", (chat_id, message_id))
        if rows.fetchone() or any(table in tables and db.execute(
                f"SELECT 1 FROM {table} WHERE chat_id = ? AND message_id = ? LIMIT 1", (chat_id, message_id)).fetchone()
                for table in ("mentions", "items")):
            held.add((chat_id, message_id))
    if not held:
        from sazed_agent.journal import quotes
        rows = db.execute("SELECT payload FROM inbox WHERE payload LIKE '%\"reply_to_message\"%'"
                          " OR payload LIKE '%\"pinned_message\"%'")
        if any(quotes(json.loads(payload), forgotten) for (payload,) in rows):
            held.add(None)
    return held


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
    try:
        rewritten = forget_in_copies(config_path)
    except (ForgetError, BackupError, OSError, sqlite3.Error) as err:
        print(f"Forgotten messages not taken out of every copy: {err}", file=sys.stderr)
        return 1
    if rewritten:
        print(f"Forgotten messages taken out of {len(rewritten)} older {'copy' if len(rewritten) == 1 else 'copies'}:"
              f" {', '.join(rewritten)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
