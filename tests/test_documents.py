"""La lettura dei documenti, con il vero poppler: di norma i dati del file e le prime pagine
(qualcuna in più se dicono poco), tutto il testo solo se richiesto; EPUB, DOCX, ODT,
presentazioni e testo; scansioni, formati sconosciuti e archivi che si srotolano oltre misura."""

import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from sazed_agent import documents
from sazed_agent.documents import Documents
from sazed_agent.reader import ReadError
from tests.files import docx, epub, odp, odt, pdf, pptx


class DocumentsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.documents = Documents()

    def file(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path

    async def test_a_pdf_is_glanced_at_its_first_pages_with_its_metadata(self):
        path = self.file("file", pdf(["On the Analytical Engine", "Abstract: a machine that weaves numbers",
                                      "Chapter three, never read"], title="Analytical Engine", author="Ada Lovelace"))
        with mock.patch.object(documents, "GLANCE_LITTLE", 40):  # due pagine che dicono abbastanza: bastano
            got = await self.documents.read(path, "engine.pdf", "application/pdf")
        self.assertEqual((got.title, got.author, got.complete, got.images), ("Analytical Engine", "Ada Lovelace",
                                                                             False, ()))
        self.assertIn("Abstract: a machine that weaves numbers", got.text)
        self.assertNotIn("Chapter three", got.text)

    async def test_a_pdf_read_in_full_gives_all_its_text(self):
        path = self.file("file", pdf(["one", "two", "Chapter three, read at last"], title="Microsoft Word - bozza.docx"))
        got = await self.documents.read(path, full=True)
        self.assertEqual((got.title, got.complete), (None, True))  # il nome del file non è un titolo
        self.assertIn("Chapter three, read at last", got.text)

    async def test_a_short_pdf_is_read_whole_even_at_a_glance(self):
        got = await self.documents.read(self.file("file", pdf(["Ricevuta numero 42, pagata il 3 novembre"])))
        self.assertTrue(got.complete)

    async def test_a_pdf_whose_first_pages_say_little_is_looked_at_further_within_the_same_limit(self):
        front = ["The Weaving Engine", "Revised printing", "Printed in Turin"]  # copertina e frontespizio
        book = front + [f"Chapter {n}: " + "thread and number " * 20 for n in range(1, 21)]
        got = await self.documents.read(self.file("book", pdf(book)))
        self.assertIn("Chapter 1: thread and number", got.text)  # più avanti c'è di che cosa parla
        self.assertIn("Printed in Turin", got.text)
        self.assertEqual(got.text.count("Chapter"), documents.GLANCE_FURTHER - len(front))  # ma solo fin lì
        self.assertEqual((got.complete, got.images), (False, ()))
        with mock.patch.object(documents, "GLANCE_CHARS", 300):  # e il testo resta entro il limite di sempre
            cut = await self.documents.read(self.file("book", pdf(book)))
        self.assertEqual((len(cut.text), cut.complete), (len("Text:\n") + 300, False))
        short = await self.documents.read(self.file("short", pdf(front + ["Chapter 1: the only one"])))
        self.assertEqual((short.complete, "the only one" in short.text), (True, True))  # un documento breve c'è tutto
        with mock.patch.object(self.documents, "_text", wraps=self.documents._text) as text:
            await self.documents.read(self.file("pair", pdf(front[:2])))  # due pagine in tutto: non c'è altro da guardare
        self.assertEqual(text.call_count, 1)

    async def test_a_scanned_pdf_with_many_pages_is_still_a_scan(self):
        got = await self.documents.read(self.file("file", pdf([], scan=True)))
        self.assertEqual(len(got.images), 1)
        with mock.patch.object(documents, "GLANCE_PAGES", 0):  # come se le pagine fossero più di quelle guardate
            got = await self.documents.read(self.file("file", pdf([], scan=True)))
        self.assertEqual((len(got.images), got.text, got.complete), (1, None, False))

    async def test_a_scanned_pdf_shows_its_first_page_to_claude(self):
        path = self.file("file", pdf([], scan=True))
        got = await self.documents.read(path)
        [(kind, data)] = got.images
        self.assertEqual((kind, data[:2], got.complete), ("image/jpeg", b"\xff\xd8", False))
        with self.assertRaises(ReadError) as ctx:
            await self.documents.read(path, full=True)
        self.assertTrue(ctx.exception.permanent)

    async def test_an_epub_gives_its_metadata_and_its_chapters_in_order(self):
        epub(self.dir / "book", [("Prologo", "La cenere cadeva dal cielo."), ("Uno", "Vin guardava le brume.")])
        got = await self.documents.read(self.dir / "book", "pozzo.epub", "application/epub+zip")
        self.assertEqual((got.title, got.author, got.complete), ("Il pozzo dell'ascensione", "Brandon Sanderson", True))
        self.assertTrue(got.text.startswith("Description:\nIl secondo romanzo di Mistborn."))
        self.assertLess(got.text.index("La cenere"), got.text.index("Vin guardava"))

    async def test_a_long_epub_is_glanced_and_read_in_full_only_when_asked(self):
        chapters = [(f"Capitolo {i}", "parola " * 900 + f"fine del capitolo {i}") for i in range(5)]
        epub(self.dir / "book", chapters, creators=("Ada", "Bea"), description=None)
        glance = await self.documents.read(self.dir / "book")
        self.assertEqual((glance.author, glance.complete, "capitolo 4" in glance.text), ("Ada, Bea", False, False))
        self.assertLessEqual(len(glance.text), documents.GLANCE_CHARS + 10)
        whole = await self.documents.read(self.dir / "book", full=True)
        self.assertEqual((whole.complete, "fine del capitolo 4" in whole.text), (True, True))

    async def test_docx_odt_and_plain_text(self):
        docx(self.dir / "d", ["Contratto di locazione", "Tra Ada e Bea"], title="Contratto", creator="Studio Rossi")
        got = await self.documents.read(self.dir / "d", "contratto.docx")
        self.assertEqual((got.title, got.author, got.text), ("Contratto", "Studio Rossi",
                                                             "Text:\nContratto di locazione\nTra Ada e Bea"))
        odt(self.dir / "o", "Verbale", ["Presenti: Ada"], title="Verbale di condominio", creator="Bea")
        got = await self.documents.read(self.dir / "o")
        self.assertEqual((got.title, got.author, got.text), ("Verbale di condominio", "Bea",
                                                             "Text:\nVerbale\nPresenti: Ada fine"))
        got = await self.documents.read(self.file("t", "riso\r\n\r\n\r\n\r\nparmigiano  \n".encode()), "spesa.txt")
        self.assertEqual((got.text, got.complete), ("Text:\nriso\n\nparmigiano", True))

    async def test_a_presentation_gives_the_words_of_its_slides_in_the_order_it_shows_them(self):
        slides = [["Grazie", "Domande?"], ["La rete di casa", "Ada Rossi\nPolitecnico"], [], ["Indirizzi", "Un router, due reti"]]
        pptx(self.dir / "p", slides, title="PowerPoint Presentation", creator="Ada Rossi", shown=[2, 3, 4, 1],
             fallback="copia per i programmi vecchi")
        got = await self.documents.read(self.dir / "p", "rete.pptx")
        self.assertEqual((got.title, got.author, got.complete), (None, "Ada Rossi", True))  # il titolo del programma no
        self.assertEqual(got.text, "Text:\nSlide 1:\nLa rete di casa\nAda Rossi\nPolitecnico\n\n"
                                   "Slide 3:\nIndirizzi\nUn router, due reti\n\nSlide 4:\nGrazie\nDomande?")
        pptx(self.dir / "q", [["uno"]] * 2 + [["tre"]] + [["x"]] * 6 + [["dieci"]], title="Corso di reti", index=False)
        got = await self.documents.read(self.dir / "q")  # senza indice: per numero, e la decima dopo la nona
        self.assertEqual(got.title, "Corso di reti")
        self.assertTrue(got.text.endswith("Slide 3:\ntre\n\n" + "".join(f"Slide {n}:\nx\n\n" for n in range(4, 10))
                                          + "Slide 10:\ndieci"))
        with zipfile.ZipFile(self.dir / "vuota", "w") as z:
            z.writestr("ppt/presentation.xml", "<presentation/>")
        with self.assertRaises(ReadError) as ctx:
            await self.documents.read(self.dir / "vuota")
        self.assertEqual((str(ctx.exception), ctx.exception.permanent), ("presentazione senza diapositive", True))

    async def test_a_long_presentation_is_glanced_and_read_in_full_only_when_asked(self):
        pptx(self.dir / "p", [[f"Lezione {n}", "parola " * 300] for n in range(1, 21)])
        with mock.patch.object(documents._Archive, "xml", autospec=True, side_effect=documents._Archive.xml) as opened:
            glance = await self.documents.read(self.dir / "p")
        self.assertEqual((glance.complete, "Lezione 1\n" in glance.text, "Lezione 20" in glance.text), (False, True, False))
        self.assertLessEqual(len(glance.text), documents.GLANCE_CHARS + 10)
        self.assertLess(opened.call_count, 10)  # le diapositive che non servono non si aprono
        whole = await self.documents.read(self.dir / "p", full=True)
        self.assertEqual((whole.complete, "Slide 20:\nLezione 20" in whole.text), (True, True))
        odp(self.dir / "o", [[f"Lezione {n}"] for n in range(1, 6)])
        with mock.patch.object(documents, "SLIDES_MAX", 2):  # e mai più di tante, per quante ne prometta il file
            few = [await self.documents.read(self.dir / name, full=True) for name in ("p", "o")]
        self.assertEqual([("Lezione 2" in f.text, "Lezione 3" in f.text) for f in few], [(True, False)] * 2)

    async def test_an_opendocument_presentation_is_read_like_the_others_without_its_notes(self):
        odp(self.dir / "o", [["Il rendiconto", "Entrate e uscite"], [], ["Conclusioni"]], title="Rendiconto 2021",
            creator="Bea", notes="da dire a voce")
        got = await self.documents.read(self.dir / "o", "rendiconto.odp")
        self.assertEqual((got.title, got.author, got.complete), ("Rendiconto 2021", "Bea", True))
        self.assertEqual(got.text, "Text:\nSlide 1:\nIl rendiconto\nEntrate e uscite\n\nSlide 3:\nConclusioni")
        for name in ("rendiconto.odp", "Rendiconto.PPTX", "Diapositiva 1"):  # il nome del file, o quello del programma
            with self.subTest(name):
                odp(self.dir / "n", [["Il rendiconto"]], title=name)
                self.assertIsNone((await self.documents.read(self.dir / "n")).title)

    async def test_a_file_nested_beyond_any_sense_is_read_without_harm(self):
        deep = "<a:g>" * 5000 + "<a:p><a:r><a:t>in fondo</a:t></a:r></a:p>" + "</a:g>" * 5000
        with zipfile.ZipFile(self.dir / "p", "w") as z:
            z.writestr("ppt/presentation.xml", "<presentation/>")
            z.writestr("ppt/slides/slide1.xml", f'<p:sld xmlns:a="a" xmlns:p="p">{deep}</p:sld>')
        got = await self.documents.read(self.dir / "p")
        self.assertEqual(got.text, "Text:\nSlide 1:\nin fondo")

    async def test_what_cannot_be_read_says_so_for_good(self):
        with zipfile.ZipFile(self.dir / "z", "w") as z:
            z.writestr("foto.jpg", b"\xff\xd8")
        cases = [(self.file("bin", b"\x00\x01\x02 binario"), "programma.exe", "application/octet-stream"),
                 (self.dir / "z", "archivio.zip", "application/zip"),
                 (self.file("rotto", b"%PDF-1.4 rotto"), "rotto.pdf", "application/pdf")]
        for path, name, mime in cases:
            with self.subTest(name), self.assertRaises(ReadError) as ctx:
                await self.documents.read(path, name, mime)
            self.assertTrue(ctx.exception.permanent)

    async def test_an_archive_that_unrolls_beyond_measure_is_refused(self):
        docx(self.dir / "d", ["x" * 5000])
        with mock.patch.object(documents, "MEMBER_MAX", 1000), self.assertRaises(ReadError) as ctx:
            await self.documents.read(self.dir / "d")
        self.assertIn("oltre misura", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
