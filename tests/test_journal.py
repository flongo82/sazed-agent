"""Registro locale: idempotenza, durabilità, stati che solo avanzano, tentativi."""

import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from sazed_agent.journal import Journal, JournalError

ROOT = Path(__file__).resolve().parent.parent
DELAYS = (5, 30, 120)


def update(update_id, text="ciao", chat=42):
    return {"update_id": update_id,
            "message": {"message_id": update_id + 1, "chat": {"id": chat, "type": "private"},
                        "from": {"id": chat, "first_name": "Ada"}, "text": text}}


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = self.dir / "data" / "coppermind.db"
        self.clock = Clock()
        self.journal = Journal(self.path, clock=self.clock)
        self.addCleanup(self.journal.close)

    def test_record_is_idempotent_on_update_id(self):
        self.assertTrue(self.journal.record(7, update(100), "acquisition"))
        self.assertFalse(self.journal.record(8, update(100, "altro"), "acquisition"))
        entry = self.journal.get(100)
        self.assertEqual((entry.queue_id, entry.state, entry.chat_id, entry.message_id),
                         (7, "received", 42, 101))
        self.assertEqual(entry.update["message"]["text"], "ciao")

    def test_durability_settings(self):
        self.assertEqual(self.journal.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.journal.db.execute("PRAGMA synchronous").fetchone()[0], 2)  # FULL

    def test_record_survives_a_crash_right_after_returning(self):
        # Un processo registra e muore subito, senza chiudere il database: l'elemento c'è.
        code = textwrap.dedent(f"""
            import os, sys
            sys.path.insert(0, {str(ROOT)!r})
            from sazed_agent.journal import Journal
            j = Journal({str(self.path)!r})
            j.record(1, {update(200)!r}, "acquisition")
            os._exit(9)
        """)
        result = subprocess.run([sys.executable, "-c", code])
        self.assertEqual(result.returncode, 9)
        journal = Journal(self.path)
        self.addCleanup(journal.close)
        self.assertEqual(journal.get(200).state, "received")

    def test_a_reply_of_sazed_leads_back_to_the_message_it_answered(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.set_reply(1, 777, "di questo non so di che cosa parla")
        entry = self.journal.of_reply(update(1)["message"]["chat"]["id"], 777)
        self.assertEqual((entry.update_id, entry.reply_text), (1, "di questo non so di che cosa parla"))
        self.assertIsNone(self.journal.of_reply(update(1)["message"]["chat"]["id"], 778))

    def test_the_balance_counts_each_message_once_and_no_commands(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.record(2, update(2), "acquisition")
        self.journal.record(3, update(3), "commands")  # /stato o un tocco: non è un messaggio da contare
        self.journal.advance(1, "done")
        self.journal.fail(2, "rotto")
        edited = {"update_id": 4, "edited_message": dict(update(2)["message"], text="corretto")}
        self.journal.record(4, edited, "acquisition")  # la modifica del messaggio 2: conta la sua ultima versione
        counts = self.journal.balance(42)
        self.assertEqual((sum(counts.values()), counts["done"], counts["received"], counts["failed"]), (2, 1, 1, 0))
        self.assertEqual(self.journal.set_aside(42), [])
        self.journal.fail(4, "rotto anche lui")
        self.assertEqual([e.update_id for e in self.journal.set_aside(42)], [4])
        self.assertEqual(self.journal.balance(7)["failed"], 0)  # un'altra chat

    def test_a_message_set_aside_can_be_reopened_from_its_own_chat_only(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.fail(1, "rotto")
        self.assertFalse(self.journal.reopen(1, 7))  # un'altra chat
        self.assertTrue(self.journal.reopen(1, 42))
        entry = self.journal.get(1)
        self.assertEqual((entry.state, entry.attempts, entry.last_error), ("received", 0, None))
        self.assertFalse(self.journal.reopen(1, 42))  # già riaperto: un secondo tocco non fa nulla
        self.assertFalse(self.journal.reopen(99, 42))

    def test_states_only_move_forward(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.advance(1, "read")
        self.journal.advance(1, "answered", reply_message_id=55)
        with self.assertRaisesRegex(JournalError, "da answered non si va a read"):
            self.journal.advance(1, "read")
        self.journal.advance(1, "done")
        with self.assertRaises(JournalError):
            self.journal.advance(1, "done")
        self.assertEqual(self.journal.get(1).reply_message_id, 55)

    def test_reply_id_recorded_as_soon_as_known(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.set_reply(1, 77)
        self.assertEqual((self.journal.get(1).state, self.journal.get(1).reply_message_id), ("received", 77))

    def test_retries_with_growing_delays_then_failure(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.advance(1, "read")
        for attempt, delay in enumerate(DELAYS, start=1):
            self.assertEqual(self.journal.retry_later(1, f"errore {attempt}", DELAYS), "read")
            entry = self.journal.get(1)
            self.assertEqual((entry.attempts, entry.next_attempt_at), (attempt, self.clock.now + delay))
            self.assertEqual(self.journal.due("acquisition"), [])  # non ancora
            self.clock.now += delay
            self.assertEqual([e.update_id for e in self.journal.due("acquisition")], [1])
        self.assertEqual(self.journal.retry_later(1, "ultimo", DELAYS), "failed")
        self.assertEqual(self.journal.get(1).last_error, "ultimo")
        self.assertEqual(self.journal.due("acquisition"), [])

    def test_permanent_failure_skips_the_retries(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.fail(1, "messaggio cancellato")
        self.assertEqual(self.journal.get(1).state, "failed")
        with self.assertRaises(JournalError):
            self.journal.retry_later(1, "ancora", DELAYS)

    def test_a_failing_item_does_not_block_the_others(self):
        for i in (1, 2, 3):
            self.journal.record(i, update(i), "acquisition")
        self.journal.retry_later(1, "difettoso", DELAYS)
        self.assertEqual([e.update_id for e in self.journal.due("acquisition", limit=5)], [2, 3])

    def test_lanes_are_separate_and_ordered_by_arrival(self):
        self.journal.record(1, update(1), "acquisition")
        self.clock.now += 1
        self.journal.record(2, update(2, "/stato"), "commands")
        self.clock.now += 1
        self.journal.record(3, update(3), "acquisition")
        self.assertEqual([e.update_id for e in self.journal.due("acquisition", 5)], [1, 3])
        self.assertEqual([e.update_id for e in self.journal.due("commands", 5)], [2])
        with self.assertRaises(JournalError):
            self.journal.record(4, update(4), "altro")

    def test_counts_per_state(self):
        for i in (1, 2, 3):
            self.journal.record(i, update(i), "acquisition")
        self.journal.advance(2, "done")
        self.journal.fail(3, "x")
        counts = self.journal.counts()
        self.assertEqual((counts["received"], counts["done"], counts["failed"], counts["read"]), (1, 1, 1, 0))

    def test_nested_transactions_belong_to_the_outer_one(self):
        self.journal.record(1, update(1), "acquisition")
        with self.assertRaises(JournalError):
            with self.journal.transaction():
                self.journal.advance(1, "read")     # dentro: non ancora confermato
                self.journal.advance(1, "received")  # all'indietro: errore, si annulla tutto
        self.assertEqual(self.journal.get(1).state, "received")
        with self.journal.transaction():
            self.journal.advance(1, "read")
        self.assertEqual(self.journal.get(1).state, "read")
        self.assertFalse(self.journal.db.in_transaction)

    def test_an_entry_held_waits_without_an_attempt_or_an_error(self):
        self.journal.record(1, update(1, "/bilancio"), "commands")
        self.journal.record(2, update(2, "/stato"), "commands")
        self.journal.hold(1, 30)
        self.assertEqual([e.update_id for e in self.journal.due("commands", limit=None)], [2])  # il secondo non aspetta
        held = self.journal.get(1)
        self.assertEqual((held.state, held.attempts, held.last_error), ("received", 0, None))
        self.assertEqual(self.journal.next_attempt("commands"), self.clock.now)  # il secondo è da fare adesso
        self.clock.now += 30
        self.assertEqual([e.update_id for e in self.journal.due("commands", limit=None)], [1, 2])
        self.journal.advance(1, "done")
        self.journal.hold(1, 30)  # uno finito non torna in attesa
        self.assertEqual(self.journal.get(1).state, "done")

    def test_the_chats_are_those_that_sent_something_to_keep(self):
        self.assertEqual(self.journal.chats(), [])
        self.journal.record(1, update(1, chat=42), "acquisition")
        self.journal.record(2, update(2, chat=42), "acquisition")
        self.journal.record(3, update(3, "/stato", chat=7), "commands")  # un comando non è qualcosa da custodire
        self.assertEqual(self.journal.chats(), [42])
        self.journal.record(4, update(4, chat=9), "acquisition")
        self.assertEqual(self.journal.chats(), [9, 42])

    def test_the_thread_is_the_recent_messages_of_the_chat_closest_first(self):
        for n, (chat, at) in enumerate([(42, 100.0), (42, 900.0), (7, 950.0), (42, 990.0), (42, 1000.0)], 1):
            self.clock.now = at
            self.journal.record(n, update(n, chat=chat), "acquisition")
        self.journal.record(9, update(9, "/stato"), "commands")
        self.assertEqual([e.update_id for e in self.journal.recent(42, 1000.0, 500.0, 10)], [4, 2])
        self.assertEqual([e.update_id for e in self.journal.recent(42, 1000.0, 0.0, 1)], [4])
        self.assertEqual(self.journal.of_message(42, 3).update_id, 2)
        self.assertIsNone(self.journal.of_message(42, 999))

    def test_files_sent_together_are_one_album(self):
        def photo(n, album=None, chat=42):
            msg = dict(update(n, chat=chat)["message"], photo=[{"file_id": f"p{n}"}])
            del msg["text"]
            return {"update_id": n, "message": dict(msg, media_group_id=album) if album else msg}

        def album(message_id, chat=42):
            return [e.update_id for e in self.journal.album(chat, message_id)]
        for n, (mark, chat) in enumerate([("a1", 42), ("a1", 42), (None, 42), ("a1", 7), ("a2", 42)], 1):
            self.journal.record(n, photo(n, mark, chat), "acquisition")
        self.assertEqual((album(2), album(3)), ([1, 2], [1, 2]))  # lui compreso, da chiunque si parta
        self.assertEqual((album(4), album(6), album(99)), ([], [5], []))  # da sola; un album di una; mai arrivata
        self.assertEqual(album(5, chat=7), [4])  # lo stesso segno in un'altra chat è un altro album
        # una didascalia modificata: vale l'ultimo ingresso, anche se la modifica non ripete il segno
        self.clock.now += 1
        self.journal.record(6, {"update_id": 6, "edited_message": dict(photo(2)["message"], caption="x")}, "acquisition")
        self.assertEqual((album(2), album(3)), ([1, 6], [1, 6]))
        self.assertTrue(self.journal.forget(42, 3))  # dimenticato: non è più dell'album
        self.assertEqual((album(2), album(3)), ([1], []))

    def test_a_forgotten_message_leaves_thread_and_balance_and_stays_closed(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.record(2, update(2, "per sbaglio"), "acquisition")
        edited = {"update_id": 3, "edited_message": dict(update(2)["message"], text="ancora per sbaglio")}
        self.journal.record(3, edited, "acquisition")
        self.journal.advance(2, "saved")
        self.journal.record(4, update(4, "/dimentica"), "commands")
        self.assertFalse(self.journal.forget(42, 5))  # un comando non si dimentica così
        self.assertFalse(self.journal.forget(7, 3))   # un'altra chat
        self.assertTrue(self.journal.forget(42, 3))   # il messaggio 3: le versioni 2 e 3
        self.assertEqual([e.state for e in map(self.journal.get, (1, 2, 3))], ["received", "done", "done"])
        self.assertTrue(self.journal.forgotten(self.journal.get(2)))
        self.assertFalse(self.journal.forgotten(self.journal.get(1)))
        self.assertEqual([e.update_id for e in self.journal.recent(42, 2000.0, 0.0, 10)], [1])
        self.assertEqual(sum(self.journal.balance(42).values()), 1)
        self.assertEqual(self.journal.kept(42, 3), [])
        self.assertEqual([e.update_id for e in self.journal.kept(42, 2)], [1])
        # un tentativo ancora in corso non cambia più nulla, e non è un errore
        self.journal.advance(2, "answered")
        self.assertEqual(self.journal.retry_later(3, "x", DELAYS), "done")
        self.journal.fail(3, "rotto")
        self.journal.postpone(3, 60, "pausa")
        self.assertEqual([e.state for e in map(self.journal.get, (2, 3))], ["done", "done"])
        self.assertEqual(self.journal.set_aside(42), [])
        self.assertTrue(self.journal.forget(42, 3))  # rifatto: nulla cambia

    def test_a_message_set_aside_and_then_forgotten_is_not_retried(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.fail(1, "rotto")
        self.journal.forget(42, 2)
        self.assertEqual(self.journal.set_aside(42), [])
        self.assertFalse(self.journal.reopen(1, 42))

    def test_a_forgotten_message_keeps_only_what_recognises_it(self):
        first = update(1, "parole qwxyzzy per sbaglio")
        first["message"]["date"] = 900
        self.journal.record(1, first, "acquisition")
        self.journal.set_links(1, {"https://t.co/q": "https://example.com/qwxyzzy"})
        self.journal.set_interpretation(1, {"spoken": "parole qwxyzzy dette"})
        self.journal.add_unknown(1, 5, "unreadable")
        self.journal.set_reply(1, 500, "risposta su qwxyzzy", send_back=(5,))
        self.journal.retry_later(1, "errore su qwxyzzy", DELAYS)
        self.assertTrue(self.journal.forget(42, 2))
        fields = ("interpretation", "links", "reply_text", "send_back", "unknown", "last_error")
        entry = self.journal.get(1)
        self.assertEqual(entry.update, {"update_id": 1, "message": {
            "message_id": 2, "date": 900, "chat": {"id": 42, "type": "private"}, "from": {"id": 42, "first_name": "Ada"}}})
        self.assertEqual([getattr(entry, f) for f in fields], [None, None, None, (), None, None])
        self.assertEqual((entry.reply_message_id, entry.state), (500, "done"))
        # un tentativo ancora in corso non riscrive nulla: della risposta resta solo il numero
        self.journal.set_interpretation(1, {"spoken": "parole qwxyzzy dette"})
        self.journal.set_links(1, {"https://t.co/q": "https://example.com/qwxyzzy"})
        self.journal.add_unknown(1, 6, "unreadable")
        self.journal.set_reply(1, 501, "risposta su qwxyzzy", send_back=(6,))
        entry = self.journal.get(1)
        self.assertEqual([getattr(entry, f) for f in fields], [None, None, None, (), None, None])
        self.assertEqual(entry.reply_message_id, 501)
        row = self.journal.db.execute("SELECT * FROM inbox WHERE update_id = 1").fetchone()
        self.assertNotIn("qwxyzzy", repr(tuple(row)))

    def test_an_edit_of_a_forgotten_message_is_born_forgotten(self):
        self.journal.record(1, update(1, "per sbaglio"), "acquisition")
        self.journal.forget(42, 2)
        edited = {"update_id": 3, "edited_message": dict(update(1)["message"], text="ancora per sbaglio",
                                                          edit_date=1100)}
        self.assertTrue(self.journal.record(3, edited, "acquisition"))
        entry = self.journal.get(3)
        self.assertEqual((entry.state, self.journal.forgotten(entry)), ("done", True))
        self.assertEqual(entry.update["edited_message"], {"message_id": 2, "chat": {"id": 42, "type": "private"},
                                                          "from": {"id": 42, "first_name": "Ada"}, "edit_date": 1100})
        self.assertEqual(self.journal.due("acquisition"), [])
        self.journal.record(4, dict(update(1, "lo stesso numero, in un'altra chat", chat=7), update_id=4), "acquisition")
        self.assertEqual((self.journal.get(4).state, self.journal.forgotten(self.journal.get(4))), ("received", False))

    def test_messages_forgotten_before_lose_their_content_when_the_journal_opens(self):
        self.journal.record(1, update(1, "per sbaglio"), "acquisition")
        self.journal.set_interpretation(1, {"spoken": "parole dette"})
        self.journal.db.execute("UPDATE inbox SET forgotten_at = 1000, state = 'done'")  # come la versione di prima
        self.journal.close()
        self.journal = Journal(self.path, clock=self.clock)
        self.addCleanup(self.journal.close)
        entry = self.journal.get(1)
        self.assertEqual((entry.update["message"].get("text"), entry.interpretation), (None, None))

    def test_a_reply_too_old_to_delete_stays_so_after_forgetting(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.set_reply(1, 500)
        self.clock.now += 48 * 3600 + 1
        self.journal.forget(42, 2)  # cambia updated_at, non l'età della risposta
        self.assertEqual(self.journal.replies_to(42, 2), [])

    def test_copies_of_a_forgotten_message_leave_the_messages_that_quote_it(self):
        target = update(1, "parole qwxyzzy per sbaglio")["message"]  # il messaggio 2 della chat 42
        command = update(3, "/dimentica")
        command["message"].update(reply_to_message=dict(target), quote={"text": "qwxyzzy", "position": 7})
        tap = {"update_id": 5, "callback_query": {"id": "q", "from": target["from"], "data": "forget:yes:2:4", "message": {
            "message_id": 6, "chat": target["chat"], "text": "dimentico?", "reply_to_message": dict(target)}}}
        elsewhere = update(7, "in un'altra chat", chat=9)  # un messaggio 2 anche lì, che resta
        elsewhere["message"]["reply_to_message"] = dict(target, chat={"id": 9, "type": "private"})
        for upd, lane in ((update(1, target["text"]), "acquisition"), (command, "commands"), (tap, "commands"),
                          (elsewhere, "acquisition")):
            self.journal.record(upd["update_id"], upd, lane)
        self.journal.forget(42, 2)
        raw = lambda update_id: self.journal.db.execute("SELECT payload FROM inbox WHERE update_id = ?",
                                                        (update_id,)).fetchone()[0]
        for update_id in (1, 3, 5):
            self.assertNotIn("qwxyzzy", raw(update_id))
        self.assertEqual(self.journal.get(3).update["message"]["reply_to_message"],
                         {"message_id": 2, "chat": {"id": 42, "type": "private"}, "from": {"id": 42, "first_name": "Ada"}})
        self.assertNotIn("quote", self.journal.get(3).update["message"])
        self.assertEqual(self.journal.get(5).update["callback_query"]["message"]["reply_to_message"]["message_id"], 2)
        self.assertIn("qwxyzzy", raw(7))
        # una consegna che arriva dopo (un secondo tocco) non la riporta nel registro
        again = dict(tap, update_id=8)
        self.assertTrue(self.journal.record(8, again, "commands"))
        self.assertNotIn("qwxyzzy", raw(8))
        self.assertIn("qwxyzzy", repr(again))  # ciò che il chiamante ha in mano non cambia

    def test_copies_left_by_an_older_version_go_away_when_the_journal_opens(self):
        target = update(1, "parole qwxyzzy per sbaglio")
        command = update(3, "/dimentica")
        command["message"]["reply_to_message"] = dict(target["message"])
        self.journal.record(1, target, "acquisition")
        self.journal.record(3, command, "commands")
        self.journal.db.execute("UPDATE inbox SET forgotten_at = 1000, state = 'done' WHERE update_id = 1")
        self.journal.close()
        self.journal = Journal(self.path, clock=self.clock)
        self.addCleanup(self.journal.close)
        self.assertNotIn("text", self.journal.get(3).update["message"]["reply_to_message"])

    def test_the_replies_of_sazed_are_noted_for_48_hours(self):
        self.journal.record(1, update(1), "acquisition")
        self.journal.set_reply(1, 500)                # la risposta registrata
        self.journal.note_sent(42, 501, 2)            # e due altri messaggi in risposta al 2
        self.journal.note_sent(42, 502, 2)
        self.journal.note_sent(42, 503, 9)            # in risposta a un altro
        self.journal.note_sent(42, 504, None)         # a nessuno: non si annota
        self.assertEqual(self.journal.replies_to(42, 2), [500, 501, 502])
        self.assertEqual(self.journal.replies_to(7, 2), [])
        self.clock.now += 48 * 3600 + 1                # Telegram non li lascerebbe più cancellare
        self.assertEqual(self.journal.replies_to(42, 2), [])
        self.journal.note_sent(42, 505, 9)            # e le righe vecchie se ne vanno
        count = self.journal.db.execute("SELECT COUNT(*) FROM replies").fetchone()[0]
        self.assertEqual(count, 1)

    def test_pending_includes_what_waits_for_an_attempt(self):
        for n in (1, 2, 3):
            self.journal.record(n, update(n), "acquisition")
            self.journal.advance(n, "saved")
        self.journal.retry_later(2, "x", DELAYS)
        self.journal.advance(3, "done")
        self.assertEqual([e.update_id for e in self.journal.due("acquisition", None, states=("saved",))], [1])
        self.assertEqual([e.update_id for e in self.journal.pending("acquisition", ("saved",))], [1, 2])
        self.assertEqual(self.journal.next_attempt("acquisition", ("saved",)), 1000.0)
        self.assertIsNone(self.journal.next_attempt("acquisition", ("received",)))

    def test_links_and_reply_text_are_kept(self):
        self.journal.record(1, update(1), "acquisition")
        self.assertEqual((self.journal.get(1).links, self.journal.get(1).reply_text), (None, None))
        self.journal.set_links(1, {"https://share.google/a": "https://example.com/a"})
        self.journal.set_reply(1, 77, "tre uova.")
        self.journal.set_reply(1, 77)  # senza testo, quello di prima resta
        entry = self.journal.get(1)
        self.assertEqual((entry.links, entry.reply_message_id, entry.reply_text),
                         ({"https://share.google/a": "https://example.com/a"}, 77, "tre uova."))

    def test_a_journal_from_before_the_interpretation_gets_its_column(self):
        old = self.dir / "vecchio.db"
        db = sqlite3.connect(old)
        db.execute("CREATE TABLE inbox (update_id INTEGER PRIMARY KEY, queue_id INTEGER NOT NULL,"
                   " received_at REAL NOT NULL, chat_id INTEGER, message_id INTEGER, lane TEXT NOT NULL,"
                   " state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL,"
                   " last_error TEXT, reply_message_id INTEGER, updated_at REAL NOT NULL, payload TEXT NOT NULL)")
        db.execute("INSERT INTO inbox VALUES (1, 1, 0, 42, 2, 'acquisition', 'done', 0, 0, NULL, NULL, 0, '{}')")
        db.commit()
        db.close()
        journal = Journal(old)
        self.addCleanup(journal.close)
        self.assertIsNone(journal.get(1).interpretation)
        journal.set_interpretation(1, {"intent": "question", "question": "dove?", "items": []})
        self.assertEqual(journal.get(1).interpretation["question"], "dove?")
        journal.set_links(1, {})
        self.assertEqual((journal.get(1).links, journal.get(1).reply_text), ({}, None))

    def test_unknown_item(self):
        with self.assertRaisesRegex(JournalError, "non è nel registro"):
            self.journal.advance(999, "read")


if __name__ == "__main__":
    unittest.main()
