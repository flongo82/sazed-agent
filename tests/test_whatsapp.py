"""L'esportazione di una chat di WhatsApp: come si legge e come entra in coppermind."""

import datetime
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from sazed_agent import whatsapp
from sazed_agent.coppermind import Coppermind, Draft
from sazed_agent.journal import Journal
from sazed_agent.whatsapp import ExportError, bring, parse, read_export, senders, take_back

ANDROID = """02/03/21, 17:16 - I messaggi e le chiamate sono crittografati end-to-end.
02/03/21, 17:16 - Hai creato questo gruppo
02/03/21, 17:20 - Ada: https://www.instagram.com/reel/AAA111/?igsh=abc123
14/03/21, 09:05 - Ada: \u200eIMG-20210314-WA0007.jpg (file allegato)
da provare
19/04/21, 12:00 - Ada: Ingredienti:

Farina 00, 250 g;
Acqua, 150 ml.
21/04/21, 21:30 - Ada: Un video per dopo: https://youtu.be/VID0001?si=xyz
02/01/22, 08:00 - Ada: https://example.com/ricette/torta <Questo messaggio è stato modificato>
03/01/22, 08:00 - Ada: Questo messaggio è stato eliminato
04/01/22, 08:00 - Ada: <Media omessi>
05/01/22, 08:00 - Ada: https://www.instagram.com/reel/AAA111/
"""

IPHONE = """[02/03/21, 17:16:05] Appunti: \u200eI messaggi e le chiamate sono crittografati end-to-end.
[02/03/21, 17:20:41] Ada: https://example.com/a
[03/03/21, 09:00:00] Bo: guarda qui https://example.com/b, bello
[03/03/21, 09:01:00] Bo: \u200e<allegato: 00000012-PHOTO-2021-03-03-09-01-00.jpg>
"""


class ParseTest(unittest.TestCase):
    def test_an_android_export_gives_dates_links_words_and_files(self):
        got = parse(ANDROID)
        self.assertEqual(len(got), 8)  # i due avvisi di WhatsApp non sono messaggi
        self.assertEqual(senders(got), [("Ada", 8)])
        reel, photo, recipe, video, page, deleted, omitted, again = got
        self.assertEqual((reel.when, reel.urls, reel.words, reel.file),
                         (datetime.datetime(2021, 3, 2, 17, 20), ("https://www.instagram.com/reel/AAA111/?igsh=abc123",),
                          None, None))
        self.assertEqual((photo.file, photo.words, photo.urls), ("IMG-20210314-WA0007.jpg", "da provare", ()))
        self.assertEqual(recipe.words, "Ingredienti:\n\nFarina 00, 250 g;\nAcqua, 150 ml.")  # le righe che seguono
        self.assertEqual((video.urls, video.words), (("https://youtu.be/VID0001?si=xyz",), "Un video per dopo:"))
        self.assertEqual((page.urls, page.words), (("https://example.com/ricette/torta",), None))  # via il segno
        self.assertEqual((deleted.deleted, deleted.words, omitted.omitted, omitted.words), (True, None, True, None))
        self.assertEqual(again.when, datetime.datetime(2022, 1, 5, 8, 0))

    def test_a_document_without_an_extension_is_still_a_file_and_not_a_note(self):
        got = parse("14/03/21, 09:05 - Ada: \u200eDOC-20210314-WA0008. (file allegato)\n"
                    "14/03/21, 09:06 - Ada: \u200eDOC-20210314-WA0009. (file attached)\nil manuale\n"
                    "14/03/21, 09:07 - Ada: Finito. (file allegato a parte)\n")
        self.assertEqual([(m.file, m.words) for m in got],
                         [("DOC-20210314-WA0008.", None), ("DOC-20210314-WA0009.", "il manuale"),
                          (None, "Finito. (file allegato a parte)")])  # parole che gli somigliano restano parole
        self.assertEqual([whatsapp._drafts(m) for m in got[:2]], [[], []])  # un file non si importa, né la sua didascalia
        self.assertEqual([d.source for d in whatsapp._drafts(got[2])], ["note"])

    def test_an_iphone_export_reads_the_same_way(self):
        got = parse(IPHONE)
        self.assertEqual(senders(got), [("Bo", 2), ("Ada", 1), ("Appunti", 1)])
        ada, bo, photo = [m for m in got if m.sender != "Appunti"]
        self.assertEqual((ada.when, ada.urls), (datetime.datetime(2021, 3, 2, 17, 20, 41), ("https://example.com/a",)))
        self.assertEqual((bo.urls, bo.words), (("https://example.com/b",), "guarda qui bello"))
        self.assertEqual((photo.file, photo.words), ("00000012-PHOTO-2021-03-03-09-01-00.jpg", None))

    def test_the_dates_say_whether_the_month_comes_first_and_the_clock_may_have_two_halves(self):
        got = parse("1/15/24, 3:45 PM - Ada: https://example.com/a\n2/3/24, 12:05 AM - Ada: https://example.com/b\n")
        self.assertEqual([m.when for m in got], [datetime.datetime(2024, 1, 15, 15, 45),
                                                 datetime.datetime(2024, 2, 3, 0, 5)])
        self.assertEqual(parse("03/02/24, 10:00 - Ada: ciao\n")[0].when, datetime.datetime(2024, 2, 3, 10, 0))

    def test_what_is_not_an_export_is_refused(self):
        with self.assertRaises(ExportError):
            parse("una lista della spesa\nlatte\npane\n")

    def test_the_reference_is_negative_and_always_the_same_for_the_same_message(self):
        a, b = parse(ANDROID)[0], parse(ANDROID)[0]
        self.assertEqual(a.ref, b.ref)
        self.assertLess(a.ref, 0)
        self.assertEqual(len({m.ref for m in parse(ANDROID)}), 8)


class ExportFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def test_the_chat_is_read_from_the_zip_or_from_the_text_alone(self):
        packed = self.dir / "Chat WhatsApp.zip"
        with zipfile.ZipFile(packed, "w") as z:
            z.writestr("Chat WhatsApp con Appunti.txt", "\ufeff" + ANDROID)
            z.writestr("IMG-20210314-WA0007.jpg", b"jpeg")
        text, files = read_export(packed)
        self.assertEqual((len(parse(text)), files), (8, ("IMG-20210314-WA0007.jpg",)))
        plain = self.dir / "chat.txt"
        plain.write_text(ANDROID, encoding="utf-8")
        self.assertEqual(read_export(plain), (ANDROID, ()))

    def test_a_zip_without_one_chat_or_a_missing_file_says_so(self):
        packed = self.dir / "due.zip"
        with zipfile.ZipFile(packed, "w") as z:
            z.writestr("a.txt", ANDROID)
            z.writestr("b.txt", ANDROID)
        with self.assertRaises(ExportError) as ctx:
            read_export(packed)
        self.assertIn("2 file di testo", str(ctx.exception))
        with self.assertRaises(ExportError):
            read_export(self.dir / "non-c'è.zip")


class BringTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(self.journal.close)
        self.memory = Coppermind(self.journal.db)
        self.messages = parse(ANDROID)

    def items(self):
        return {i.url or i.note: i for i in self.memory.search(limit=50).items}

    def test_links_and_notes_arrive_with_the_date_they_had_and_files_stay_out(self):
        report = bring(self.memory, 42, self.messages)
        self.assertEqual((report.messages, report.saved, report.already, report.notes, report.files, report.empty),
                         (5, 4, 1, 1, 2, 1))  # il reel mandato due volte è un elemento solo
        items = self.items()
        reel = items["https://www.instagram.com/reel/AAA111/"]
        self.assertEqual((reel.sent_at, reel.platform, reel.extraction, reel.imported),
                         (int(datetime.datetime(2021, 3, 2, 17, 20).timestamp()), "instagram", "pending", True))
        self.assertEqual(items["https://youtu.be/VID0001"].note, "Un video per dopo:")  # le parole accanto al link
        note = items["Ingredienti:\n\nFarina 00, 250 g;\nAcqua, 150 ml."]
        self.assertEqual((note.source, note.extraction, note.sent_at),
                         ("note", "pending", int(datetime.datetime(2021, 4, 19, 12, 0).timestamp())))
        self.assertNotIn("da provare", items)  # la didascalia segue il suo file, che non si importa
        self.assertEqual(len(items), 4)

    def test_done_again_it_adds_nothing(self):
        bring(self.memory, 42, self.messages)
        mentions = self.journal.db.execute("SELECT COUNT(*) FROM mentions").fetchone()[0]
        report = bring(self.memory, 42, self.messages)
        self.assertEqual((report.saved, report.already, report.notes, self.memory.count()), (0, 5, 0, 4))
        self.assertEqual(self.journal.db.execute("SELECT COUNT(*) FROM mentions").fetchone()[0], mentions)

    def test_a_dry_run_counts_the_same_and_writes_nothing(self):
        report = bring(self.memory, 42, self.messages, dry_run=True)
        self.assertEqual((report.messages, report.saved, report.already, report.notes, self.memory.count()),
                         (5, 4, 1, 1, 0))

    def test_a_link_the_chat_already_brought_stays_one_item_and_taking_back_leaves_it(self):
        self.memory.save(42, 7, 1_700_000_000, [Draft("link", url="https://example.com/ricette/torta")])
        report = bring(self.memory, 42, self.messages)
        self.assertEqual((report.saved, report.already, self.memory.count()), (3, 2, 4))
        self.assertEqual(take_back(self.memory, 42, self.messages), 3)
        left = self.memory.search(limit=50).items
        self.assertEqual([(i.url, i.message_id) for i in left], [("https://example.com/ricette/torta", 7)])

    def test_sites_are_spread_along_the_whole_queue_so_that_no_site_is_asked_in_a_row(self):
        text = "".join(f"0{n}/01/24, 10:00 - Ada: https://www.instagram.com/reel/R{n}/\n" for n in (1, 2, 3, 4, 5, 6))
        text += "".join(f"0{n}/02/24, 10:00 - Ada: https://youtu.be/Y{n}\n" for n in (1, 2))
        text += "01/03/24, 10:00 - Ada: https://example.com/pagina\n"
        bring(self.memory, 42, parse(text))
        order = [r[0] for r in self.journal.db.execute("SELECT platform FROM items ORDER BY id")]
        self.assertEqual(order, ["instagram", "instagram", "youtube", "instagram", "web", "instagram", "instagram",
                                 "youtube", "instagram"])  # sei su nove: mai più di due di fila, nemmeno in fondo
        reels = [r[0] for r in self.journal.db.execute("SELECT url FROM items WHERE platform = 'instagram' ORDER BY id")]
        self.assertEqual(reels, sorted(reels))  # e ogni sito resta nel suo ordine di tempo


if __name__ == "__main__":
    unittest.main()
