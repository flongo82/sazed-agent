"""scripts/backup.py: una copia di coppermind coerente, controllata, compressa e messa nella cartella
in un colpo solo, con le più vecchie tolte oltre keep; gli altri file della cartella restano."""

import datetime
import gzip
import importlib.util
import shutil
import sqlite3
import stat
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


if __name__ == "__main__":
    unittest.main()
