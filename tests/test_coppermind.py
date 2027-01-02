"""coppermind: link riconosciuti, salvataggio idempotente, modifiche, ricerca con filtri e testo."""

import calendar
import shutil
import tempfile
import unittest
from pathlib import Path

from sazed_agent.coppermind import (COLUMNS_5, SCHEMA, Coppermind, CoppermindError, Draft, Link, _statements,
                                    parse_link, reverse_key, search_key)
from sazed_agent.journal import Journal, JournalError
from tests.fake_meanings import vector


def day(y, m, d):
    """Mezzogiorno UTC di quel giorno: la stessa data in qualunque fuso."""
    return calendar.timegm((y, m, d, 12, 0, 0))


def update(update_id, chat=42):
    return {"update_id": update_id, "message": {"message_id": update_id, "chat": {"id": chat}, "text": "x"}}


class Links(unittest.TestCase):
    def test_tracking_goes_away_and_the_rest_stays(self):
        link = parse_link("https://www.giallozafferano.it/ricette/risotto.html?utm_source=x&page=2&fbclid=y#passi")
        self.assertEqual(link, Link("https://www.giallozafferano.it/ricette/risotto.html?page=2#passi",
                                    "giallozafferano.it/ricette/risotto.html?page=2", "web", "giallozafferano.it"))

    def test_every_form_of_a_youtube_video_is_the_same_link(self):
        keys = {parse_link(u).key for u in ("https://youtu.be/abc123?si=XYZ",
                                            "https://www.youtube.com/watch?v=abc123&t=30s",
                                            "http://m.youtube.com/watch?feature=share&v=abc123")}
        self.assertEqual(keys, {"youtube.com/watch?v=abc123"})
        self.assertEqual(parse_link("https://youtu.be/abc123?si=XYZ").url, "https://youtu.be/abc123")
        self.assertEqual(parse_link("https://music.youtube.com/watch?v=q").platform, "youtube")

    def test_instagram_and_tiktok_keep_no_parameters(self):
        link = parse_link("https://www.instagram.com/reel/C0ffee/?igsh=abc&utm_source=ig_web")
        self.assertEqual((link.url, link.key, link.platform),
                         ("https://www.instagram.com/reel/C0ffee/", "instagram.com/reel/C0ffee", "instagram"))
        self.assertEqual(parse_link("https://www.tiktok.com/@chef/video/1?_r=1&_t=2").key, "tiktok.com/@chef/video/1")

    def test_scheme_www_and_trailing_slash_do_not_matter(self):
        self.assertEqual(parse_link("http://example.com/a/").key, parse_link("https://www.example.com/a").key)
        self.assertEqual(parse_link("https://twitter.com/u/status/1?s=20").key, parse_link("https://x.com/u/status/1").key)

    def test_address_without_scheme_and_malformed_address(self):
        self.assertEqual(parse_link("example.org/pagina").url, "https://example.org/pagina")
        self.assertEqual(parse_link("https://example.com:porta/x"),
                         Link("https://example.com:porta/x", "https://example.com:porta/x", "web", None))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.now = 5000.0
        self.journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(self.journal.close)
        self.memory = Coppermind(self.journal.db, clock=lambda: self.now)

    def save(self, message_id, *drafts, sent_at=None):
        return self.memory.save(42, message_id, sent_at or day(2026, 11, 1), drafts)

    def classify(self, item_id, **values):
        """Ciò che farà il modello: tipo, titolo, argomenti, riassunto."""
        sets = ", ".join(f"{k} = ?" for k in values)
        self.journal.db.execute(f"UPDATE items SET {sets} WHERE id = ?", (*values.values(), item_id))


class Saving(Base):
    def test_a_note_keeps_the_words_and_needs_no_reading(self):
        [out] = self.save(10, Draft("note", note="riso carnaroli\nda comprare"))
        item = out.item
        self.assertEqual(out.status, "saved")
        self.assertEqual((item.chat_id, item.message_id, item.source, item.note, item.extraction, item.sent_at),
                         (42, 10, "note", "riso carnaroli\nda comprare", "complete", day(2026, 11, 1)))
        self.assertEqual(self.memory.count(), 1)

    def test_saving_again_creates_nothing_new(self):
        first = self.save(10, Draft("link", url="https://example.com/r?utm_medium=x", note="da provare"))
        again = self.save(10, Draft("link", url="https://example.com/r?utm_medium=x", note="da provare"))
        self.assertEqual([o.item.id for o in first], [o.item.id for o in again])
        self.assertEqual([o.status for o in again], ["saved"])
        self.assertEqual(self.memory.count(), 1)

    def test_a_link_gets_platform_site_and_waits_to_be_read(self):
        [out] = self.save(10, Draft("link", url="https://youtu.be/abc?si=t", note="per la cena"))
        item = out.item
        self.assertEqual((item.url, item.platform, item.site, item.note, item.extraction),
                         ("https://youtu.be/abc", "youtube", "youtu.be", "per la cena", "pending"))

    def test_the_same_link_from_another_message_stays_one_item_and_keeps_the_new_words(self):
        [first] = self.save(10, Draft("link", url="https://www.youtube.com/watch?v=abc"))
        for _ in range(2):  # due volte: le parole si aggiungono una volta sola
            [out] = self.save(11, Draft("link", url="https://youtu.be/abc", note="rifallo con meno sale"))
        self.assertEqual((out.status, out.item.id, out.item.message_id), ("already", first.item.id, 10))
        self.assertEqual(self.memory.get(first.item.id).note, "rifallo con meno sale")
        self.save(12, Draft("link", url="https://youtu.be/abc", note="e con più pepe"))
        self.assertEqual(self.memory.get(first.item.id).note, "rifallo con meno sale\ne con più pepe")
        self.assertEqual(self.memory.count(), 1)
        self.assertEqual(self.memory.of_message(42, 11), [])

    def test_a_link_repeated_in_the_message_counts_once(self):
        outs = self.save(10, Draft("link", url="https://example.com/a"), Draft("link", url="http://example.com/a/"),
                         Draft("link", url="https://example.com/b"))
        self.assertEqual([o.item.url for o in outs], ["https://example.com/a", "https://example.com/b"])

    def test_the_same_file_twice_is_one_item(self):
        media = {"file_id": "AAA", "file_unique_id": "U1", "file_name": "contratto.pdf"}
        [first] = self.save(10, Draft("document", title="contratto.pdf", media=media))
        [again] = self.save(11, Draft("document", title="contratto.pdf", media=dict(media, file_id="BBB")))
        self.assertEqual((again.status, again.item.id), ("already", first.item.id))
        self.assertEqual((first.item.title, first.item.media["file_name"], first.item.extraction),
                         ("contratto.pdf", "contratto.pdf", "pending"))

    def test_a_link_keeps_what_its_reading_found_when_the_words_change(self):
        [out] = self.save(10, Draft("link", url="https://example.com/r", note="buona"))
        self.memory.read_done(out.item.id, "complete", content="testo della pagina", title="Risotto",
                              kind="recipe", topics=("riso",), summary="Un risotto.")
        self.now += 60
        self.save(10, Draft("link", url="https://example.com/r", note="buonissima", kind="article", title="Altro"))
        item = self.memory.get(out.item.id)
        self.assertEqual((item.note, item.kind, item.title, item.topics, item.summary, item.content, item.extraction),
                         ("buonissima", "recipe", "Risotto", ["riso"], "Un risotto.", "testo della pagina", "complete"))
        self.assertEqual(item.saved_at, 5000.0)

    def test_a_document_keeps_its_file_name_as_title_until_read(self):
        [out] = self.save(10, Draft("document", title="contratto.pdf", media={"file_unique_id": "D"}))
        self.memory.read_done(out.item.id, "complete", title="Contratto d'affitto")
        self.save(10, Draft("document", title="contratto.pdf", media={"file_unique_id": "D"}))
        self.assertEqual(self.memory.get(out.item.id).title, "Contratto d'affitto")

    def test_a_note_description_follows_its_words(self):
        draft = Draft("note", note="riso e parmigiano", kind="note", title="Spesa", topics=("riso",), summary="Spesa.")
        [out] = self.save(10, draft)
        self.assertEqual((out.item.kind, out.item.title, out.item.topics), ("note", "Spesa", ["riso"]))
        self.save(10, Draft("note", note="riso e parmigiano"))  # stesse parole, senza descrizione: resta
        self.assertEqual(self.memory.get(out.item.id).title, "Spesa")
        self.save(10, Draft("note", note="riso, parmigiano e burro", kind="note", title="Spesa grande"))
        item = self.memory.get(out.item.id)
        self.assertEqual((item.title, item.topics, item.summary), ("Spesa grande", [], None))
        self.save(10, Draft("note", note="solo burro"))  # parole nuove senza descrizione: decade
        item = self.memory.get(out.item.id)
        self.assertEqual((item.kind, item.title, item.topics, item.summary), (None, None, [], None))

    def test_a_comment_sent_later_joins_the_note_and_belongs_to_its_message(self):
        [out] = self.save(10, Draft("link", url="https://example.com/r"))
        for _ in range(2):  # una volta sola, anche se ripetuto
            self.assertEqual(self.memory.comment(42, 11, 1, "da fare sabato", [out.item.id]), [out.item.id])
        self.memory.comment(42, 12, 2, "con le pere", [out.item.id])
        self.assertEqual(self.memory.get(out.item.id).note, "da fare sabato\ncon le pere")
        self.assertEqual(self.memory.search("pere").total, 1)
        self.memory.comment(42, 11, 1, "da fare domenica", [out.item.id])  # il messaggio 11, modificato
        self.assertEqual(self.memory.get(out.item.id).note, "da fare domenica\ncon le pere")
        self.memory.comment(42, 12, 2, None, [])  # il 12 non ne parla più
        self.assertEqual(self.memory.get(out.item.id).note, "da fare domenica")
        self.assertEqual(self.memory.comment(42, 13, 3, "nessuno", [999]), [])

    def test_the_messages_that_say_something_of_an_item(self):
        [first] = self.save(10, Draft("link", url="https://example.com/uno", note="il primo"), sent_at=100)
        [second] = self.save(11, Draft("link", url="https://example.com/due"), sent_at=101)  # portato senza parole
        [third] = self.save(12, Draft("link", url="https://example.com/tre"), sent_at=102)
        self.memory.comment(42, 14, 150, "di tutti e due", [first.item.id, second.item.id])
        self.memory.told(42, 13, 200, {second.item.id: ("Roma", None)})  # solo un luogo, detto dopo
        self.assertEqual(self.memory.speakers([first.item.id]), [(42, 10), (42, 14)])
        self.assertEqual(self.memory.speakers([second.item.id, first.item.id, second.item.id]),
                         [(42, 10), (42, 14), (42, 13)])  # dal più vecchio, ciascuno una volta
        self.assertEqual((self.memory.speakers([third.item.id]), self.memory.speakers([])), ([], []))

    def test_editing_a_message_keeps_the_words_of_the_others(self):
        [out] = self.save(10, Draft("link", url="https://example.com/c", note="originale"))
        self.memory.comment(42, 11, 1, "commento successivo", [out.item.id])
        self.save(10, Draft("link", url="https://example.com/c", note="originale corretto"))
        self.assertEqual(self.memory.get(out.item.id).note, "originale corretto\ncommento successivo")

    def test_a_link_in_two_messages_stays_while_one_still_brings_it(self):
        [first] = self.save(10, Draft("link", url="https://example.com/stesso"), sent_at=100)
        [second] = self.save(20, Draft("link", url="https://example.com/stesso", note="anche qui"), sent_at=200)
        self.assertEqual((first.item.id, first.status, second.status), (second.item.id, "saved", "already"))
        self.save(10)  # il primo messaggio, modificato, non lo porta più: passa al secondo
        item = self.memory.get(first.item.id)
        self.assertEqual((item.message_id, item.sent_at, item.note), (20, 200, "anche qui"))
        self.assertEqual([i.id for i in self.memory.of_message(42, 20)], [item.id])
        self.save(20)  # ora non lo porta nessuno
        self.assertIsNone(self.memory.get(item.id))
        self.assertEqual(self.journal.db.execute("SELECT COUNT(*) FROM mentions").fetchone()[0], 0)

    def test_a_message_forgotten_takes_away_what_it_brought_and_what_it_said(self):
        [link, note] = [o.item for o in self.save(10, Draft("link", url="https://example.com/sbagliato", note="per sbaglio"),
                                                 Draft("note", note="comprare il riso"))]
        [kept] = [o.item for o in self.save(5, Draft("link", url="https://example.com/giusto", note="da tenere"))]
        self.memory.comment(42, 10, day(2026, 11, 1), "un commento sbagliato", [kept.id])
        self.memory.set_meaning(link.id, "m", vector("sbagliato"), link.updated_at)
        self.assertEqual(self.memory.get(kept.id).note, "da tenere\nun commento sbagliato")
        self.now += 1
        gone, changed = self.memory.forget(42, 10)
        self.assertEqual((sorted(gone), changed), (sorted([link.id, note.id]), [kept.id]))
        self.assertIsNone(self.memory.get(link.id))
        self.assertIsNone(self.memory.get(note.id))
        self.assertEqual(self.memory.get(kept.id).note, "da tenere")
        self.assertEqual(self.memory.search("sbagliato").total, 0)
        self.assertEqual(self.memory.search("riso").total, 0)
        count = lambda table: self.journal.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        self.assertEqual((count("meanings"), count("mentions")), (0, 1))
        self.assertEqual(self.memory.forget(42, 10), ([], []))  # rifatto, nulla cambia

    def test_a_forgotten_message_leaves_no_trace_in_the_files(self):
        self.save(5, Draft("note", note="riso carnaroli da comprare"))
        self.save(10, Draft("note", note="parole qwxyzzy per sbaglio"))
        self.assertEqual(self.journal.db.execute("PRAGMA secure_delete").fetchone()[0], 1)
        self.memory.forget(42, 10)
        self.memory.scrub()
        files = sorted(self.dir.glob("coppermind.db*"))
        self.assertTrue(files)
        for path in files:
            self.assertNotIn(b"qwxyzzy", path.read_bytes(), path.name)
        self.assertEqual(self.memory.search("riso").total, 1)  # l'indice compattato funziona

    def test_a_forgotten_message_leaves_a_link_that_another_message_brings(self):
        [first] = [o.item for o in self.save(10, Draft("link", url="https://example.com/stesso", note="primo"),
                                             sent_at=100)]
        self.save(20, Draft("link", url="https://example.com/stesso", note="secondo"), sent_at=200)
        gone, changed = self.memory.forget(42, 10)
        item = self.memory.get(first.id)
        self.assertEqual((gone, changed), ([], [first.id]))
        self.assertEqual((item.message_id, item.sent_at, item.note), (20, 200, "secondo"))

    def test_numbers_are_never_reused_and_a_late_reading_does_not_land_elsewhere(self):
        [a] = [o.item for o in self.save(10, Draft("link", url="https://example.com/a"))]
        self.save(10)  # una modifica toglie il link A, mentre lo si legge
        [b] = [o.item for o in self.save(20, Draft("link", url="https://example.com/b"))]
        self.assertNotEqual(a.id, b.id)
        self.assertFalse(self.memory.read_done(a.id, "complete", content="contenuto di A", reading=a.reading))
        self.assertIsNone(self.memory.read_failed(a.id, "rotto", (1,), reading=a.reading))
        self.assertIsNone(self.memory.get(b.id).content)

    def test_a_reading_overtaken_by_a_full_reading_request_is_not_written(self):
        media = {"file_id": "f", "file_unique_id": "F", "file_name": "libro.pdf", "mime_type": "application/pdf"}
        self.save(10, Draft("document", media=media))
        picked = self.memory.to_read(["document"])
        self.assertTrue(self.memory.read_in_full(picked.id))  # chiesto mentre Claude descrive
        self.assertFalse(self.memory.read_done(picked.id, "partial", content="prime pagine", reading=picked.reading))
        again = self.memory.to_read(["document"])
        self.assertEqual((again.id, again.read_full, again.reading), (picked.id, True, picked.reading + 1))
        self.assertTrue(self.memory.read_done(again.id, "complete", content="tutto", reading=again.reading))

    def test_a_first_save_that_does_not_know_the_note_leaves_it(self):
        [note, link] = [o.item for o in self.save(10, Draft("note", note="da leggere"),
                                                   Draft("link", url="https://example.com/l"))]
        self.memory.comment(42, 11, 1, "bellissimo", [note.id])
        self.memory.save(42, 10, day(2026, 11, 1), [Draft("link", url="https://example.com/l")], notes=False)
        self.assertEqual(self.memory.get(note.id).note, "da leggere\nbellissimo")  # la nota resta, con il commento
        self.save(10, Draft("link", url="https://example.com/l"))  # dopo l'interpretazione: niente più nota
        self.assertIsNone(self.memory.get(note.id))

    def test_a_note_to_look_up_is_read_again_when_its_words_change(self):
        [note] = [o.item for o in self.save(10, Draft("note", note="Dune", look_up=True))]
        self.assertEqual((note.extraction, note.reading), ("pending", 0))
        self.save(10, Draft("note", note="Dune", look_up=True))  # le stesse parole: nulla cambia
        self.assertEqual(self.memory.get(note.id).reading, 0)
        self.save(10, Draft("note", note="Dune Messiah", look_up=True))
        self.assertEqual((self.memory.get(note.id).extraction, self.memory.get(note.id).reading), ("pending", 1))
        self.save(10, Draft("note", note="comprare il latte"))  # non nomina più opere: nulla da leggere
        self.assertEqual((self.memory.get(note.id).extraction, self.memory.get(note.id).reading), ("complete", 2))

    def test_an_edit_that_changes_the_link_replaces_the_item(self):
        [old] = self.save(10, Draft("link", url="https://example.com/vecchio"))
        [new] = self.save(10, Draft("link", url="https://example.com/nuovo"))
        self.assertIsNone(self.memory.get(old.item.id))
        self.assertEqual([i.url for i in self.memory.of_message(42, 10)], ["https://example.com/nuovo"])
        self.save(10, Draft("note", note="niente link, alla fine"))
        self.assertEqual([i.source for i in self.memory.of_message(42, 10)], ["note"])
        self.assertIsNone(self.memory.get(new.item.id))

    def test_saving_and_the_state_change_are_one_transaction(self):
        self.journal.record(7, update(1), "acquisition")
        with self.assertRaises(JournalError):
            with self.journal.transaction():
                self.save(10, Draft("note", note="da non perdere"))
                self.journal.advance(1, "received")  # uno stato che torna indietro: errore
        self.assertEqual(self.memory.count(), 0)  # niente salvato senza il cambio di stato
        with self.journal.transaction():
            self.save(10, Draft("note", note="da non perdere"))
            self.journal.advance(1, "saved")
        self.assertEqual((self.memory.count(), self.journal.get(1).state), (1, "saved"))

    def test_outcomes_read_without_writing(self):
        drafts = (Draft("link", url="https://example.com/a"),)
        self.assertEqual(self.memory.outcomes(42, 10, drafts), [])
        self.memory.save(42, 10, day(2026, 11, 1), drafts)
        self.now += 60
        [out] = self.memory.outcomes(42, 10, drafts)
        self.assertEqual((out.status, out.item.saved_at), ("saved", 5000.0))

    def test_unknown_source_is_refused(self):
        with self.assertRaises(ValueError):
            self.save(10, Draft("sticker"))
        self.assertEqual(self.memory.count(), 0)


class Retryable(Base):
    def test_only_readings_that_failed_for_a_passing_problem_are_to_retry(self):
        def link(n):
            return self.save(n, Draft("link", url=f"https://example.com/{n}"))[0].item
        down, gone, odd, fine = link(10), link(11), link(12), link(13)
        for _ in range(3):
            self.memory.read_failed(down.id, "HTTP 503", (1, 1))  # tentativi finiti: si può riprovare
        self.memory.read_failed(gone.id, "HTTP 410", (1, 1), final="unavailable")
        self.memory.read_failed(odd.id, "formato che non so leggere", (1, 1), final="failed")
        self.memory.read_done(fine.id, "complete")
        self.assertEqual(self.memory.readings(42), {"retry": 1, "gone": 1, "unread": 1})  # sparita una, illeggibile l'altra
        self.assertEqual([i.id for i in self.memory.to_retry(42)], [down.id])
        self.assertTrue(self.memory.get(down.id).retryable)
        self.assertEqual(self.memory.readings(7), {"retry": 0, "gone": 0, "unread": 0})  # un'altra chat
        self.memory.read_again(down.id, 42)
        self.assertFalse(self.memory.get(down.id).retryable)
        self.assertEqual(self.memory.to_retry(42), [])

    def test_only_links_that_are_gone_and_have_no_words_of_the_user_can_be_let_go(self):
        def link(n):
            return self.save(n, Draft("link", url=f"https://example.com/{n}"))[0].item
        gone, mine, closed, down, brought = link(10), link(11), link(12), link(13), link(-7)  # l'ultimo, importato
        photo = self.save(14, Draft("photo", media={"file_unique_id": "F"}))[0].item
        elsewhere = self.memory.save(7, 15, day(2026, 11, 1), [Draft("link", url="https://example.com/altrove")])[0].item
        for item in (gone, mine, brought, photo, elsewhere):
            self.memory.read_failed(item.id, "HTTP 410", (1, 1), final="unavailable")
        self.memory.read_failed(closed.id, "accesso negato (HTTP 403)", (1, 1), final="failed")  # c'è, non si legge
        for _ in range(3):
            self.memory.read_failed(down.id, "HTTP 503", (1, 1))
        self.memory.comment(42, 20, day(2026, 11, 2), "la torta di zia", [mine.id])
        self.assertEqual([i.id for i in self.memory.gone(42)], [gone.id, brought.id])  # non il file, né ciò che ha parole
        # il bilancio conta fra le sparite proprio quelle; il file e l'accesso negato fra ciò che non si legge
        self.assertEqual(self.memory.readings(42), {"retry": 1, "gone": 2, "unread": 2})
        # un ultimo controllo: tornano da leggere, e solo quelli spariti
        self.assertFalse(self.memory.read_again(gone.id, 42))            # non è una lettura fallita
        self.assertFalse(self.memory.read_again(down.id, 42, gone=True))  # non è sparito
        self.assertFalse(self.memory.read_again(gone.id, 7, gone=True))   # non da un'altra chat
        self.assertTrue(self.memory.read_again(gone.id, 42, gone=True))
        self.assertTrue(self.memory.read_again(brought.id, 42, gone=True))
        again = self.memory.get(gone.id)
        self.assertEqual((again.extraction, again.reading, again.read_error), ("pending", gone.reading + 1, None))
        self.memory.read_done(gone.id, "complete", title="Tornata")               # una risponde di nuovo
        self.memory.read_failed(brought.id, "HTTP 410", (1, 1), final="unavailable")  # l'altra no
        everything = [i.id for i in (gone, mine, closed, down, brought, photo, elsewhere)]
        self.assertEqual(self.memory.let_go(42, everything), [brought.id])  # solo ciò che è ancora sparito, di questa chat
        self.assertIsNone(self.memory.get(brought.id))
        self.assertEqual(self.journal.db.execute("SELECT COUNT(*) FROM mentions WHERE item_id = ?",
                                                 (brought.id,)).fetchone()[0], 0)
        self.assertEqual(self.memory.count(), 6)
        self.assertEqual(self.memory.let_go(42, everything), [])  # rifatto non cambia nulla

    def test_a_source_not_read_but_described_by_the_user_is_kept_not_to_retry_nor_lost(self):
        def link(n):
            return self.save(n, Draft("link", url=f"https://example.com/{n}"))[0].item
        blocked, gone = link(10), link(11)
        for _ in range(3):
            self.memory.read_failed(blocked.id, "HTTP 429", (1, 1))
        self.memory.read_failed(gone.id, "HTTP 410", (1, 1), final="unavailable")
        self.assertEqual(self.memory.readings(42), {"retry": 1, "gone": 1, "unread": 0})
        # Alla richiesta di due parole, l'utente risponde con il titolo dell'articolo.
        self.memory.comment(42, 20, day(2026, 11, 2), "Recensione di un e-reader tascabile", [blocked.id])
        self.memory.comment(42, 21, day(2026, 11, 2), "un vecchio articolo sul riso", [gone.id])
        self.assertEqual(self.memory.readings(42), {"retry": 0, "gone": 0, "unread": 0})
        self.assertEqual(self.memory.to_retry(42), [])
        self.assertTrue(self.memory.get(blocked.id).retryable)  # la lettura resta quella che è stata
        # Parole tolte (il messaggio modificato non ne parla più): torna da riprovare.
        self.memory.comment(42, 20, day(2026, 11, 2), "Recensione di un e-reader tascabile", [])
        self.assertEqual([i.id for i in self.memory.to_retry(42)], [blocked.id])
        # Il Riprova sotto l'avviso vale anche con le parole.
        self.memory.comment(42, 20, day(2026, 11, 2), "Recensione di un e-reader tascabile", [blocked.id])
        self.assertTrue(self.memory.read_again(blocked.id, 42))
        self.assertEqual(self.memory.get(blocked.id).extraction, "pending")


class ReadAgain(Base):
    def test_only_a_failed_reading_of_the_same_chat_comes_back(self):
        [item] = [o.item for o in self.save(10, Draft("link", url="https://example.com/giu"))]
        self.assertFalse(self.memory.read_again(item.id, 42))  # ancora da leggere: niente da riprovare
        self.memory.read_failed(item.id, "HTTP 503", (), final="failed")
        self.assertFalse(self.memory.read_again(item.id, 7))
        self.assertTrue(self.memory.read_again(item.id, 42))
        again = self.memory.get(item.id)
        self.assertEqual((again.extraction, again.read_error), ("pending", None))
        self.assertEqual(self.memory.to_read(["link"]).id, item.id)


class Reading(Base):
    def test_items_are_read_in_order_and_awaited_ones_first(self):
        a, b, c = (self.save(n, Draft("link", url=f"https://example.com/{n}"))[0].item for n in (10, 11, 12))
        self.save(13, Draft("voice", media={"file_unique_id": "V"}))
        self.assertEqual(self.memory.to_read(["link"]).id, a.id)
        self.assertEqual(self.memory.to_read(["link"], first=[c.id]).id, c.id)
        self.assertIsNone(self.memory.to_read([]))  # nulla si legge senza un lettore
        self.assertEqual(self.memory.to_read(["voice"]).source, "voice")

    def test_what_was_imported_is_read_after_what_comes_from_the_chat(self):
        old = self.save(-7, Draft("link", url="https://example.com/importato"))[0].item  # non è un messaggio della chat
        self.now += 60
        new = self.save(10, Draft("link", url="https://example.com/dalla-chat"))[0].item
        self.assertEqual((old.imported, new.imported), (True, False))
        self.assertEqual(self.memory.to_read(["link"]).id, new.id)  # anche se è arrivato dopo
        self.assertEqual(self.memory.to_read(["link"], first=[old.id]).id, old.id)  # una domanda lo aspetta: prima lui
        self.memory.read_done(new.id, "complete")
        self.assertEqual(self.memory.to_read(["link"]).id, old.id)

    def test_a_short_link_moves_to_its_true_address_unless_taken(self):
        short = self.save(10, Draft("link", url="https://share.google/abc"))[0].item
        other = self.save(11, Draft("link", url="https://example.com/altro"))[0].item
        self.assertTrue(self.memory.relink(short.id, "https://www.instagram.com/reel/R/?igsh=x"))
        item = self.memory.get(short.id)
        self.assertEqual((item.url, item.platform, item.site), ("https://www.instagram.com/reel/R/", "instagram",
                                                                "instagram.com"))
        self.assertEqual(self.save(12, Draft("link", url="https://instagram.com/reel/R"))[0].status, "already")
        self.assertFalse(self.memory.relink(short.id, "https://example.com/altro"))
        self.assertEqual(self.memory.get(short.id).platform, "instagram")
        self.assertEqual(self.memory.get(other.id).url, "https://example.com/altro")

    def test_a_failed_reading_waits_then_gives_up(self):
        [out] = self.save(10, Draft("link", url="https://example.com/r"))
        item_id = out.item.id
        self.assertEqual(self.memory.read_failed(item_id, "HTTP 503", (10, 60)), "pending")
        self.assertIsNone(self.memory.to_read(["link"]))
        self.assertEqual(self.memory.next_reading(["link"]), 5010.0)
        self.now = 5010.0
        self.assertEqual(self.memory.to_read(["link"]).id, item_id)
        self.assertEqual(self.memory.read_failed(item_id, "HTTP 503", (10, 60), min_delay=120), "pending")
        self.assertEqual(self.memory.next_reading(["link"]), 5130.0)  # l'attesa chiesta conta
        self.assertEqual(self.memory.read_failed(item_id, "HTTP 503", (10, 60)), "failed")
        item = self.memory.get(item_id)
        self.assertEqual((item.extraction, item.read_error), ("failed", "HTTP 503"))
        self.assertIsNone(self.memory.next_reading(["link"]))

    def test_a_vanished_source_is_final_at_once(self):
        [out] = self.save(10, Draft("link", url="https://example.com/r"))
        self.assertEqual(self.memory.read_failed(out.item.id, "HTTP 410", (10,), final="unavailable"), "unavailable")
        self.assertEqual(self.memory.get(out.item.id).extraction, "unavailable")

    def test_postponing_a_reading_uses_no_attempt(self):
        [out] = self.save(10, Draft("link", url="https://example.com/r"))
        self.memory.read_later(out.item.id, 60, "chiave rifiutata")
        self.assertEqual(self.memory.next_reading(["link"]), 5060.0)
        self.assertEqual(self.memory.read_failed(out.item.id, "x", (10,)), "pending")  # il primo tentativo

    def test_what_was_read_is_searchable(self):
        [out] = self.save(10, Draft("link", url="https://example.com/r"))
        self.memory.read_done(out.item.id, "partial", content="guanciale e pecorino", title="Carbonara",
                              kind="recipe", topics=("uova",))
        item = self.memory.get(out.item.id)
        self.assertEqual((item.extraction, item.title, item.kind, item.topics), ("partial", "Carbonara", "recipe", ["uova"]))
        self.assertEqual(self.memory.search("pecorino", kind="recipe").total, 1)
        with self.assertRaises(ValueError):
            self.memory.read_done(out.item.id, "pending")


V6_FTS = (
    "CREATE VIRTUAL TABLE items_fts USING fts5(title, authors, topics, summary, note, content, url,"
    " content='items', content_rowid='id', tokenize='unicode61 remove_diacritics 2')",
    "CREATE TRIGGER items_fts_insert AFTER INSERT ON items BEGIN"
    " INSERT INTO items_fts (rowid, title, authors, topics, summary, note, content, url)"
    " VALUES (new.id, new.title, new.authors, new.topics, new.summary, new.note, new.content, new.url); END",
    "CREATE TRIGGER items_fts_delete AFTER DELETE ON items BEGIN"
    " INSERT INTO items_fts (items_fts, rowid, title, authors, topics, summary, note, content, url)"
    " VALUES ('delete', old.id, old.title, old.authors, old.topics, old.summary, old.note, old.content, old.url); END",
    "CREATE TRIGGER items_fts_update AFTER UPDATE OF title, authors, topics, summary, note, content, url ON items"
    " BEGIN INSERT INTO items_fts (items_fts, rowid, title, authors, topics, summary, note, content, url)"
    " VALUES ('delete', old.id, old.title, old.authors, old.topics, old.summary, old.note, old.content, old.url);"
    " INSERT INTO items_fts (rowid, title, authors, topics, summary, note, content, url)"
    " VALUES (new.id, new.title, new.authors, new.topics, new.summary, new.note, new.content, new.url); END")


def as_version_7(db):
    """Riporta il catalogo com'era alla versione 7: senza luoghi e giorni per messaggio né i dati
    della foto a parte."""
    for statement in ("ALTER TABLE mentions DROP COLUMN place", "ALTER TABLE mentions DROP COLUMN day",
                      "ALTER TABLE items DROP COLUMN shot_latitude", "ALTER TABLE items DROP COLUMN shot_longitude",
                      "ALTER TABLE items DROP COLUMN shot_taken_at", "PRAGMA user_version = 7"):
        db.execute(statement)


def as_version_6(db):
    """Riporta il catalogo com'era alla versione 6: senza la provenienza dei luoghi, la loro coda
    per Nominatim, i risultati conservati e il luogo nell'indice del testo."""
    as_version_7(db)
    for statement in ("DROP TRIGGER places_todo_delete", "DROP TABLE places_todo", "DROP TABLE geocodes",
                      "DROP TRIGGER items_fts_insert", "DROP TRIGGER items_fts_delete", "DROP TRIGGER items_fts_update",
                      "DROP TABLE items_fts", "ALTER TABLE items DROP COLUMN place_source", *V6_FTS,
                      "INSERT INTO items_fts (items_fts) VALUES ('rebuild')", "PRAGMA user_version = 6"):
        db.execute(statement)


def as_version_5(db):
    """Riporta il catalogo com'era alla versione 5: numeri che si possono riusare, senza numero di
    lettura né mentions (le parole stanno solo nella nota)."""
    as_version_6(db)
    db.execute("DROP TRIGGER mentions_delete")
    db.execute("DROP TABLE mentions")
    db.execute("ALTER TABLE items DROP COLUMN reading")
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name = 'items'").fetchone()[0]
    db.execute(sql.replace("CREATE TABLE items", "CREATE TABLE items_v5", 1).replace(" AUTOINCREMENT", ""))
    db.execute(f"INSERT INTO items_v5 ({COLUMNS_5}) SELECT {COLUMNS_5} FROM items")
    db.execute("DROP TABLE items")
    db.execute("ALTER TABLE items_v5 RENAME TO items")
    for statement in _statements(SCHEMA):  # indici e trigger di allora (l'indice del testo è quello di prima)
        if not any(new in statement for new in ("mentions", "places_todo", "geocodes", "items_fts")):
            db.execute(statement)
    for statement in V6_FTS[1:]:
        db.execute(statement)
    db.execute("PRAGMA user_version = 5")


def as_version_4(db):
    """Riporta il catalogo com'era alla versione 4: senza le letture da riprovare."""
    as_version_5(db)
    db.execute("ALTER TABLE items DROP COLUMN retryable")
    db.execute("PRAGMA user_version = 4")


def as_version_3(db):
    """Riporta il catalogo com'era alla versione 3: senza i significati."""
    as_version_4(db)
    db.execute("DROP TRIGGER meanings_delete")
    db.execute("DROP TABLE meanings")
    db.execute("PRAGMA user_version = 3")


def as_version_2(db):
    """Riporta il catalogo com'era alla versione 2: senza autori né lettura completa, con l'indice di allora."""
    as_version_3(db)
    for name in ("items_fts_insert", "items_fts_delete", "items_fts_update"):
        db.execute(f"DROP TRIGGER {name}")
    db.execute("DROP TABLE items_fts")
    for column in ("authors", "read_full"):
        db.execute(f"ALTER TABLE items DROP COLUMN {column}")
    db.execute("CREATE VIRTUAL TABLE items_fts USING fts5(title, topics, summary, note, content, url,"
               " content='items', content_rowid='id', tokenize='unicode61 remove_diacritics 2')")
    db.execute("CREATE TRIGGER items_fts_insert AFTER INSERT ON items BEGIN"
               " INSERT INTO items_fts (rowid, title, topics, summary, note, content, url)"
               " VALUES (new.id, new.title, new.topics, new.summary, new.note, new.content, new.url); END")
    db.execute("CREATE TRIGGER items_fts_delete AFTER DELETE ON items BEGIN"
               " INSERT INTO items_fts (items_fts, rowid, title, topics, summary, note, content, url)"
               " VALUES ('delete', old.id, old.title, old.topics, old.summary, old.note, old.content, old.url); END")
    db.execute("CREATE TRIGGER items_fts_update AFTER UPDATE OF title, topics, summary, note, content, url"
               " ON items BEGIN"
               " INSERT INTO items_fts (items_fts, rowid, title, topics, summary, note, content, url)"
               " VALUES ('delete', old.id, old.title, old.topics, old.summary, old.note, old.content, old.url);"
               " INSERT INTO items_fts (rowid, title, topics, summary, note, content, url)"
               " VALUES (new.id, new.title, new.topics, new.summary, new.note, new.content, new.url); END")
    db.execute("INSERT INTO items_fts (items_fts) VALUES ('rebuild')")
    db.execute("PRAGMA user_version = 2")


class Versions(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def test_a_journal_from_before_coppermind_gets_the_catalogue(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        journal.record(7, update(1), "acquisition")
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 0)
        Coppermind(journal.db)
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertEqual(journal.get(1).state, "received")
        Coppermind(journal.db)  # una seconda apertura non cambia nulla

    def test_a_catalogue_of_version_1_learns_to_read(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        memory.save(42, 10, 1, [Draft("link", url="https://example.com/r", note="vecchio")])
        db = journal.db  # il catalogo com'era alla versione 1
        as_version_2(db)
        db.execute("DROP INDEX items_reading")
        for column in ("read_attempts", "next_read_at", "read_error"):
            db.execute(f"ALTER TABLE items DROP COLUMN {column}")
        db.execute("PRAGMA user_version = 1")
        memory = Coppermind(db, clock=lambda: 100.0)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 8)
        item = memory.to_read(["link"])
        self.assertEqual((item.note, item.extraction, item.read_error), ("vecchio", "pending", None))

    def test_a_catalogue_of_version_2_learns_about_authors(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        [old] = [o.item for o in memory.save(42, 10, 1, [Draft("document", media={"file_unique_id": "D"})])]
        memory.read_done(old.id, "partial", title="Il pozzo dell'ascensione")
        as_version_2(journal.db)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertEqual(memory.search("pozzo").total, 1)  # l'indice ricostruito trova ciò che c'era
        memory.read_done(old.id, "partial", authors=["Brandon Sanderson"])
        self.assertEqual([i.id for i in memory.search("sanderson").items], [old.id])
        self.assertEqual((memory.get(old.id).authors, memory.get(old.id).read_full), (["Brandon Sanderson"], False))

    def test_a_catalogue_of_version_3_learns_meanings(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        [note] = [o.item for o in memory.save(42, 10, 1, [Draft("note", note="riso")])]
        as_version_3(journal.db)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertEqual([i.id for i in memory.to_mean("modello")], [note.id])

    def test_a_catalogue_of_version_4_learns_which_readings_to_retry(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        [link] = [o.item for o in memory.save(42, 10, 1, [Draft("link", url="https://example.com/giu")])]
        memory.read_failed(link.id, "HTTP 503", (), final="failed")
        as_version_4(journal.db)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertEqual(memory.readings(42), {"retry": 0, "gone": 0, "unread": 1})  # di prima: non si sa, non si riprova

    def test_a_catalogue_of_version_5_learns_mentions_and_never_reuses_numbers(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        [a] = [o.item for o in memory.save(42, 10, 1, [Draft("link", url="https://example.com/a", note="da provare")])]
        [b] = [o.item for o in memory.save(42, 11, 2, [Draft("link", url="https://example.com/b")])]
        as_version_5(journal.db)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertEqual((memory.get(a.id).note, memory.get(b.id).reading), ("da provare", 0))
        memory.save(42, 11, 2, [])  # B sparisce
        [c] = [o.item for o in memory.save(42, 12, 3, [Draft("link", url="https://example.com/c")])]
        self.assertGreater(c.id, b.id)  # il suo numero non torna
        memory.save(42, 10, 1, [Draft("link", url="https://example.com/a", note="da provare sabato")])
        self.assertEqual(memory.get(a.id).note, "da provare sabato")  # la modifica sostituisce, non accumula
        self.assertEqual(memory.search("provare").total, 1)

    def test_a_catalogue_of_version_6_learns_places(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        [photo] = [o.item for o in memory.save(42, 10, 1, [Draft("photo", media={"file_unique_id": "P"})])]
        memory.read_done(photo.id, "complete", title="Il teatro greco")
        as_version_6(journal.db)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertEqual(memory.search("teatro").total, 1)  # l'indice rifatto trova ciò che c'era
        memory.told(42, 20, 2, {photo.id: ("Siracusa", None)})
        memory.place_found(memory.next_place(), "Siracusa, Sicilia, Italia", 37.07, 15.29)
        self.assertEqual([i.id for i in memory.search("sicilia").items], [photo.id])

    def test_a_catalogue_of_version_7_keeps_the_photo_data_apart(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        [photo] = [o.item for o in memory.save(42, 10, 1, [Draft("photo", media={"file_unique_id": "P"})])]
        memory.photo_place(photo.id, 37.0755, 15.2866, day(2026, 8, 12))
        as_version_7(journal.db)
        memory = Coppermind(journal.db, clock=lambda: 100.0)
        self.assertEqual(journal.db.execute("PRAGMA user_version").fetchone()[0], 8)
        memory.told(42, 20, 2, {photo.id: ("Roma", day(2026, 8, 13))})
        memory.told(42, 20, 2, {})  # le parole tolte: torna ciò che la foto diceva prima della migrazione
        item = memory.get(photo.id)
        self.assertEqual((item.latitude, item.place_source, item.taken_at), (37.0755, "photo", day(2026, 8, 12)))

    def test_a_database_from_a_newer_version_is_refused(self):
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        journal.db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(CoppermindError, "versione 99"):
            Coppermind(journal.db)


class Places(Base):
    def photo(self, message_id=10, unique="P"):
        [out] = self.save(message_id, Draft("photo", media={"file_unique_id": unique}))
        return out.item

    def say(self, item_id, place, when=None, message_id=20):
        """L'utente dice dove (e quando) è stata scattata, con il messaggio message_id."""
        return self.memory.told(42, message_id, day(2026, 11, 2) + message_id, {item_id: (place, when)})

    def test_the_photo_gives_the_spot_and_nominatim_its_name(self):
        photo = self.photo()
        self.assertTrue(self.memory.photo_place(photo.id, 37.0755, 15.2866, day(2026, 8, 12)))
        item = self.memory.get(photo.id)
        self.assertEqual((item.latitude, item.longitude, item.taken_at, item.place_source, item.place),
                         (37.0755, 15.2866, day(2026, 8, 12), "photo", None))
        job = self.memory.next_place()
        self.assertEqual((job.source, job.query, job.latitude), ("photo", None, 37.0755))
        self.assertTrue(self.memory.place_found(job, "Ortigia, Siracusa, Sicilia, Italia", 37.06, 15.29))
        item = self.memory.get(photo.id)
        self.assertEqual((item.place, item.latitude), ("Ortigia, Siracusa, Sicilia, Italia", 37.0755))  # la posizione esatta resta
        self.assertIsNone(self.memory.next_place())

    def test_the_words_of_the_user_win_over_the_photo(self):
        photo = self.photo()
        self.memory.photo_place(photo.id, 37.0755, 15.2866, day(2026, 8, 12))
        self.say(photo.id, "Taormina", day(2026, 8, 13))
        job = self.memory.next_place()
        self.assertEqual((job.source, job.query), ("words", "Taormina"))  # sostituisce il nome da cercare per la foto
        self.memory.place_found(job, "Taormina, Sicilia, Italia", 37.85, 15.29)
        self.assertFalse(self.memory.photo_place(photo.id, 37.0755, 15.2866, day(2026, 8, 12)))  # riletta: nulla cambia
        item = self.memory.get(photo.id)
        self.assertEqual((item.place, item.latitude, item.taken_at, item.place_source),
                         ("Taormina, Sicilia, Italia", 37.85, day(2026, 8, 13), "words"))
        other = self.photo(11, "Q")  # le parole prima della lettura: le coordinate della foto non contano
        self.say(other.id, "Noto", message_id=21)
        self.memory.photo_place(other.id, 37.0755, 15.2866, day(2026, 8, 12))
        self.assertEqual((self.memory.get(other.id).latitude, self.memory.get(other.id).taken_at),
                         (None, day(2026, 8, 12)))  # la data della foto sì: non se ne sapeva un'altra

    def test_words_taken_back_by_an_edit_give_place_and_day_back_to_the_photo(self):
        photo = self.photo()
        self.memory.photo_place(photo.id, 37.0755, 15.2866, day(2026, 8, 12))
        self.memory.place_found(self.memory.next_place(), "Ortigia, Siracusa, Sicilia, Italia")
        self.assertEqual(self.say(photo.id, "Roma", day(2026, 8, 13)), [photo.id])
        self.memory.place_found(self.memory.next_place(), "Roma, Lazio, Italia", 41.89, 12.49)
        self.assertEqual(self.memory.search("roma").total, 1)
        # Il messaggio modificato non dice più dove né quando: tornano i dati della foto.
        self.assertEqual(self.memory.told(42, 20, day(2026, 11, 2) + 20, {}), [photo.id])
        item = self.memory.get(photo.id)
        self.assertEqual((item.place, item.latitude, item.longitude, item.place_source, item.taken_at),
                         (None, 37.0755, 15.2866, "photo", day(2026, 8, 12)))
        self.assertEqual(self.memory.search("roma").total, 0)
        job = self.memory.next_place()  # il nome del posto della foto, di nuovo
        self.assertEqual((job.source, job.latitude), ("photo", 37.0755))
        self.assertEqual(self.journal.db.execute("SELECT COUNT(*) FROM mentions WHERE message_id = 20").fetchone()[0], 0)

    def test_without_photo_data_words_taken_back_leave_no_place(self):
        photo = self.photo()
        self.say(photo.id, "Roma")
        self.memory.place_found(self.memory.next_place(), "Roma, Lazio, Italia", 41.89, 12.49)
        self.memory.told(42, 20, day(2026, 11, 2) + 20, {})
        item = self.memory.get(photo.id)
        self.assertEqual((item.place, item.latitude, item.place_source), (None, None, None))
        self.assertIsNone(self.memory.next_place())
        self.say(photo.id, "Noto", message_id=21)  # e una domanda a Nominatim tolta prima della risposta
        self.memory.told(42, 21, day(2026, 11, 2) + 21, {})
        self.assertIsNone(self.memory.next_place())

    def test_when_the_latest_words_go_the_older_ones_count_again(self):
        photo = self.photo()
        self.say(photo.id, "Siracusa", day(2026, 8, 12))
        self.memory.place_found(self.memory.next_place(), "Siracusa, Sicilia, Italia", 37.07, 15.29)
        self.say(photo.id, "Catania", day(2026, 8, 13), message_id=21)
        self.assertEqual(self.memory.next_place().query, "Catania")
        self.assertEqual(self.memory.get(photo.id).taken_at, day(2026, 8, 13))
        self.memory.told(42, 21, day(2026, 11, 2) + 21, {})  # il secondo messaggio si corregge
        self.assertEqual(self.memory.next_place().query, "Siracusa")
        self.assertEqual(self.memory.get(photo.id).taken_at, day(2026, 8, 12))
        self.assertEqual(self.say(photo.id, "Siracusa", day(2026, 8, 12)), [])  # le stesse parole: nulla cambia

    def test_a_forgotten_message_gives_place_and_day_back_to_the_photo(self):
        photo = self.photo()
        self.memory.photo_place(photo.id, 37.0755, 15.2866, day(2026, 8, 12))
        self.memory.place_found(self.memory.next_place(), "Ortigia, Siracusa, Sicilia, Italia")
        self.say(photo.id, "Roma", day(2026, 8, 13))
        self.memory.comment(42, 20, day(2026, 11, 2) + 20, "scattata a Roma", [photo.id])
        self.assertEqual(self.memory.forget(42, 20), ([], [photo.id]))
        item = self.memory.get(photo.id)
        self.assertEqual((item.latitude, item.place_source, item.taken_at, item.note),
                         (37.0755, "photo", day(2026, 8, 12), None))
        self.assertEqual(self.memory.next_place().source, "photo")

    def test_a_forgotten_message_takes_away_what_nominatim_said_of_its_places(self):
        a, b = self.photo(10, "A"), self.photo(11, "B")
        self.memory.photo_place(a.id, 37.0755, 15.2866, None)
        self.say(a.id, "Siracusa", message_id=20)
        self.say(b.id, "Noto", message_id=21)
        self.say(a.id, " noto ", message_id=22)
        keys = [search_key("Siracusa", "it"), search_key("Noto", "it"), search_key("Noto", "en"),
                reverse_key(37.0755, 15.2866, "it"), search_key("Roma", "it")]
        for key in keys:
            self.memory.keep_geocode(key, {"name": key})
        kept = lambda: [k for k in keys if self.memory.geocode(k)[0]]
        self.memory.forget(42, 20)
        self.assertEqual(kept(), keys[1:])        # Siracusa non la dice più nessuno
        self.memory.forget(42, 22)
        self.assertEqual(kept(), keys[1:])        # Noto la dice ancora il messaggio 21
        self.memory.forget(42, 10)
        self.assertEqual(kept(), keys[1:3] + keys[4:])  # la foto non c'è più, né il nome del suo punto
        self.memory.forget(42, 21)
        self.assertEqual(kept(), keys[4:])        # Roma non era di questi messaggi

    def test_a_comment_rewritten_keeps_place_until_its_words_are_read_again(self):
        photo = self.photo()
        self.memory.comment(42, 30, day(2026, 11, 3), "scattata a Roma", [photo.id])
        self.memory.told(42, 30, day(2026, 11, 3), {photo.id: ("Roma", None)})
        self.memory.comment(42, 30, day(2026, 11, 3), None, [])  # modificato: non parla più della foto
        self.assertEqual(self.memory.get(photo.id).note, None)
        self.assertEqual(self.memory.next_place().query, "Roma")  # ciò che diceva del luogo lo decide told
        self.memory.told(42, 30, day(2026, 11, 3), {})
        self.assertIsNone(self.memory.next_place())
        self.assertEqual(self.journal.db.execute("SELECT COUNT(*) FROM mentions WHERE message_id = 30").fetchone()[0], 0)

    def test_an_answer_overtaken_by_new_words_is_not_written(self):
        photo = self.photo()
        self.say(photo.id, "Siracusa")
        old = self.memory.next_place()
        self.say(photo.id, "Catania", message_id=21)  # l'utente si corregge mentre si chiede
        self.assertFalse(self.memory.place_found(old, "Siracusa, Sicilia, Italia", 37.07, 15.29))
        self.assertIsNone(self.memory.get(photo.id).place)
        self.assertEqual(self.memory.next_place().query, "Catania")

    def test_an_unknown_place_stays_as_said_and_a_silent_nominatim_is_asked_again(self):
        photo = self.photo()
        self.say(photo.id, "la casa della nonna")
        job = self.memory.next_place()
        self.assertFalse(self.memory.place_failed(job, (30,)))
        self.assertIsNone(self.memory.next_place())  # fra 30 secondi
        self.now += 30
        job = self.memory.next_place()
        self.assertEqual(job.attempts, 1)
        self.assertTrue(self.memory.place_failed(job, (30,)))  # finite le attese: resta com'è stato detto
        item = self.memory.get(photo.id)
        self.assertEqual((item.place, item.latitude, item.place_source), ("la casa della nonna", None, "words"))
        self.assertEqual(self.memory.search("nonna").total, 1)

    def test_places_are_found_by_words_by_day_and_by_distance(self):
        siracusa, catania, milano = self.photo(10, "S"), self.photo(11, "C"), self.photo(12, "M")
        for n, (item, name, lat, lon) in enumerate(((siracusa, "Siracusa, Sicilia, Italia", 37.0755, 15.2866),
                                                    (catania, "Catania, Sicilia, Italia", 37.5079, 15.0830),
                                                    (milano, "Milano, Lombardia, Italia", 45.4642, 9.1900))):
            self.say(item.id, name.split(",")[0], message_id=20 + n)
            self.memory.place_found(self.memory.next_place(), name, lat, lon)
        self.say(siracusa.id, None, day(2026, 8, 12), message_id=30)  # scattata ad agosto, mandata a novembre
        self.assertEqual({i.id for i in self.memory.search("sicilia").items}, {siracusa.id, catania.id})
        august = self.memory.search(since=day(2026, 8, 12), until=day(2026, 8, 13))
        self.assertEqual([i.id for i in august.items], [siracusa.id])
        near = self.memory.near(37.5079, 15.0830, 60)  # Catania, 60 km
        self.assertEqual([(i.id, round(km)) for i, km in near], [(catania.id, 0), (siracusa.id, 51)])

    def test_nominatim_answers_are_kept(self):
        self.assertEqual(self.memory.geocode("search:it:siracusa"), (False, None))
        self.memory.keep_geocode("search:it:siracusa", {"name": "Siracusa, Sicilia, Italia", "latitude": 37.07})
        self.memory.keep_geocode("search:it:atlantide", None)
        self.assertEqual(self.memory.geocode("search:it:siracusa"),
                         (True, {"name": "Siracusa, Sicilia, Italia", "latitude": 37.07}))
        self.assertEqual(self.memory.geocode("search:it:atlantide"), (True, None))


class Documents(Base):
    def test_a_document_is_read_in_full_only_once_asked(self):
        [doc] = [o.item for o in self.save(10, Draft("document", media={"file_unique_id": "D"}))]
        [link] = [o.item for o in self.save(11, Draft("link", url="https://example.com/x"))]
        self.memory.read_failed(doc.id, "rete", (1,))
        self.memory.read_done(doc.id, "partial", content="prime pagine", title="Il pozzo", authors=["Sanderson"])
        self.assertTrue(self.memory.read_in_full(doc.id))
        again = self.memory.get(doc.id)
        self.assertEqual((again.extraction, again.read_full, again.title, again.authors, again.read_error),
                         ("pending", True, "Il pozzo", ["Sanderson"], None))  # ciò che si sapeva resta
        self.assertEqual(self.memory.to_read(["document"]).id, doc.id)
        self.memory.read_done(doc.id, "complete", content="tutto il libro")
        self.assertTrue(self.memory.read_in_full(doc.id))  # già letto tutto: nulla cambia
        self.assertEqual(self.memory.get(doc.id).extraction, "complete")
        self.assertFalse(self.memory.read_in_full(link.id))
        self.assertFalse(self.memory.read_in_full(999))

    def test_passages_find_where_a_long_text_speaks_of_something(self):
        [doc] = [o.item for o in self.save(10, Draft("document", media={"file_unique_id": "D"}))]
        paragraphs = [f"Paragrafo {i}: " + "parole qualunque " * 40 for i in range(20)]
        paragraphs[3] += "Il Lord Reggente governa l'Impero Finale."
        paragraphs[15] += "Vin scopre l'atium e il Lord Reggente cade; l'impero trema."
        self.memory.read_done(doc.id, "complete", content="\n".join(paragraphs))
        found = self.memory.passages(doc.id, "lord reggente, impèro!")
        self.assertEqual(len(found), 2)
        self.assertLess(found[0][0], found[1][0])  # nell'ordine del testo
        self.assertIn("Impero Finale", found[0][1])
        self.assertIn("atium", self.memory.passages(doc.id, "atium", limit=1)[0][1])
        self.assertTrue(all(len(text) <= 1500 for _, text in self.memory.passages(doc.id, "parole")))
        self.assertEqual(self.memory.passages(doc.id, "di"), [])  # parole troppo corte
        self.assertEqual(self.memory.passages(999, "lord"), [])


class Meanings(Base):
    def test_items_are_meant_once_read_and_again_when_they_change(self):
        [link] = [o.item for o in self.save(10, Draft("link", url="https://example.com/torta"))]
        [note] = [o.item for o in self.save(11, Draft("note", note="comprare il riso"))]
        self.assertEqual([i.id for i in self.memory.to_mean("m")], [note.id])  # il link aspetta la lettura
        self.memory.read_done(link.id, "complete", title="Torta di mele")
        for item in self.memory.to_mean("m"):
            self.memory.set_meaning(item.id, "m", vector(item.title or item.note), item.updated_at)
        self.assertEqual(self.memory.to_mean("m"), [])
        self.assertEqual(len(self.memory.to_mean("altro-modello")), 2)  # un altro modello ricomincia
        self.now += 10
        self.memory.comment(42, 99, 1, "per domenica", [link.id])
        self.assertEqual([i.id for i in self.memory.to_mean("m")], [link.id])
        self.memory.set_meaning(999, "m", vector("niente"), 0)  # un elemento che non c'è: nulla
        self.assertEqual(self.journal.db.execute("SELECT COUNT(*) FROM meanings").fetchone()[0], 2)
        self.save(11)  # la nota sparisce, e il suo significato con lei
        self.assertEqual(self.journal.db.execute("SELECT COUNT(*) FROM meanings").fetchone()[0], 1)

    def test_the_closest_items_come_first_within_the_filters(self):
        texts = {"torta di mele della nonna": "recipe", "torta salata di verdure": "recipe",
                 "contratto di affitto": "document"}
        for n, (text, kind) in enumerate(texts.items()):
            [item] = [o.item for o in self.save(20 + n, Draft("note", note=text))]
            self.classify(item.id, kind=kind)
            self.memory.set_meaning(item.id, "m", vector(text), self.memory.get(item.id).updated_at)
        found = self.memory.by_meaning(vector("una torta di mele"), "m")
        self.assertEqual([i.note for i, _ in found][:2], ["torta di mele della nonna", "torta salata di verdure"])
        self.assertGreater(found[0][1], found[1][1])
        self.assertEqual([i.note for i, _ in self.memory.by_meaning(vector("torta"), "m", kind="document")],
                         ["contratto di affitto"])
        self.assertEqual(len(self.memory.by_meaning(vector("torta"), "m", limit=1)), 1)
        self.assertEqual(self.memory.by_meaning(vector("torta"), "altro-modello"), [])


class Search(Base):
    def setUp(self):
        super().setUp()
        self.ids = {}
        for name, mid, sent, draft, kind in (
            ("risotto", 1, day(2026, 10, 1), Draft("link", url="https://youtu.be/r1", note="risotto alla zucca"), "ricetta"),
            ("carbonara", 2, day(2026, 10, 10),
             Draft("link", url="https://www.giallozafferano.it/ricette/carbonara.html", note="carbonara perfetta"),
             "ricetta"),
            ("schiena", 3, day(2026, 11, 1),
             Draft("link", url="https://www.instagram.com/reel/X1/", note="esercizi per la schiena"), "video"),
            ("perche", 4, day(2026, 11, 2), Draft("note", note="Perché il riso carnaroli tiene la cottura"), "nota"),
            ("scilla", 5, day(2026, 11, 3), Draft("photo", note="tramonto a Scilla", media={"file_unique_id": "P5"}), "foto"),
        ):
            [out] = self.save(mid, draft, sent_at=sent)
            self.classify(out.item.id, kind=kind)
            self.ids[name] = out.item.id

    def names(self, results):
        by_id = {v: k for k, v in self.ids.items()}
        return [by_id[i.id] for i in results.items]

    def test_filters_give_complete_lists_newest_first(self):
        found = self.memory.search(kind="ricetta")
        self.assertEqual((self.names(found), found.total), (["carbonara", "risotto"], 2))
        self.assertEqual(self.names(self.memory.search(kind="ricetta", platform="youtube")), ["risotto"])
        self.assertEqual(self.names(self.memory.search(source=("photo", "note"))), ["scilla", "perche"])
        self.assertEqual(self.names(self.memory.search(since=day(2026, 10, 10), until=day(2026, 11, 2))),
                         ["schiena", "carbonara"])
        self.assertEqual(self.memory.search(kind="articolo").total, 0)

    def test_site_also_matches_its_subdomains_but_only_whole_names(self):
        for site in ("giallozafferano.it", "www.giallozafferano.it", "GialloZafferano.it"):
            self.assertEqual(self.names(self.memory.search(site=site)), ["carbonara"], site)
        self.assertEqual(self.memory.search(site="zafferano.it").total, 0)
        self.assertEqual(self.names(self.memory.search(site="youtu.be")), ["risotto"])

    def test_text_ignores_accents_and_case_and_matches_word_beginnings(self):
        for text in ("perche", "PERCHÉ", "carnar"):
            self.assertEqual(self.names(self.memory.search(text)), ["perche"], text)
        self.assertEqual(self.names(self.memory.search("risott")), ["risotto"])
        self.assertEqual(self.names(self.memory.search("giallozafferano")), ["carbonara"])  # anche l'indirizzo

    def test_all_words_or_any_word(self):
        self.assertEqual(self.memory.search("risotto carbonara").total, 0)
        self.assertEqual(sorted(self.names(self.memory.search("risotto carbonara", words="any"))),
                         ["carbonara", "risotto"])
        with self.assertRaises(ValueError):
            self.memory.search("riso", words="qualcuna")

    def test_text_and_filters_together(self):
        self.assertEqual(sorted(self.names(self.memory.search("riso"))), ["perche", "risotto"])
        self.assertEqual(self.names(self.memory.search("riso", kind="ricetta")), ["risotto"])

    def test_total_counts_beyond_the_limit(self):
        found = self.memory.search(kind="ricetta", limit=1)
        self.assertEqual((self.names(found), found.total), (["carbonara"], 2))
        self.assertEqual(self.names(self.memory.search(kind="ricetta", limit=1, offset=1)), ["risotto"])
        self.assertEqual(self.memory.search(limit=None).total, 5)
        self.assertEqual(len(self.memory.search(limit=None).items), 5)

    def test_query_syntax_in_the_text_is_just_text(self):
        self.assertEqual(self.memory.search("?!").total, 0)
        self.assertEqual(self.names(self.memory.search('zucca" OR * NEAR(')), [])
        self.assertEqual(self.names(self.memory.search('"zucca"')), ["risotto"])

    def test_the_text_index_follows_edits_and_deletions(self):
        self.save(4, Draft("note", note="Il riso venere va sciacquato"), sent_at=day(2026, 11, 2))
        self.assertEqual(self.memory.search("carnaroli").total, 0)
        self.assertEqual(self.names(self.memory.search("venere")), ["perche"])
        self.save(1, Draft("link", url="https://youtu.be/r2"), sent_at=day(2026, 10, 1))  # il link cambia
        self.assertEqual(self.memory.search("zucca").total, 0)


if __name__ == "__main__":
    unittest.main()
