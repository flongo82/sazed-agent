"""scripts/backup.py: una copia di coppermind coerente, controllata, compressa e messa nella cartella
in un colpo solo, con le più vecchie tolte oltre keep; gli altri file della cartella restano."""

import datetime
import gzip
import importlib.util
import os
import shutil
import sqlite3
import stat
import subprocess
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
