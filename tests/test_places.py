"""places.py contro un finto Nominatim: dal nome al luogo completo e dalle coordinate al nome,
una richiesta alla volta e al più una al secondo, con i risultati conservati in coppermind."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from sazed_agent.coppermind import Coppermind
from sazed_agent.journal import Journal
from sazed_agent.places import Place, Places
from sazed_agent.reader import Reader, ReadError
from tests.fake_web import FakeWeb, allow_all

SIRACUSA = {"lat": "37.0754", "lon": "15.2865", "name": "Siracusa", "display_name": "Siracusa, Sicilia, 96100, Italia",
            "address": {"city": "Siracusa", "county": "Siracusa", "state": "Sicilia", "country": "Italia"}}


class PlacesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        journal = Journal(self.dir / "coppermind.db")
        self.addCleanup(journal.close)
        self.memory = Coppermind(journal.db)
        self.web = FakeWeb()
        reader = Reader(transport=self.web.transport, allow=allow_all)
        self.addAsyncCleanup(reader.close)
        self.now, self.slept = [100.0], []

        async def sleep(seconds):
            self.slept.append(round(seconds, 2))
            self.now[0] += seconds
        self.places = Places(reader, self.memory, clock=lambda: self.now[0], sleep=sleep)

    def search(self, words, answer, language="it"):
        query = {"q": words, "format": "jsonv2", "addressdetails": 1, "limit": 1, "accept-language": language}
        self.web.route(f"https://nominatim.openstreetmap.org/search?{urlencode(query)}", 200, json.dumps(answer),
                       {"content-type": "application/json"})

    def reverse(self, lat, lon, answer, language="it"):
        query = {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "format": "jsonv2", "addressdetails": 1, "zoom": 14,
                 "accept-language": language}
        self.web.route(f"https://nominatim.openstreetmap.org/reverse?{urlencode(query)}", 200, json.dumps(answer),
                       {"content-type": "application/json"})

    async def test_a_named_place_gets_its_town_region_and_country(self):
        self.search("Siracusa", [SIRACUSA])
        self.assertEqual(await self.places.search("  Siracusa ", "it"), Place("Siracusa, Sicilia, Italia", 37.0754, 15.2865))
        landmark = {"lat": "37.0759", "lon": "15.2756", "name": "Teatro Greco",
                    "address": {"tourism": "Teatro Greco", "city": "Siracusa", "state": "Sicilia", "country": "Italia"}}
        self.search("teatro greco siracusa", [landmark])
        self.assertEqual((await self.places.search("teatro greco siracusa", "it")).name,
                         "Teatro Greco, Siracusa, Sicilia, Italia")

    async def test_coordinates_get_the_name_of_the_spot(self):
        self.reverse(37.0601, 15.2932, {"lat": "37.0601", "lon": "15.2932", "name": "Ortigia",
                                        "address": {"suburb": "Ortigia", "city": "Siracusa", "state": "Sicilia",
                                                    "country": "Italia"}})
        self.assertEqual((await self.places.reverse(37.0601, 15.2932, "it")).name, "Ortigia, Siracusa, Sicilia, Italia")
        self.reverse(38.5, 14.0, {"error": "Unable to geocode"})  # in mezzo al mare
        self.assertIsNone(await self.places.reverse(38.5, 14.0, "it"))

    async def test_answers_are_kept_and_the_service_is_asked_at_most_once_a_second(self):
        self.search("Siracusa", [SIRACUSA])
        self.search("Atlantide", [])
        await self.places.search("Siracusa", "it")
        self.assertIsNone(await self.places.search("Atlantide", "it"))
        self.assertEqual(self.slept, [1.0])  # la seconda richiesta aspetta il suo secondo
        await self.places.search("siracusa", "it")  # già chiesto: nessuna richiesta
        self.assertIsNone(await self.places.search("Atlantide", "it"))
        self.assertEqual(len(self.web.requests), 2)
        agents = []
        self.web.route("https://nominatim.openstreetmap.org/search?" + urlencode(
            {"q": "Noto", "format": "jsonv2", "addressdetails": 1, "limit": 1, "accept-language": "it"}),
            body=lambda request: agents.append(request.headers["user-agent"]) or (200, b"[]", {}))
        await self.places.search("Noto", "it")
        self.assertTrue(agents[0].startswith("sazed-agent/") and "github.com" in agents[0])

    async def test_a_silent_service_is_an_error_to_retry_not_an_unknown_place(self):
        with self.assertRaises(ReadError):
            await self.places.search("Catania", "it")  # il finto web risponde 404
        self.assertEqual(self.memory.geocode("search:it:catania"), (False, None))


if __name__ == "__main__":
    unittest.main()
