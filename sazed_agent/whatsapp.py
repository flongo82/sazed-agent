"""L'esportazione di una chat di WhatsApp ("Esporta chat"), per portarne i link in coppermind.

È un file di testo, da solo o in uno zip con i file allegati. Ogni messaggio comincia con data e
ora, nelle due forme che WhatsApp usa:

  02/03/21, 17:16 - Ada: testo            (Android)
  [02/03/21, 17:16:05] Ada: testo         (iPhone)

Le righe senza data continuano il messaggio di prima; quelle senza mittente sono avvisi di
WhatsApp (gruppo creato, crittografia) e non sono messaggi. Se il giorno viene prima del mese lo
dice l'insieme delle date (un numero oltre 12); se nessuna lo dice, viene prima il giorno. L'ora è
quella del telefono, senza fuso: vale quello di questo computer. Si riconoscono i segni che
WhatsApp scrive in italiano e in inglese (file allegato, media omessi, messaggio eliminato o
modificato).

Di ogni messaggio (bring): i link diventano elementi con la data del messaggio, e le parole che li
accompagnano la loro nota; un messaggio di sole parole è una nota. Il riferimento è un numero
negativo ricavato dal messaggio stesso (ref): non è un messaggio della chat di Telegram, quindi
sazed non reagisce, non avvisa e lo legge dopo ciò che arriva dalla chat; ed è sempre lo stesso,
quindi rifare l'importazione non aggiunge nulla, e take_back la toglie. I file allegati non si
importano: l'archivio dei file è la chat di Telegram (R6), e lì vanno mandati.
"""

import hashlib
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .coppermind import Draft, parse_link, unique

HEAD = re.compile(r"^[\u200e\u200f]?\[?(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2}|\d{4}),? (\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?"
                  r"(?:[ \u202f]?([AaPp])\.?[Mm]\.?)?(?:\]| -) ")
SENDER = re.compile(r"[\u200e\u200f]?([^:\n]{1,80}): ?")
URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
# un documento senza estensione si chiama "DOC-…-WA0001." e basta: il punto in fondo c'è sempre
ATTACHED = re.compile(r"[\u200e\u200f]?(?:(\S[^\n]*?\.\w{0,5}) \((?:file allegato|file attached)\)"
                      r"|<(?:allegato|attached): ([^>\n]+)>)")
OMITTED = re.compile(r"[\u200e\u200f]?(?:<Media omessi>|<Media omitted>|[^\n]{0,24}\b(?:omess[aoie]|omitted))$",
                     re.MULTILINE)
EDITED = re.compile(r"[\u200e\u200f]?<(?:Questo messaggio è stato modificato|This message was edited)>")
DELETED = ("Questo messaggio è stato eliminato", "Hai eliminato questo messaggio", "This message was deleted",
           "You deleted this message")
MAX_TEXT = 8 * 1024 * 1024  # un'esportazione più lunga di così non è una chat


class ExportError(Exception):
    """L'esportazione non si legge: il messaggio dice perché."""


@dataclass(frozen=True)
class Message:
    when: datetime          # ora del telefono, senza fuso
    sender: str
    urls: tuple             # i link, nell'ordine in cui compaiono
    words: str | None       # ciò che resta del testo, tolti i link e i segni di WhatsApp
    file: str | None        # il nome del file allegato, se c'è
    omitted: bool = False   # un file che l'esportazione non ha incluso
    deleted: bool = False

    @property
    def ref(self):
        """Il riferimento del messaggio in coppermind: negativo, e sempre lo stesso per lo stesso
        messaggio (quando, chi, che cosa)."""
        text = "\n".join((self.when.isoformat(), self.sender, *self.urls, self.words or "", self.file or ""))
        return -1 - int.from_bytes(hashlib.sha256(text.encode()).digest()[:6], "big")


@dataclass
class Report:
    messages: int = 0   # messaggi portati (con link o parole)
    saved: int = 0      # elementi nuovi
    already: int = 0    # ciò che coppermind aveva già: un link ora lo porta anche questo messaggio
    notes: int = 0      # degli elementi nuovi, le note (da messaggi di sole parole)
    files: int = 0      # messaggi con un file, non importati
    empty: int = 0      # messaggi senza nulla da tenere (eliminati, vuoti)


def read_export(path):
    """Il testo della chat, da un .txt o dallo zip che WhatsApp prepara, e i nomi dei file allegati."""
    path = Path(path)
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                texts = [i for i in archive.infolist() if i.filename.lower().endswith(".txt") and not i.is_dir()]
                if len(texts) != 1:
                    raise ExportError(f"nello zip ci sono {len(texts)} file di testo: ne serve uno, la chat")
                if texts[0].file_size > MAX_TEXT:
                    raise ExportError("il testo della chat è troppo lungo per essere un'esportazione")
                raw = archive.read(texts[0])
                files = tuple(Path(i.filename).name for i in archive.infolist() if i is not texts[0] and not i.is_dir())
        else:
            if path.stat().st_size > MAX_TEXT:
                raise ExportError("il testo della chat è troppo lungo per essere un'esportazione")
            raw, files = path.read_bytes(), ()
    except (OSError, zipfile.BadZipFile) as err:
        raise ExportError(f"{path.name} non si legge: {err}") from None
    return raw.decode("utf-8", errors="replace").lstrip("\ufeff"), files


def parse(text):
    """I messaggi dell'esportazione, in ordine. ExportError se non è una chat esportata."""
    heads = [m for m in (HEAD.match(line) for line in text.splitlines()) if m]
    if not heads:
        raise ExportError("non riconosco nessun messaggio: non sembra una chat esportata da WhatsApp")
    month_first = all(int(m.group(1)) <= 12 for m in heads) and any(int(m.group(2)) > 12 for m in heads)
    found = []  # (quando, mittente o None, testo)
    for line in text.splitlines():
        m = HEAD.match(line)
        if not m:
            if found:
                found[-1][2] += "\n" + line
            continue
        a, b, year, hour, minute, second, half = m.groups()
        day, month = (int(b), int(a)) if month_first else (int(a), int(b))
        hour = int(hour) % 12 + (12 if half and half.lower() == "p" else 0) if half else int(hour)
        try:
            when = datetime(int(year) + (2000 if len(year) == 2 else 0), month, day, hour, int(minute), int(second or 0))
        except ValueError:
            if found:
                found[-1][2] += "\n" + line  # non era una data: è testo
            continue
        rest = line[m.end():]
        s = SENDER.match(rest)
        found.append([when, s.group(1).strip() if s else None, rest[s.end():] if s else rest])
    return [_message(when, sender, body) for when, sender, body in found if sender]


def _message(when, sender, body):
    attached = ATTACHED.search(body)
    urls = tuple(dict.fromkeys(u.rstrip(".,;:!?)]}>…»”’") for u in URL.findall(body)))
    words = URL.sub("", body)
    for mark in (ATTACHED, OMITTED, EDITED):
        words = mark.sub("", words)
    words = "\n".join(re.sub(r"[ \t]{2,}", " ", line.strip()) for line in words.strip().splitlines()).strip() or None
    deleted = words in DELETED
    return Message(when, sender, urls, None if deleted else words, attached and (attached.group(1) or attached.group(2)),
                   bool(OMITTED.search(body)), deleted)


def senders(messages):
    """Chi ha scritto, con quanti messaggi: chi di più per primo."""
    counts = {}
    for m in messages:
        counts[m.sender] = counts.get(m.sender, 0) + 1
    return sorted(counts.items(), key=lambda c: (-c[1], c[0]))


def _drafts(message):
    if message.urls:
        return [Draft("link", url=url, note=message.words) for url in message.urls]
    if message.words and not message.file and not message.omitted:
        return [Draft("note", note=message.words, look_up=True)]  # da leggere: la descrizione nasce lì
    return []  # la didascalia di un file segue il suo file, che qui non si importa


def _in_turns(messages):
    """I messaggi mescolati per sito, ciascun sito sparso in modo uniforme lungo tutta la fila: la
    lettura segue l'ordine di salvataggio, e così le richieste allo stesso sito non arrivano una
    dopo l'altra, nemmeno in fondo, quando resta solo il sito con più link."""
    lines = {}
    for m in messages:
        site = parse_link(m.urls[0]).platform if m.urls else "note"
        lines.setdefault(site if site in ("instagram", "youtube", "tiktok", "note") else "web", []).append(m)
    queues = sorted(lines.values(), key=len, reverse=True)
    # ogni messaggio al suo posto fra 0 e 1 nella fila del suo sito; a parità, prima il sito con più link
    places = sorted(((i + 0.5) / len(q), n, i) for n, q in enumerate(queues) for i in range(len(q)))
    return [queues[n][i] for _, n, i in places]


def bring(memory, chat_id, messages, dry_run=False):
    """Porta in coppermind i messaggi di un'esportazione, ognuno con la sua data. Rifatto non cambia
    nulla. Con dry_run conta soltanto."""
    report, seen = Report(), set()
    for message in _in_turns(messages):
        drafts = unique(_drafts(message))
        report.files += bool(message.file or message.omitted)
        if not drafts:
            report.empty += not (message.file or message.omitted)
            continue
        report.messages += 1
        for draft in drafts:
            key = parse_link(draft.url).key if draft.source == "link" else message.ref
            # c'era già: in coppermind, o poco sopra in questa stessa esportazione (in prova nulla si scrive)
            if memory.outcomes(chat_id, message.ref, [draft]) or key in seen:
                report.already += 1
            else:
                report.saved += 1
                report.notes += draft.source == "note"
            seen.add(key)
        if not dry_run:
            memory.save(chat_id, message.ref, int(message.when.timestamp()), drafts)
    return report


def take_back(memory, chat_id, messages):
    """Toglie da coppermind ciò che bring vi ha portato da questi messaggi (un elemento resta se lo
    porta anche un altro messaggio). Quanti elementi sono spariti."""
    before = memory.count()
    for message in messages:
        if _drafts(message):
            memory.forget(chat_id, message.ref)
    memory.scrub()
    return before - memory.count()
