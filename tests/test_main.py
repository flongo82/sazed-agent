"""python3 -m sazed_agent check: verifica senza collegarsi e senza mostrare segreti."""

import asyncio
import contextlib
import io
import logging
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sazed_agent.__main__ import AlreadyRunning, LanesStopped, main, serve, single_instance
from sazed_agent.lanes import Processor
from sazed_agent.link import Replaced, Unreachable

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.toml"


class Check(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copy(EXAMPLE, self.dir / "config.toml")
        (self.dir / "secrets").mkdir(mode=0o700)
        for name, value in [("agent_token", "SEGRETO-AGENTE"), ("worker_url", "https://w.example"),
                            ("bot_token", "123:SEGRETO")]:
            (self.dir / "secrets" / name).write_text(value)
            os.chmod(self.dir / "secrets" / name, 0o600)

    def run_check(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--config", str(self.dir / "config.toml"), "check"])
        return code, out.getvalue(), err.getvalue()

    def test_valid_setup(self):
        code, out, _ = self.run_check()
        self.assertEqual(code, 0)
        self.assertIn("Worker: w.example", out)
        self.assertIn("Registro: ricevuti 0, letti 0, salvati 0, risposti 0, completati 0, in errore 0.", out)
        self.assertIn("coppermind: 0 elementi.", out)
        self.assertIn("Claude: non ancora pronto (", out)  # senza chiave l'agente lavora lo stesso
        self.assertIn("setup-claude.sh", out)
        self.assertIn("Whisper: manca il modello", out)  # e i vocali aspettano
        self.assertIn("setup-whisper.sh", out)
        (self.dir / "models").mkdir()
        (self.dir / "models" / "ggml-large-v3-turbo-q5_0.bin").write_bytes(b"modello")
        self.assertIn("Whisper: modello ggml-large-v3-turbo-q5_0.bin, 8 processori.", self.run_check()[1])
        self.assertTrue((self.dir / "data" / "coppermind.db").exists())
        self.assertNotIn("SEGRETO", out)

    def test_big_files_need_mtproto(self):
        self.assertIn("File oltre i 20 MB: MTProto non ancora pronto (", self.run_check()[1])
        for name, value in (("api_id", "1234"), ("api_hash", "SEGRETO-HASH")):
            (self.dir / "secrets" / name).write_text(value)
            os.chmod(self.dir / "secrets" / name, 0o600)
        (self.dir / "secrets" / "mtproto").mkdir(mode=0o700)
        out = self.run_check()[1]
        self.assertIn("File oltre i 20 MB: MTProto pronto, la sessione si apre al primo file.", out)
        self.assertNotIn("SEGRETO", out)

    def test_instagram_needs_the_cookies_of_a_secondary_account(self):
        self.assertIn("Instagram: senza account", self.run_check()[1])
        cookies = self.dir / "secrets" / "instagram_cookies.txt"
        cookies.write_text(".instagram.com\tTRUE\t/\tTRUE\t0\tcsrftoken\tx\n")
        cookies.chmod(0o600)
        self.assertIn("Instagram: senza account", self.run_check()[1])  # senza sessione
        cookies.write_text("#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tSEGRETO\n")
        out = self.run_check()[1]
        self.assertIn("Instagram: con i cookie dell'account secondario", out)
        self.assertNotIn("SEGRETO", out)
        cookies.chmod(0o644)
        self.assertIn("Instagram: senza account", self.run_check()[1])  # leggibile da altri

    def test_search_by_meaning_needs_its_model(self):
        self.assertIn("Ricerca per significato: manca il modello Qwen3-Embedding-0.6B-Q8_0.gguf", self.run_check()[1])
        (self.dir / "models").mkdir()
        (self.dir / "models" / "Qwen3-Embedding-0.6B-Q8_0.gguf").write_bytes(b"modello")
        self.assertIn("Ricerca per significato: modello Qwen3-Embedding-0.6B-Q8_0.gguf, 4 processori.",
                      self.run_check()[1])

    def test_addresses_requested_by_the_libraries_stay_out_of_the_logs(self):
        self.run_check()  # httpx scrive ogni indirizzo che apre, cioè i link dell'utente
        self.assertGreaterEqual(logging.getLogger("httpx").getEffectiveLevel(), logging.WARNING)

    def test_missing_secret(self):
        (self.dir / "secrets" / "bot_token").unlink()
        code, out, err = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("bot_token non esiste", err)


class SingleInstance(unittest.TestCase):
    def test_a_second_agent_on_the_same_data_is_refused(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        lock = tmp / "data" / "agent.lock"
        with single_instance(lock):
            with self.assertRaisesRegex(AlreadyRunning, "un altro agente"):
                with single_instance(lock):
                    pass
        with single_instance(lock):  # libero di nuovo dopo l'uscita
            pass

    def test_replaced_agent_exits_with_its_own_code(self):
        err = io.StringIO()
        with mock.patch("sazed_agent.__main__.run", side_effect=Replaced()), contextlib.redirect_stderr(err):
            code = main(["--config", "config.toml", "run"])  # run è finto: il file non serve
        self.assertEqual(code, 2)
        self.assertIn("un altro agente", err.getvalue())

    def test_an_agent_that_never_reached_the_worker_exits_so_that_the_service_starts_it_again(self):
        err = io.StringIO()
        with mock.patch("sazed_agent.__main__.run", side_effect=Unreachable()), contextlib.redirect_stderr(err):
            code = main(["--config", "config.toml", "run"])
        self.assertEqual(code, 1)  # non 2: con 2 il servizio non riparte
        self.assertIn("non si è mai raggiunto", err.getvalue())

    def test_run_without_configuration(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["--config", "/nessuna/cartella/config.toml", "run"])
        self.assertEqual(code, 1)
        self.assertIn("setup.sh", err.getvalue())


class Serve(unittest.IsolatedAsyncioTestCase):
    async def test_replaced_link_lets_the_lanes_finish_then_propagates(self):
        class Link:
            async def run(self, stop):
                raise Replaced()

        class Lanes:
            finished = False

            async def run(self, stop):
                await stop.wait()
                self.finished = True

        lanes = Lanes()
        with self.assertRaises(Replaced):
            await asyncio.wait_for(serve(Link(), lanes), 2)
        self.assertTrue(lanes.finished)

    async def test_lanes_that_break_disconnect_the_agent_at_once_and_the_error_comes_up(self):
        class Link:
            closed = False

            async def run(self, stop):  # collegata finché non le si chiede di fermarsi
                await stop.wait()
                self.closed = True

        class Lanes:
            async def run(self, stop):
                await asyncio.sleep(0.05)
                raise RuntimeError("una corsia rotta")

        link = Link()
        with self.assertLogs("sazed_agent", "ERROR"), self.assertRaisesRegex(RuntimeError, "una corsia rotta"):
            await asyncio.wait_for(serve(link, Lanes()), 2)
        self.assertTrue(link.closed)

    async def test_lanes_that_end_without_an_error_stop_the_agent_too(self):
        class Link:
            async def run(self, stop):
                await stop.wait()

        class Lanes:
            async def run(self, stop):
                return

        with self.assertLogs("sazed_agent", "ERROR"), self.assertRaises(LanesStopped):
            await asyncio.wait_for(serve(Link(), Lanes()), 2)

    async def test_one_lane_that_breaks_stops_the_others(self):
        p = Processor.__new__(Processor)  # solo le corsie, senza registro né Telegram
        stopped = []

        async def healthy(stop):
            try:
                await stop.wait()
            finally:
                stopped.append("sana")

        async def broken(stop):
            await asyncio.sleep(0.05)
            raise RuntimeError("rotta")
        p._lane = lambda lane, stop: healthy(stop) if lane != "intake" else broken(stop)
        p._reading = p._meaning = p._placing = healthy
        with self.assertRaises(ExceptionGroup):
            await asyncio.wait_for(p.run(asyncio.Event()), 2)
        self.assertEqual(len(stopped), 5)


if __name__ == "__main__":
    unittest.main()
