"""I luoghi delle foto (R8), con Nominatim di OpenStreetMap: dal luogo detto dall'utente
("Siracusa", "il teatro greco di Taormina") alle sue coordinate e al nome completo, e dalle
coordinate di una foto al nome del posto. Il nome tiene il posto, la città, la regione e il paese
("Ortigia, Siracusa, Sicilia, Italia"): così "le foto in Sicilia" si trovano anche per parole.

Le regole di Nominatim: al più una richiesta al secondo, uno User-Agent che dica chi chiama, e i
risultati conservati invece di richiederli (in coppermind, geocodes). I dati sono di
OpenStreetMap (© i suoi contributori, licenza ODbL). Ciò che si chiede (un nome di luogo, o delle
coordinate) non va nei log.
"""

import asyncio
import time
from dataclasses import asdict, dataclass
from urllib.parse import urlencode

from .coppermind import reverse_key, search_key
from .lookup import USER_AGENT

BASE = "https://nominatim.openstreetmap.org"
PAUSE = 1.0         # secondi fra due richieste, al più una al secondo
TOWN = ("city", "town", "village", "municipality", "hamlet", "suburb", "county")


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float


class Places:
    def __init__(self, reader, memory, clock=time.monotonic, sleep=asyncio.sleep):
        self.reader, self.memory, self.clock, self.sleep = reader, memory, clock, sleep
        self._last = None
        self._lock = asyncio.Lock()

    async def search(self, text, language):
        """Il luogo che porta questo nome, o None se Nominatim non lo conosce."""
        words = " ".join(str(text or "").split())
        if not words:
            return None
        query = {"q": words, "format": "jsonv2", "addressdetails": 1, "limit": 1, "accept-language": language}
        return await self._ask(search_key(words, language), f"{BASE}/search?{urlencode(query)}", list)

    async def reverse(self, latitude, longitude, language):
        """Il nome del posto a queste coordinate (al livello di un quartiere o di un paese), o None."""
        query = {"lat": f"{latitude:.6f}", "lon": f"{longitude:.6f}", "format": "jsonv2", "addressdetails": 1,
                 "zoom": 14, "accept-language": language}
        return await self._ask(reverse_key(latitude, longitude, language), f"{BASE}/reverse?{urlencode(query)}",
                               dict)

    async def _ask(self, key, url, kind):
        known, result = self.memory.geocode(key)
        if known:
            return Place(**result) if result else None
        forgets = self.memory.forgets  # se mentre si chiede si dimentica un messaggio, la risposta si ricontrolla
        async with self._lock:  # una richiesta alla volta, e almeno PAUSE fra due
            if self._last is not None and (wait := self._last + PAUSE - self.clock()) > 0:
                await self.sleep(wait)
            try:
                data = await self.reader.get_json(url, USER_AGENT, kind=kind)
            finally:
                self._last = self.clock()
        hit = (data[0] if data else None) if kind is list else (None if "error" in data else data)
        place = _place(hit) if isinstance(hit, dict) else None
        self.memory.keep_geocode(key, asdict(place) if place else None, forgets)
        return place


def _place(hit):
    """Il luogo di una risposta di Nominatim: il posto, la città, la regione e il paese, una volta
    ciascuno."""
    address = hit.get("address") if isinstance(hit.get("address"), dict) else {}
    town = next((address[k] for k in TOWN if address.get(k)), None)
    parts = [hit.get("name"), town, address.get("state") or address.get("region"), address.get("country")]
    names = list(dict.fromkeys(p.strip() for p in parts if isinstance(p, str) and p.strip()))
    try:
        latitude, longitude = float(hit["lat"]), float(hit["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    name = ", ".join(names) or hit.get("display_name")
    return Place(name, round(latitude, 6), round(longitude, 6)) if isinstance(name, str) and name else None
