"""scripts/backup.py: una copia di coppermind coerente, controllata, compressa e messa nella cartella
in un colpo solo, con le più vecchie tolte oltre keep; gli altri file della cartella restano."""

import contextlib
import datetime
import gzip
import importlib.util
import io
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sazed_agent.coppermind import Coppermind, Draft
from sazed_agent.journal import Journal

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "backup.py"
spec = importlib.util.spec_from_file_location("backup", SCRIPT)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "data").mkdir()
        self.journal = Journal(self.dir / "data" / "coppermind.db")
        self.addCleanup(self.journal.close)
        self.memory = Coppermind(self.journal.db)
        self.memory.save(42, 10, 1, [Draft("link", url="https://example.com/a", note="da provare"),
                                     Draft("note", note="comprare il riso")])
        self.drive = self.dir / "drive"
        self.drive.mkdir()
        self.config(self.drive / "sazed")

    def config(self, directory, keep=None):
        lines = ['[storage]', 'data_dir = "data"', '', '[backup]', f'directory = "{directory}"']
        if keep is not None:
            lines.append(f"keep = {keep}")
        (self.dir / "config.toml").write_text("\n".join(lines) + "\n")

    def run_on(self, day):
        return backup.backup(self.dir / "config.toml", datetime.date(2026, 11, day))

    def test_a_copy_is_whole_checked_private_and_appears_at_once(self):
        final, items, kept = self.run_on(14)  # mentre l'agente ha il database aperto
        self.assertEqual((final.name, items, kept), ("coppermind-2026-11-14.db.gz", 2, 1))
        self.assertEqual(stat.S_IMODE(final.stat().st_mode), 0o600)
        restored = self.dir / "ripristino.db"
        restored.write_bytes(gzip.decompress(final.read_bytes()))
        db = sqlite3.connect(restored)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.execute("SELECT note FROM items WHERE source = 'link'").fetchone()[0], "da provare")
        db.close()
        self.assertEqual([p.name for p in (self.dir / "data").iterdir() if p.name.startswith(".backup")], [])
        self.assertEqual([p.name for p in final.parent.iterdir()], [final.name])  # nessun file a metà

    def across_disks(self, last_step_fails=False):
        """Come se la cartella fosse su un altro disco: il primo spostamento fallisce. Restituisce
        i permessi del file nascosto mentre si scrive."""
        moves, modes = [], []
        replace, copyfileobj = os.replace, shutil.copyfileobj

        def fake_replace(src, dst):
            moves.append(Path(src).name)
            if len(moves) == 1 or last_step_fails:
                raise OSError(18, "Invalid cross-device link")
            replace(src, dst)

        def spy(raw, out, *args):
            if isinstance(getattr(out, "name", None), int):  # il file nascosto, aperto da mkstemp
                modes.append(stat.S_IMODE(os.fstat(out.fileno()).st_mode))
            return copyfileobj(raw, out, *args)

        backup.os.replace, backup.shutil.copyfileobj = fake_replace, spy
        self.addCleanup(setattr, backup.os, "replace", replace)
        self.addCleanup(setattr, backup.shutil, "copyfileobj", copyfileobj)
        return moves, modes

    def test_across_disks_the_hidden_copy_is_private_from_the_start_and_has_a_name_of_its_own(self):
        folder = self.drive / "sazed"
        folder.mkdir()
        stale = folder / ".coppermind-2026-11-14.db.gz.part"  # lasciato da un'altra copia
        stale.write_text("vecchio")
        stale.chmod(0o644)
        moves, modes = self.across_disks()
        final, items, _ = self.run_on(14)
        self.assertEqual(modes, [0o600])
        self.assertEqual(len(moves), 2)
        self.assertRegex(moves[1], r"^\.coppermind-2026-11-14\.db\.gz\..+\.part$")
        self.assertNotEqual(moves[1], stale.name)
        self.assertEqual((stat.S_IMODE(final.stat().st_mode), items), (0o600, 2))
        self.assertEqual(gzip.decompress(final.read_bytes())[:16], b"SQLite format 3\x00")
        self.assertEqual(stale.read_text(), "vecchio")  # gli altri file non si toccano
        self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted([stale.name, final.name]))

    def test_across_disks_a_copy_that_fails_leaves_nothing_behind(self):
        folder = self.drive / "sazed"
        folder.mkdir()
        self.across_disks(last_step_fails=True)
        with self.assertRaises(OSError):
            self.run_on(14)
        self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual([p.name for p in (self.dir / "data").iterdir() if p.name.startswith(".backup")], [])

    def mistake(self):
        """Ada manda un vocale per sbaglio (messaggio 20) e poi chiede di dimenticarlo (21, che lo cita)."""
        said = {"message_id": 20, "date": 1, "chat": {"id": 42, "type": "private"}, "from": {"id": 42, "first_name": "Ada"},
                "text": "parole qwxyzzy per sbaglio"}
        self.journal.record(5, {"update_id": 5, "message": said}, "acquisition")
        self.memory.save(42, 20, 1, [Draft("note", note=said["text"])])
        self.journal.record(6, {"update_id": 6, "message": dict(said, message_id=21, text="/dimentica",
                                                                  reply_to_message=dict(said))}, "commands")

    def forget_mistake(self):
        self.journal.forget(42, 20)
        self.memory.forget(42, 20)
        self.memory.scrub()

    def unpacked(self, name):
        raw = gzip.decompress((self.drive / "sazed" / name).read_bytes())
        path = self.dir / f"unpacked-{name}.db"
        path.write_bytes(raw)
        return raw, sqlite3.connect(path)

    def test_a_message_forgotten_later_leaves_the_older_copies_too(self):
        self.mistake()
        self.run_on(1), self.run_on(2)
        self.forget_mistake()
        self.run_on(3)  # fatta dopo: non tiene nulla
        copies = {day: self.drive / "sazed" / f"coppermind-2026-11-0{day}.db.gz" for day in (1, 2, 3)}
        for day, path in copies.items():
            os.utime(path, (1_000_000 * day, 1_000_000 * day))
        untouched = copies[3].read_bytes()
        self.assertIn(b"qwxyzzy", self.unpacked(copies[1].name)[0])
        self.assertEqual(backup.forget_in_copies(self.dir / "config.toml"), [copies[1].name, copies[2].name])
        for day in (1, 2):
            raw, db = self.unpacked(copies[day].name)
            self.addCleanup(db.close)
            self.assertNotIn(b"qwxyzzy", raw)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2)  # il resto c'è tutto
            self.assertIsNotNone(db.execute("SELECT forgotten_at FROM inbox WHERE update_id = 5").fetchone()[0])
            self.assertEqual((copies[day].stat().st_mtime, stat.S_IMODE(copies[day].stat().st_mode)),
                             (1_000_000 * day, 0o600))  # sempre la copia di quel giorno, privata
        self.assertEqual((copies[3].read_bytes(), copies[3].stat().st_mtime), (untouched, 3_000_000))
        self.assertEqual(backup.forget_in_copies(self.dir / "config.toml"), [])  # rifatto: nulla da riscrivere

    def test_a_copy_that_kept_only_a_whole_quote_loses_it_too(self):
        self.mistake()
        command = self.journal.db.execute("SELECT payload FROM inbox WHERE update_id = 6").fetchone()[0]
        self.forget_mistake()
        self.journal.db.execute("UPDATE inbox SET payload = ? WHERE update_id = 6", (command,))  # come una versione di prima
        self.run_on(1)
        self.assertIn(b"qwxyzzy", self.unpacked("coppermind-2026-11-01.db.gz")[0])
        self.assertEqual(backup.forget_in_copies(self.dir / "config.toml"), ["coppermind-2026-11-01.db.gz"])
        self.assertNotIn(b"qwxyzzy", self.unpacked("coppermind-2026-11-01.db.gz")[0])

    def test_a_copy_that_cannot_forget_is_named_and_the_others_forget_all_the_same(self):
        self.mistake()
        self.run_on(1)
        self.forget_mistake()
        broken = self.drive / "sazed" / "coppermind-2026-11-05.db.gz"
        broken.write_bytes(b"non una copia")
        with self.assertRaises(backup.ForgetError) as ctx:
            backup.forget_in_copies(self.dir / "config.toml")
        self.assertIn(broken.name, str(ctx.exception))
        self.assertEqual(broken.read_bytes(), b"non una copia")
        self.assertNotIn(b"qwxyzzy", self.unpacked("coppermind-2026-11-01.db.gz")[0])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(backup.main(["backup.py", str(self.dir / "config.toml")]), 1)
        self.assertIn("saved as", out.getvalue())  # la copia del giorno c'è comunque
        self.assertIn(broken.name, err.getvalue())

    def test_the_agents_forget_needs_only_the_standard_library(self):
        code = ("import sys; sys.modules['numpy'] = None; sys.path.insert(0, sys.argv[1]);"
                " import sazed_agent.journal, sazed_agent.coppermind")
        done = subprocess.run([sys.executable, "-c", code, str(SCRIPT.parent.parent)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_old_copies_go_beyond_keep_and_other_files_stay(self):
        self.config(self.drive / "sazed", keep=2)
        (self.drive / "sazed").mkdir()
        (self.drive / "sazed" / "leggimi.txt").write_text("mio")
        for day in (10, 11, 12, 13, 13):  # due volte lo stesso giorno: una copia sola
            self.run_on(day)
        names = sorted(p.name for p in (self.drive / "sazed").iterdir())
        self.assertEqual(names, ["coppermind-2026-11-12.db.gz", "coppermind-2026-11-13.db.gz", "leggimi.txt"])

    def test_a_missing_or_wrong_setting_says_what_to_fix(self):
        (self.dir / "config.toml").write_text('[storage]\ndata_dir = "data"\n')
        with self.assertRaisesRegex(backup.BackupError, r"no \[backup\] directory"):
            self.run_on(14)
        self.config(self.dir / "non-c-e" / "sazed")
        with self.assertRaisesRegex(backup.BackupError, "does not exist: fix"):
            self.run_on(14)
        self.config(self.drive / "sazed", keep=0)
        with self.assertRaisesRegex(backup.BackupError, "keep must be"):
            self.run_on(14)
        self.assertEqual(backup.main(["backup.py", str(self.dir / "config.toml")]), 1)


FAKE_SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$SYSTEMCTL_CALLS"
case "$*" in *NextElapseUSecRealtime*) echo "domani";; esac
"""


class InstallBackupTest(unittest.TestCase):
    """scripts/install-backup.sh, con un finto systemctl: le unità e la prima copia."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.agent = self.root / "una cartella con spazi" / "sazed-agent"
        (self.agent / "scripts").mkdir(parents=True)
        (self.agent / "data").mkdir()
        for name in ("install-backup.sh", "backup.py"):
            shutil.copy(SCRIPT.parent / name, self.agent / "scripts")
        journal = Journal(self.agent / "data" / "coppermind.db")
        journal.close()
        (self.root / "drive").mkdir()
        (self.agent / "config.toml").write_text(f'[backup]\ndirectory = "{self.root / "drive" / "sazed"}"\n')
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "systemctl").write_text(FAKE_SYSTEMCTL)
        (bin_dir / "systemctl").chmod(0o755)
        self.calls = self.root / "calls"
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "XDG_CONFIG_HOME": str(self.root / "config"), "SYSTEMCTL_CALLS": str(self.calls)}

    def test_each_copy_waits_for_the_agent_after_a_wake_up_but_the_first_one_is_made_at_once(self):
        result = subprocess.run(["bash", str(self.agent / "scripts" / "install-backup.sh")],
                                env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        units = self.root / "config" / "systemd" / "user"
        service = (units / "sazed-backup.service").read_text().splitlines()
        wait = service.index("ExecStartPre=/bin/sleep 120")
        start = next(i for i, line in enumerate(service) if line.startswith("ExecStart="))
        self.assertLess(wait, start)
        self.assertIn("Persistent=true", (units / "sazed-backup.timer").read_text().splitlines())
        # la prima copia senza attesa e senza il servizio: c'è già, e il servizio non è partito
        self.assertEqual([p.name for p in (self.root / "drive" / "sazed").iterdir()],
                         [f"coppermind-{datetime.date.today().isoformat()}.db.gz"])
        self.assertIn("Copy of coppermind (0 items)", result.stdout)
        self.assertNotIn("start sazed-backup.service", self.calls.read_text())
        self.assertIn("enable --now sazed-backup.timer", self.calls.read_text())


if __name__ == "__main__":
    unittest.main()
