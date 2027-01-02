"""Le corsie dell'agente: ogni messaggio preso in carico subito, i contenuti letti con calma, e
le domande che non aspettano dietro una lettura lunga.

- comandi: /stato e /bilancio, risposti subito, e i tocchi sui pulsanti: Riprova, sotto
  l'avviso di un messaggio messo da parte o di una fonte non letta per un problema passeggero
  (il messaggio o la lettura ripartono da capo, con i tentativi azzerati), e sotto il bilancio
  Mostrameli (sazed risponde a ciascuno da riprovare, così toccando la citazione lo si ritrova)
  e Riprova tutti;
- ingresso (stati received e read): 👍 appena il messaggio arriva, poi link e file in
  coppermind (read); Claude dice a che cosa servono le parole, nel filo della conversazione:
  una nota, un commento a elementi di questo messaggio o di uno di poco prima, una domanda; il
  codice salva note e commenti (saved). Se non c'è nulla da rispondere, il messaggio è finito.
  Le parole dette in un vocale (o in un videomessaggio) valgono come quelle scritte: il
  messaggio aspetta la trascrizione, al massimo listen_wait secondi, poi passa da Claude; un
  vocale che porta solo una domanda o un commento non resta in coppermind;
- risposte (stati saved e answered): una domanda aspetta che siano letti gli elementi di cui
  parla, al massimo read_wait secondi dal suo arrivo, poi Claude risponde cercando in
  coppermind. Se l'utente chiede un file, dopo la risposta il codice gliene rimanda il messaggio
  originale (copiato; se non c'è più, il file dal suo file_id). Da qui passano anche le risposte
  fisse (comando sconosciuto, messaggio che non si sa custodire);
- significati: per ogni elemento letto o cambiato, il vettore della sua scheda, con il modello
  di embedding (se c'è), per cercare anche per significato; uno alla volta, a priorità bassa;
- lettura: un elemento alla volta, prima quelli che qualcuno aspetta (un vocale da
  interpretare, ciò di cui parla una domanda). I link si leggono alla fonte, e dei video di
  YouTube anche descrizione e sottotitoli (o l'audio); di un reel di Instagram prima didascalia
  e copertina, e solo se non bastano a capire di che cosa parla il video, chiesto senza account
  (se Instagram lo dà); i file si scaricano da Telegram in una
  cartella temporanea: le foto Claude le guarda, vocali, audio e video si ascoltano (e dei video
  si prendono anche dei fotogrammi). Dei documenti di norma si leggono solo i dati del file e le
  prime pagine; se non dicono di che cosa parla un'opera pubblicata, si cerca la sua scheda in
  un catalogo libero. Tutto il testo solo se l'utente lo chiede: la richiesta è una domanda,
  che ha risposta a lettura finita.
  Dal contenuto Claude ricava tipo, titolo, argomenti e riassunto, e legge le scritte nelle
  immagini (una foto, i fotogrammi di un video), che si custodiscono con il testo. Una fonte che
  non si legge mette 🤷 sul messaggio. Se non si legge, o se da ciò che si è letto non si capisce
  di che cosa parla, sazed lo dice e chiede due parole, a meno che l'utente non le abbia già
  scritte (la nota dell'elemento).

Ogni passo è scritto nel registro (o in coppermind, per la lettura) prima del successivo, così
un arresto in qualunque punto riprende dallo stato registrato; salvataggio e cambio di stato
stanno in una transazione. Una risposta già annotata nel registro non si rimanda; se l'agente si
ferma dopo l'invio ma prima di annotarla, alla ripresa la rimanda: meglio un doppione che un
silenzio. Le reazioni sono un segnale, non il contenuto: se Telegram ne rifiuta una, si va avanti.
"""

import asyncio
import contextlib
import dataclasses
import logging
import tempfile
import time
from pathlib import Path

from . import intake
from .claude import ClaudeError, Interpretation, view
from .coppermind import FILES, Coppermind, Draft, parse_link, unique
from .meaning import MeaningError, card
from .photos import shot_of
from .messages import BALANCE_COMMANDS, FORGET_COMMANDS, STATUS_COMMANDS, language_for, messages_for
from .reader import IMAGE_TYPES, MAX_IMAGE, Extract, ReadError
from .telegram import FILE_MAX, TelegramError

log = logging.getLogger("sazed_agent.lanes")

ACTIVE = ("received", "read", "saved", "answered")
INTAKE, ANSWERS = ("received", "read"), ("saved", "answered")
THREAD_WINDOW, THREAD_LIMIT = 3 * 3600, 10   # il filo: i messaggi delle ultime ore, fino a dieci
READ_WAIT = 600     # quanto una domanda aspetta la lettura degli elementi di cui parla
MEANING_BATCH = 8   # schede calcolate insieme
TEXT_LIMIT = 4000   # caratteri di un messaggio: Telegram ne accetta 4096, con un margine
SHOW_MAX = 10       # quanti da riprovare Mostrameli indica per volta; poi «Più indietro» per gli altri
MEANING_PAUSE = 300 # dopo un errore di llama-server, prima di riprovare
FORGET_WINDOW = 48 * 3600 - 300  # Telegram lascia cancellare per 48 ore: con un margine
# Le piattaforme di cui il video si scarica solo se l'anteprima non basta: meno richieste, e
# Instagram limita chi ne fa troppe senza account.
VIDEO_IF_NEEDED = ("instagram",)
LISTEN_WAIT = 3600  # quanto un vocale aspetta la trascrizione, anche dietro un video lungo
IMPORT_PACE = 20    # secondi fra due letture di elementi importati: tanti link insieme non sono una raffica
TAP_POLL = 10       # ogni quanti secondi un tocco che aspetta delle riletture guarda se sono finite
# Ciò che si sa leggere, e con che cosa: i link con il lettore, le foto con Claude (che le
# guarda), vocali, audio e video con chi ascolta (Whisper), i documenti con chi li sfoglia.
LINKS, PICTURES, RECORDINGS = ("link",), ("photo",), ("voice", "audio", "video", "video_note")
PAPERS = ("document",)
NOTES = ("note",)  # solo le note che nominano opere restano da leggere: la loro scheda nasce con i cataloghi
SPOKEN = ("voice", "video_note")  # l'utente che parla, se non sono inoltrati


def lane_for(update):
    """"commands" per i comandi di stato, di bilancio e per dimenticare, in qualunque lingua, e per i
    tocchi sui pulsanti; "acquisition" per tutto il resto."""
    if "callback_query" in update:
        return "commands"
    return "commands" if _command_of(update) in STATUS_COMMANDS | BALANCE_COMMANDS | FORGET_COMMANDS else "acquisition"


def _held_at(item):
    """Il messaggio della chat che tiene il file di un elemento: il suo, o per un file arrivato da
    un'importazione quello con cui il bot lo ha messo nella chat (annotato fra i dati del file)."""
    return (item.media or {}).get("message_id") or item.message_id


def _cursor(text):
    """Il segno di «Più indietro» (":messaggio:tipo:numero"), o None se non è valido."""
    _, message_id, kind, ref = (text.split(":") + [""] * 4)[:4]
    if text.count(":") == 3 and message_id.isdigit() and kind in ("message", "item") and ref.isdigit():
        return int(message_id), kind, int(ref)
    return None


def _noon(day):
    """Mezzogiorno, ora locale, di un giorno AAAA-MM-GG: dentro quel giorno qualunque sia il fuso."""
    return int(time.mktime(time.strptime(f"{day} 12:00", "%Y-%m-%d %H:%M"))) if day else None


def _parts(text, limit=None):
    """Il testo in messaggi che Telegram accetta (TEXT_LIMIT, contati come li conta lui, in UTF-16):
    si taglia a fine paragrafo, o a fine riga, o fra due parole, e solo se non c'è altro modo nel
    mezzo di una parola."""
    limit = limit or TEXT_LIMIT
    parts = []
    while _units(text) > limit:
        end = min(len(text), limit)
        while _units(text[:end]) > limit:
            end -= 1
        # un paragrafo o una riga nella seconda metà, se no fra due parole, se no dove capita
        cut = next((at + len(mark) for mark, start in (("\n\n", end // 2), ("\n", end // 2), (" ", 1))
                    if (at := text.rfind(mark, start, end)) > 0), end)
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*parts, text] if text or not parts else parts


def _units(text):
    return len(text.encode("utf-16-le")) // 2


async def _read_note(item):
    """Una nota non si scarica: è già tutta nelle sue parole."""
    return Extract(None, None, item.note, True)


def _command_of(update):
    text = (_message(update).get("text") or "").strip()
    return text.split()[0].split("@")[0].lower() if text.startswith("/") else None


def _message(update):
    return update.get("message") or update.get("edited_message") or {}


class Processor:
    def __init__(self, journal, telegram, bot_name, language, reactions, retry_delays,
                 typing_interval=4.0, idle_wait=60.0, config_pause=60.0, clock=time.time, memory=None,
                 claude=None, reader=None, read_wait=READ_WAIT, listener=None, videos=None,
                 listen_wait=LISTEN_WAIT, documents=None, lookup=None, big_files=None, meanings=None,
                 places=None, import_pace=IMPORT_PACE):
        self.journal, self.telegram = journal, telegram
        telegram.on_sent = self._sent  # le risposte a un messaggio, per toglierle con lui se si dimentica
        self.memory = memory or Coppermind(journal.db, clock)  # nello stesso database del registro
        self.claude = claude  # senza, le parole accompagnano i link o sono una nota, e nulla si descrive
        self.reader = reader  # senza, i link non si leggono
        self.listener = listener  # senza, vocali, audio e video non si ascoltano
        self.places = places  # senza, i luoghi detti dall'utente restano da cercare, e non si cerca "vicino a"
        self.videos = videos  # senza, dei video di YouTube resta l'anteprima
        self.documents = documents  # senza, i documenti non si leggono
        self.lookup = lookup  # senza, di un libro senza abstract resta ciò che dicono le prime pagine
        self.big_files = big_files  # MTProto: senza, un file oltre i 20 MB non si scarica
        self.meanings = meanings  # senza, si cerca solo per parole
        self.readable = ((LINKS if reader is not None else ()) + (PICTURES + NOTES if claude is not None else ())
                         + (RECORDINGS if listener is not None else ()) + (PAPERS if documents is not None else ()))
        self.bot_name, self.language, self.reactions = bot_name, language, reactions
        self.retry_delays, self.typing_interval, self.idle_wait = retry_delays, typing_interval, idle_wait
        self.config_pause = config_pause  # attesa dopo un token rifiutato, senza contare tentativi
        self.clock, self.read_wait, self.listen_wait = clock, read_wait, listen_wait
        self.wake = {lane: asyncio.Event() for lane in ("commands", "intake", "answers", "reading", "meaning",
                                                         "places")}
        self.watched = set()  # i reel di cui, nella lettura in corso, il video è già arrivato
        self.import_pace, self._import_at = import_pace, 0.0  # quando si può leggere il prossimo importato

    def _sent(self, chat_id, message_id, reply_to):
        """Un messaggio di sazed in risposta a uno dell'utente: si annota, per toglierlo dalla chat con
        lui. True se l'utente l'ha già dimenticato: è partito tardi, e Telegram lo toglie subito."""
        self.journal.note_sent(chat_id, message_id, reply_to)
        if not self.journal.forgotten_message(chat_id, reply_to):
            return False
        log.info("un messaggio di sazed è partito dopo che l'utente ha dimenticato quello a cui risponde: si toglie")
        return True

    def notify(self):
        """C'è lavoro nuovo nel registro: sveglia le corsie."""
        for event in self.wake.values():
            event.set()

    async def run(self, stop):
        """Le corsie, fino allo stop. Se una si ferma per un errore, si fermano tutte e l'errore
        risale: meglio un agente fermo, che il servizio fa ripartire, di uno a metà."""
        async with asyncio.TaskGroup() as lanes:
            for lane in (self._lane("commands", stop), self._lane("intake", stop), self._lane("answers", stop),
                         self._reading(stop), self._meaning(stop), self._placing(stop)):
                lanes.create_task(lane)

    async def _lane(self, lane, stop):
        pick, handle = {"commands": (self._next_command, self._command),
                        "intake": (self._next_intake, self._intake),
                        "answers": (self._next_answer, self._answer)}[lane]
        while not stop.is_set():
            self.wake[lane].clear()  # prima di guardare il registro: un avviso dopo non si perde
            entry, later = pick()
            if entry is not None:
                await self._attempt(entry, handle)
            else:
                await self._sleep(lane, stop, later)

    def _next_command(self):
        due = self.journal.due("commands", limit=1)
        return (due[0], None) if due else (None, self.journal.next_attempt("commands"))

    def _next_intake(self):
        return self._next(INTAKE, self._listening, self.listen_wait)

    def _next_answer(self):
        return self._next(ANSWERS, self._waiting, self.read_wait)

    def _next(self, states, waiting, wait):
        """Il primo messaggio pronto fra quelli in questi stati; se nessuno lo è, quando guardare
        di nuovo: al prossimo tentativo in programma o allo scadere di un'attesa (waiting dice
        se un messaggio aspetta ancora una lettura, al massimo wait secondi dal suo arrivo)."""
        now, later = self.clock(), []
        for entry in self.journal.pending("acquisition", states):
            if entry.next_attempt_at > now:
                later.append(entry.next_attempt_at)
            elif waiting(entry):
                later.append(entry.received_at + wait)
            else:
                return entry, None
        return None, min(later, default=None)

    async def _sleep(self, lane, stop, at):
        """Fino a at, a un avviso di lavoro nuovo o allo stop, e comunque non oltre idle_wait."""
        timeout = self.idle_wait if at is None else max(0.0, min(self.idle_wait, at - self.clock()))
        waits = [asyncio.create_task(self.wake[lane].wait()), asyncio.create_task(stop.wait())]
        await asyncio.wait(waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        for task in waits:
            task.cancel()
        await asyncio.gather(*waits, return_exceptions=True)

    async def _attempt(self, entry, handle):
        try:
            await handle(entry)
            return
        except (TelegramError, ClaudeError) as err:
            if err.config_error:
                log.error("elemento %s rimandato di %g s: %s", entry.update_id, self.config_pause, err)
                self.journal.postpone(entry.update_id, self.config_pause, err)
                return
            if err.permanent:
                self.journal.fail(entry.update_id, err)
                state = "failed"
            else:
                state = self.journal.retry_later(entry.update_id, err, self.retry_delays, err.retry_after or 0)
            log.warning("elemento %s: %s (%s)", entry.update_id, err,
                        "definitivo" if err.permanent else "si riproverà" if state != "failed" else "tentativi finiti")
        except Exception as err:  # un difetto nel codice non deve fermare la corsia
            log.exception("elemento %s: errore inatteso", entry.update_id)
            state = self.journal.retry_later(entry.update_id, f"errore inatteso: {err!r}", self.retry_delays)
        if state == "failed":
            await self._report_failure(entry)

    # --- ingresso ---

    async def _intake(self, entry):
        if entry.chat_id is None:  # niente a cui rispondere (per esempio un callback)
            self.journal.advance(entry.update_id, "done")
            log.info("elemento %s completato, senza una chat a cui rispondere", entry.update_id)
            return
        if self._superseded_entry(entry):
            return
        reading = intake.read(entry.update)
        if entry.state == "received":
            await self._react(entry.chat_id, entry.message_id, self.reactions.received)
            links = entry.links if entry.links is not None else await self._resolve(reading)
            if self._superseded_entry(entry):  # dimenticato mentre si seguivano i link
                return
            with self.journal.transaction():
                self.memory.save(entry.chat_id, entry.message_id, self._sent_at(entry, reading),
                                 self._drafts(reading, links), notes=False)  # la nota si sa dopo l'interpretazione
                self.journal.set_links(entry.update_id, links)
                placed = self._catch_up(entry)  # prima che la lettura li prenda: le parole già dette del loro album
                self.journal.advance(entry.update_id, "read")
            self.wake["reading"].set()
            if placed:
                self.wake["places"].set()
            entry = self.journal.get(entry.update_id)
            if self._listening(entry):
                log.info("elemento %s: le parole del vocale aspettano la trascrizione", entry.update_id)
                return
        pairs = self._pairs(entry, reading)
        spoken = self._spoken(entry, reading)
        meaning = Interpretation.from_dict(entry.interpretation) if entry.interpretation else None
        if meaning is None:
            heard = spoken.content if spoken is not None and spoken.extraction in ("complete", "partial") else None
            meaning = await self._interpret(entry, reading, [item for _, item in pairs], heard)
            self.journal.set_interpretation(entry.update_id, meaning.to_dict())
        mine = {item.id for _, item in pairs}
        forget = spoken is not None and not meaning.keep_spoken and spoken.id not in meaning.comment_on
        if forget:  # senza l'elemento fra quelli da salvare, save lo toglie
            pairs = [(d, item) for d, item in pairs if item.id != spoken.id]
        if self._superseded_entry(entry):  # arrivata mentre si interpretava: scrive lei
            return
        with self.journal.transaction():
            on = self._together(meaning.comment_on)
            drafts = [dataclasses.replace(d, note=meaning.comment if item.id in on else None) for d, item in pairs]
            if meaning.note:
                d = meaning.description
                described = {k: getattr(d, k) for k in ("kind", "title", "topics", "summary")} if d else {}
                drafts.append(Draft("note", note=meaning.note, look_up=meaning.look_up and self.lookup is not None,
                                    **described))
            self.memory.save(entry.chat_id, entry.message_id, self._sent_at(entry, reading), drafts)
            placed = self._say(entry, reading, meaning, mine)
            for item_id in meaning.read_in_full:  # la domanda che lo chiede aspetta la lettura
                self.memory.read_in_full(item_id)
            self.journal.advance(entry.update_id, "saved")
        if meaning.read_in_full or meaning.note and meaning.look_up:  # anche una nota che nomina opere
            self.wake["reading"].set()
        if placed:
            self.wake["places"].set()
        self.wake["meaning"].set()  # una nota o un commento nuovi
        log.info("elemento %s in coppermind: %d link e file, %s%s", entry.update_id, len(pairs), _summary(meaning),
                 "; il vocale portava solo parole e non si custodisce" if forget else "")
        if self._needs_reply(entry, reading, meaning):
            self.wake["answers"].set()
        else:
            self.journal.advance(entry.update_id, "done")
            log.info("elemento %s completato, senza bisogno di risposta", entry.update_id)
        # ultimo, dopo ogni cambio di stato: chi era letto prima che le parole fossero salvate
        for item_id, reason in (self.journal.get(entry.update_id).unknown or {}).items():
            item = self.memory.get(int(item_id))
            if item is not None:
                await self._tell_unknown(entry, item, reason)

    # --- ciò che si manda insieme va insieme ---

    def _say(self, entry, reading, meaning, mine):
        """Ciò che le parole di un messaggio dicono di elementi che non porta (mine: quelli che
        porta): il commento, e dove e quando. Di un elemento mandato in un album lo dicono di tutto
        l'album. Restituisce gli elementi di cui è cambiato il luogo o il giorno."""
        sent_at = self._sent_at(entry, reading)
        # anche senza commento: dopo una modifica, il commento che c'era non vale più
        self.memory.comment(entry.chat_id, entry.message_id, sent_at, meaning.comment,
                            [i for i in self._together(meaning.comment_on) if i not in mine])
        # dove e quando, come lo dice l'utente (R8); anche ciò che una modifica non dice più
        taken = {item_id: (place, _noon(day)) for item_id, place, day in meaning.taken}
        for item_id, said in list(taken.items()):
            for other in self._sent_with(item_id):
                taken.setdefault(other, said)  # ciò che le parole dicono proprio di lui vale di più
        return self.memory.told(entry.chat_id, entry.message_id, sent_at, taken)

    def _together(self, item_ids):
        """Questi elementi e, dopo, quelli mandati insieme a ciascuno (un album): ciò che l'utente
        dice di uno vale per tutti."""
        ids = list(item_ids)
        return list(dict.fromkeys(ids + [other for item_id in ids for other in self._sent_with(item_id)]))

    def _sent_with(self, item_id):
        """I file mandati insieme a questo, nello stesso album, che coppermind custodisce già (un
        messaggio dell'album non ancora arrivato fin lì li raggiunge poi, con _catch_up)."""
        item = self.memory.get(item_id)
        if item is None or item.source not in FILES:  # un link in una didascalia non è dell'album
            return []
        return [other.id for e in self.journal.album(item.chat_id, item.message_id)
                for _, other in self._pairs(e, intake.read(e.update))
                if other.source in FILES and other.id != item_id]

    def _catch_up(self, entry):
        """I file di un messaggio appena custoditi raggiungono il loro album: ciò che altri messaggi
        hanno già detto dei file mandati insieme a loro (la didascalia sta su uno solo, e gli altri
        arrivano dopo; o un commento in risposta a uno di loro) vale anche per questi. Quei messaggi
        lo ridicono, com'era nella loro interpretazione. True se c'è un luogo da cercare."""
        reading = intake.read(entry.update)
        with_them = [other for _, item in self._pairs(entry, reading) for other in self._sent_with(item.id)]
        placed = False
        for chat_id, message_id in self.memory.speakers(with_them):
            said = self.journal.of_message(chat_id, message_id)
            if said is None or not said.interpretation:
                continue  # fuori dal registro, o modificato e non ancora capito: lo dirà lui, per tutti
            words = intake.read(said.update)
            placed |= bool(self._say(said, words, Interpretation.from_dict(said.interpretation),
                                     {item.id for _, item in self._pairs(said, words)}))
        return placed

    async def _resolve(self, reading):
        """Gli indirizzi veri dei link brevi. Se un rimando non si segue, il link resta com'è."""
        links = {}
        for draft in reading.drafts if self.reader is not None else ():
            if draft.source != "link" or draft.url in links:
                continue
            try:
                resolved = await self.reader.resolve(draft.url)
            except ReadError as err:
                log.warning("link breve non risolto, resta com'è: %s", err)
                continue
            if resolved != draft.url:
                links[draft.url] = resolved
        return links

    def _drafts(self, reading, links):
        return unique([dataclasses.replace(d, url=links.get(d.url, d.url)) if d.source == "link" else d
                       for d in reading.drafts])

    def _pairs(self, entry, reading):
        """Link e file del messaggio, ciascuno con il suo elemento in coppermind (anche quando
        c'era già, da un messaggio di prima)."""
        return [(d, o.item) for d in self._drafts(reading, entry.links or {})
                for o in self.memory.outcomes(entry.chat_id, entry.message_id, [d])]

    async def _interpret(self, entry, reading, items, spoken=None):
        """A che cosa servono le parole, scritte e dette (spoken, la trascrizione del vocale).
        Senza Claude le parole accompagnano link e file, o sono una nota."""
        if reading.command or not (reading.words or spoken):
            return Interpretation()
        if self.claude is None:
            return Interpretation.plain(reading.words, [i.id for i in items])
        meaning = await self.claude.interpret(self._thread(entry, reading), reading.words, items,
                                              self._language(entry.update), reading.reply_to, spoken,
                                              today=time.strftime("%Y-%m-%d", time.localtime(self.clock())))
        log.info("elemento %s: per Claude %s", entry.update_id, _summary(meaning))
        return self._named(meaning)

    def _named(self, meaning):
        """Un documento da leggere tutto, chiamato per nome: si cerca fra i documenti. Se è uno
        solo si legge; se sono di più, la risposta chiederà quale."""
        if not meaning.read_in_full_named:
            return meaning
        found = self.memory.search(meaning.read_in_full_named, source="document", limit=3)
        if not found.items:
            found = self.memory.search(meaning.read_in_full_named, source="document", words="any", limit=3)
        ids = tuple(i.id for i in found.items)
        return dataclasses.replace(meaning, read_in_full=ids if len(ids) == 1 else (),
                                   about=tuple(dict.fromkeys(meaning.about + ids)))

    def _needs_reply(self, entry, reading, meaning):
        """Una risposta per i comandi, le domande e ciò che non si sa custodire. Una modifica
        aggiorna ciò che si custodisce senza rispondere di nuovo; risponde solo se nessun'altra
        versione del messaggio ha avuto risposta (quella di prima è stata superata prima)."""
        if reading.edited and self.journal.answered_before(entry):
            return False
        nothing = not reading.drafts and not reading.words
        return bool(reading.command or meaning.question or nothing)

    def _superseded_entry(self, entry):
        """Se dello stesso messaggio è arrivata una versione più recente, questa si chiude senza
        scrivere nulla in coppermind né rispondere: lo fa l'ultima. Senza questo controllo un
        tentativo rimandato riscriverebbe la versione vecchia sopra la modifica. True se chiusa.
        Lo stesso per un messaggio che l'utente ha chiesto di dimenticare: è già chiuso."""
        if self.journal.forgotten(entry):
            self.journal.forget(entry.chat_id, entry.message_id)  # anche questa versione, se è arrivata dopo
            log.info("elemento %s dimenticato su richiesta: chiuso senza scrivere", entry.update_id)
            return True
        if not self.journal.newer(entry):
            return False
        self.journal.advance(entry.update_id, "done")
        log.info("elemento %s superato da una versione più recente del messaggio: chiuso senza scrivere",
                 entry.update_id)
        return True

    def _sent_at(self, entry, reading):
        return reading.sent_at if reading.sent_at is not None else int(entry.received_at)

    def _spoken(self, entry, reading):
        """Il vocale (o videomessaggio) in cui l'utente parla in questo messaggio, come elemento
        di coppermind. None se non c'è, se è inoltrato o se c'era già da un messaggio di prima."""
        if reading.forwarded:
            return None
        return next((item for d, item in self._pairs(entry, reading) if d.source in SPOKEN
                     and (item.chat_id, item.message_id) == (entry.chat_id, entry.message_id)), None)

    def _listening(self, entry):
        """Il vocale di cui l'interpretazione aspetta ancora la trascrizione, o None. Si aspetta
        solo se c'è Claude a interpretare, e al massimo listen_wait secondi."""
        if (entry.state != "read" or entry.interpretation or self.claude is None
                or self.clock() >= entry.received_at + self.listen_wait):
            return None
        item = self._spoken(entry, intake.read(entry.update))
        return item if item is not None and self._unread(item.id) else None

    # --- il filo della conversazione ---

    def _thread(self, entry, reading):
        """I messaggi di poco prima, dal più vecchio, con le parole, gli elementi e la risposta
        di sazed; più quello a cui l'utente ha risposto, se è più lontano."""
        past = self.journal.recent(entry.chat_id, entry.received_at, entry.received_at - THREAD_WINDOW,
                                   THREAD_LIMIT)
        if reading.reply_to and all(e.message_id != reading.reply_to for e in past):
            replied = (self.journal.of_message(entry.chat_id, reading.reply_to)
                       or self.journal.of_reply(entry.chat_id, reading.reply_to))  # una risposta a sazed
            if (replied is not None and replied.received_at < entry.received_at
                    and not self.journal.forgotten(replied)):  # uno dimenticato non torna nel filo
                past.append(replied)
        latest = {}
        for e in sorted(past, key=lambda e: (e.received_at, e.update_id)):
            if e.message_id != entry.message_id:
                latest[e.message_id] = e  # di un messaggio modificato conta l'ultima versione
        return [self._thread_message(e, entry.received_at)
                for e in sorted(latest.values(), key=lambda e: (e.received_at, e.update_id))]

    def _thread_message(self, e, now):
        reading = intake.read(e.update)
        out = {"message": e.message_id, "minutes_ago": round((now - e.received_at) / 60)}
        if reading.words:
            out["words"] = reading.words
        if reading.command:
            out["command"] = reading.command
        spoken = Interpretation.from_dict(e.interpretation).spoken if e.interpretation else None
        if spoken:
            out["spoken"] = spoken
        items = [item for _, item in self._pairs(e, reading)]
        items += [i for i in self.memory.of_message(e.chat_id, e.message_id) if i.source == "note"]
        if items:
            out["items"] = [view(i) for i in items]
        if e.reply_text:
            out["sazed"] = e.reply_text
        return out

    # --- risposte ---

    def _waiting(self, entry):
        """True se è una domanda che aspetta ancora la lettura di ciò di cui parla."""
        if entry.state != "saved" or not entry.interpretation:
            return False
        meaning = Interpretation.from_dict(entry.interpretation)
        if not meaning.question or self.clock() >= entry.received_at + self.read_wait:
            return False
        return any(self._unread(item_id) for item_id in meaning.about)

    def _unread(self, item_id):
        item = self.memory.get(item_id)
        return item is not None and item.extraction == "pending" and item.source in self.readable

    async def _answer(self, entry):
        if self.journal.forgotten(entry):  # già chiuso: nessuna risposta
            return
        state = entry.state
        if state == "saved":
            reading = intake.read(entry.update)
            meaning = Interpretation.from_dict(entry.interpretation) if entry.interpretation else Interpretation()
            if not self._needs_reply(entry, reading, meaning):  # arresto fra il salvataggio e la fine
                self.journal.advance(entry.update_id, "done")
                log.info("elemento %s completato, senza bisogno di risposta", entry.update_id)
                return
            if entry.reply_message_id is None and self._superseded_entry(entry):
                return  # risponde la modifica, alla domanda come è adesso
            if entry.reply_message_id is None:
                t, hello = self._voice(entry)
                text, send_back = await self._reply_text(entry, reading, meaning, t)
                if self._superseded_entry(entry):  # dimenticato mentre Claude rispondeva
                    return
                reply_id = await self.telegram.send_message(entry.chat_id, _parts(f"{hello}, {text}")[0],
                                                            reply_to=entry.message_id)
                self.journal.set_reply(entry.update_id, reply_id, text, send_back)
                entry = self.journal.get(entry.update_id)
            if self.journal.forgotten(entry):
                return
            await self._rest_of_reply(entry)
            if self.journal.forgotten(entry):  # dimenticato mentre partiva la risposta
                return
            await self._send_back(entry)  # dopo un arresto si rimandano tutti: meglio un doppione
            self.journal.advance(entry.update_id, "answered")
            state = "answered"
        if state == "answered":
            self.journal.advance(entry.update_id, "done")
            log.info("elemento %s completato: risposta inviata", entry.update_id)

    async def _rest_of_reply(self, entry):
        """Le parti di una risposta troppo lunga per un messaggio solo, dopo la prima, una dopo
        l'altra: il registro sa quante ne sono partite, e dopo un arresto si riprende da lì."""
        if not entry.reply_text:
            return
        _, hello = self._voice(entry)
        parts = _parts(f"{hello}, {entry.reply_text}")
        for n in range(entry.reply_parts, len(parts)):
            if self.journal.forgotten(entry):  # dimenticato fra una parte e l'altra: le altre non partono
                return
            await self.telegram.send_message(entry.chat_id, parts[n], answers=entry.message_id)
            self.journal.set_reply_parts(entry.update_id, n + 1)
        if len(parts) > 1:
            log.info("elemento %s: risposta lunga, in %d messaggi", entry.update_id, len(parts))

    async def _reply_text(self, entry, reading, meaning, t):
        """Il testo della risposta e gli elementi di cui rimandare il messaggio originale."""
        if reading.command:
            return t["unknown_command"](reading.command), ()
        if not meaning.question or self.claude is None:
            return t["unsupported"], ()
        about = [i for i in (self.memory.get(item_id) for item_id in meaning.about) if i is not None]
        today = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        async with self._typing(entry.chat_id):
            answer = await self.claude.answer(self._thread(entry, reading), meaning.question, about,
                                              self._language(entry.update), self.memory, today, bool(meaning.spoken),
                                              self.meanings, self.places)
        if answer is None:
            return t["no_answer"], ()
        return answer.text or t["here_it_is"](len(answer.send_back)), answer.send_back

    async def _send_back(self, entry):
        """I file che la risposta rimanda, dopo il suo testo: il messaggio originale, copiato
        nella chat (R6); se non c'è più, il file dal suo file_id; se Telegram non ha più neanche
        quello, lo si dice. Un errore da riprovare fa ripetere il passo."""
        for item in (self.memory.get(item_id) for item_id in entry.send_back):
            if self.journal.forgotten(entry):  # dimenticato mentre partivano i file: gli altri non partono
                return
            if item is None or item.source not in FILES:
                continue
            try:
                await self.telegram.copy_message(entry.chat_id, item.chat_id, _held_at(item),
                                                 reply_to=entry.message_id)
                continue
            except TelegramError as err:
                if not err.permanent:
                    raise
                log.info("elemento %s: il messaggio originale non si copia (%s), si rimanda il file", item.id, err)
            try:
                await self.telegram.send_file(entry.chat_id, item.source, (item.media or {}).get("file_id"),
                                              reply_to=entry.message_id)
            except TelegramError as err:
                if not err.permanent:
                    raise
                log.warning("elemento %s: il file non si rimanda (%s)", item.id, err)
                t, hello = self._voice(entry)
                await self.telegram.send_message(entry.chat_id, f"{hello}, {t['file_gone'](item.title)}",
                                                 reply_to=entry.message_id)

    # --- lettura ---

    async def _reading(self, stop):
        while not stop.is_set():
            self.wake["reading"].clear()
            awaited = self._awaited()
            item = self.memory.to_read(self.readable, first=awaited)
            if item is None:
                await self._sleep("reading", stop, self.memory.next_reading(self.readable))
            elif item.imported and item.id not in awaited and self.clock() < self._import_at:
                # nulla dalla chat da leggere, e l'ultimo importato è appena stato letto: si aspetta il
                # passo; un messaggio che arriva intanto sveglia la corsia e passa avanti
                await self._sleep("reading", stop, self._import_at)
            else:
                await self._read(item)
                if item.imported:
                    self._import_at = self.clock() + self.import_pace

    def _awaited(self):
        """Gli elementi che qualcuno aspetta, da leggere per primi: i vocali di cui si attendono
        le parole e ciò di cui parlano le domande in attesa."""
        ids = []
        for entry in self.journal.pending("acquisition", ("read", "saved")):
            if entry.state == "read":
                listened = self._listening(entry)
                ids += [listened.id] if listened is not None else []
            elif entry.interpretation:
                meaning = Interpretation.from_dict(entry.interpretation)
                ids += meaning.about if meaning.question else ()
        return ids

    async def _read(self, item):
        self.watched.discard(item.id)
        try:
            extract = await (self._read_link(item) if item.source == "link" else _read_note(item)
                             if item.source in NOTES else self._read_file(item))
        except Exception as err:  # anche un difetto nel codice: la corsia va avanti
            if not isinstance(err, (ReadError, TelegramError)):  # il download di un file da Telegram
                log.exception("lettura dell'elemento %s: errore inatteso", item.id)
            final = "unavailable" if getattr(err, "unavailable", False) else "failed" if getattr(
                err, "permanent", False) else None
            outcome = self.memory.read_failed(item.id, err, self.retry_delays, final=final, reading=item.reading)
            if outcome is None:
                self._superseded(item)
                return
            log.warning("lettura dell'elemento %s: %s (%s)", item.id, err,
                        "si riproverà" if outcome == "pending" else outcome)
            if outcome != "pending":
                if item.id not in self._rechecked():  # di un ricontrollo chiesto dalla pulizia dice lei
                    await self._react(item.chat_id, item.message_id, self.reactions.unreadable)
                    # final è vuoto quando sono finiti i tentativi per un problema passeggero: lì riprovare ha senso
                    await self._say_unknown(item, "unreadable+retry" if final is None else "unreadable")
                self._read_over()
            return
        if getattr(self.memory.get(item.id), "reading", None) != item.reading:
            self._superseded(item)  # per esempio, l'utente ha chiesto di leggerlo tutto mentre lo si sfogliava
            return
        description = None
        if self.claude is not None and (extract.text or extract.title or extract.images or extract.screen_text):
            try:
                description = await self._describe(item, extract)
                if self._video_needed(item, extract, description):
                    log.info("elemento %s: didascalia e copertina del reel non bastano, si chiede il video", item.id)
                    richer = await self._video_after_all(item, extract)
                    if richer is not None:
                        extract, description = richer, await self._describe(item, richer)
                elif self._reel(item) and item.id not in self.watched:
                    log.info("elemento %s: la didascalia del reel basta, il video non si chiede", item.id)
            except ClaudeError as err:
                if err.config_error:
                    log.error("lettura dell'elemento %s rimandata di %g s: %s", item.id, self.config_pause, err)
                    self.memory.read_later(item.id, self.config_pause, err, reading=item.reading)
                    return
                if not err.permanent and self.memory.read_failed(
                        item.id, err, self.retry_delays, err.retry_after or 0, reading=item.reading) == "pending":
                    log.warning("descrizione dell'elemento %s: %s (si riproverà)", item.id, err)
                    return
                log.warning("elemento %s custodito senza descrizione: %s", item.id, err)
        d = description
        written = (d and d.image_text) or extract.screen_text  # la lettura di Claude, o quella di tesseract
        content = "\n\n".join(p for p in (extract.text, written and f"Text in the images:\n{written}") if p) or None
        if item.source in NOTES:
            content = None  # il testo di una nota è già la nota
        if not self.memory.read_done(item.id, "complete" if extract.complete else "partial", content=content,
                                     title=(d and d.title) or extract.title, kind=d and d.kind,
                                     topics=d.topics if d else (), summary=d and d.summary,
                                     authors=d.authors if d else (), reading=item.reading):
            self._superseded(item)  # cambiato (o cancellato) mentre lo si leggeva: questo esito non vale più
            return
        log.info("elemento %s letto (%s)%s", item.id, "completo" if extract.complete else "in parte",
                 "" if d else ", senza descrizione")
        found = extract.shot
        if found and self.memory.photo_place(item.id, found.latitude, found.longitude, found.taken_at,
                                             reading=item.reading):
            log.info("elemento %s: dai dati della foto, %s", item.id,
                     " e ".join(w for w, ok in (("il luogo", found.latitude is not None),
                                                ("il momento dello scatto", found.taken_at is not None)) if ok))
            self.wake["places"].set()
        read_something = extract.text or extract.title or extract.images or extract.screen_text
        if item.source not in NOTES and (not read_something or d is not None and not d.useful):
            await self._say_unknown(item, "unknown")  # non si è letto nulla, o nulla che dica qualcosa
        self._read_over()

    def _superseded(self, item):
        """La lettura di un elemento è superata: l'elemento è tornato da leggere (o non c'è più)
        mentre lo si leggeva. Il suo esito non si scrive; se c'è una lettura nuova, la corsia la fa."""
        log.info("elemento %s: cambiato durante la lettura, questo esito non si scrive", item.id)
        self.wake["reading"].set()

    async def _say_unknown(self, item, reason):
        """Di un elemento non si sa di che cosa parla (reason: "unknown" se si è letto ma non dice
        nulla, "unreadable" se non si legge, "unreadable+retry" se riprovare può servire). Se le
        parole del suo messaggio non sono ancora salvate, l'avviso lo decide l'ingresso dopo averle
        salvate (lo si annota nel registro, senza attese in mezzo: nessuna corsa); altrimenti si
        decide adesso."""
        entry = self.journal.of_message(item.chat_id, item.message_id)
        if entry is None:
            return
        if entry.state in INTAKE:
            self.journal.add_unknown(entry.update_id, item.id, reason)
            return
        await self._tell_unknown(entry, item, reason)

    async def _tell_unknown(self, entry, item, reason):
        """Dice all'utente che di un elemento non si sa di che cosa parla e gli chiede due parole.
        Non se le aveva già scritte lui: la nota basta a ritrovarlo. L'avviso entra nel filo, come
        risposta al messaggio dell'elemento, così le parole che seguono si legano a lui."""
        current = self.memory.get(item.id)
        if current is None or current.note:
            return
        t, hello = self._voice(entry)
        base, _, retry = reason.partition("+")
        text = t[base] + (f" {t['reel_hint']}" if current.platform in VIDEO_IF_NEEDED else "")
        try:
            reply_id = await self.telegram.send_message(
                item.chat_id, f"{hello}, {text}", reply_to=item.message_id,
                buttons=((t["retry"], f"retry:item:{item.id}"),) if retry else ())
        except TelegramError as err:
            log.warning("elemento %s: avviso di contenuto incomprensibile non inviato: %s", item.id, err)
            return
        if entry.reply_message_id is None:
            self.journal.set_reply(entry.update_id, reply_id, text)
        log.info("elemento %s: non si capisce di che cosa parla, chieste due parole all'utente", item.id)

    async def _describe(self, item, extract):
        """La descrizione di Claude. Di un'opera pubblicata letta solo in parte, se le prime pagine
        non dicono di che cosa parla, e delle opere che una nota (scritta o vocale) nomina, Claude
        riguarda l'elemento con le schede trovate in rete."""
        language = self._item_language(item)
        whole = item.source in PAPERS and item.read_full
        d = await self.claude.describe(item, extract, language, whole=whole)
        if d is None or whole or self.lookup is None:
            return d
        if d.published and not d.summary and d.title:
            found = await self.lookup.find(d.title, d.authors, d.kind, language)
        elif d.works and item.source in NOTES + SPOKEN:
            found = [card for w in d.works for card in await self.lookup.find(w.title, w.authors, w.kind, language)]
        else:
            return d
        if not found:
            return d
        log.info("elemento %s: %d schede trovate in rete", item.id, len(found))
        return await self.claude.describe(item, extract, language, found=found) or d

    def _read_over(self):
        """Una lettura è finita: chi la aspettava (un vocale da interpretare, una domanda) riparte,
        e c'è un significato da calcolare."""
        self.wake["intake"].set()
        self.wake["answers"].set()
        self.wake["meaning"].set()

    # --- significati ---

    async def _placing(self, stop):
        """I luoghi da chiedere a Nominatim, uno alla volta (places ne fa al più uno al secondo): il
        nome completo del luogo detto dall'utente, o il nome del posto alle coordinate di una foto.
        Se Nominatim non risponde si riprova più tardi; finite le attese, il luogo resta come
        l'utente l'ha detto. Nei log mai il luogo."""
        while self.places is not None and not stop.is_set():
            self.wake["places"].clear()
            job = self.memory.next_place()
            if job is None:
                await self._sleep("places", stop, self.memory.next_placing())
                continue
            item = self.memory.get(job.item_id)
            language = self._item_language(item) if item else "en"
            try:
                place = await (self.places.search(job.query, language) if job.source == "words"
                               else self.places.reverse(job.latitude, job.longitude, language))
            except Exception as err:  # anche un difetto nel codice: la corsia va avanti
                if not isinstance(err, ReadError):
                    log.exception("luogo dell'elemento %s: errore inatteso", job.item_id)
                self.memory.place_failed(job, self.retry_delays)
                log.warning("luogo dell'elemento %s: Nominatim non ha risposto (%s)", job.item_id, type(err).__name__)
                continue
            if place is None:
                self.memory.place_unknown(job)
                log.info("elemento %s: luogo che OpenStreetMap non conosce, resta come detto", job.item_id)
            elif self.memory.place_found(job, place.name, place.latitude, place.longitude):
                log.info("elemento %s: luogo trovato (%s)", job.item_id,
                         "dalle parole" if job.source == "words" else "dalle coordinate della foto")
            self.wake["meaning"].set()

    async def _meaning(self, stop):
        """I vettori degli elementi letti o cambiati, a gruppi. Se llama-server non risponde, si
        riprova dopo una pausa: la ricerca per parole intanto funziona."""
        while self.meanings is not None and not stop.is_set():
            self.wake["meaning"].clear()
            items = self.memory.to_mean(self.meanings.name, MEANING_BATCH)
            if not items:
                await self._sleep("meaning", stop, None)
                continue
            try:
                vectors = await self.meanings.vectors([card(i) for i in items])
            except MeaningError as err:  # una pausa vera: un avviso di lavoro nuovo non la accorcia
                log.warning("significati non calcolati: %s (si riprova tra %d s)", err, MEANING_PAUSE)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), MEANING_PAUSE)
                continue
            for item, vector in zip(items, vectors):
                self.memory.set_meaning(item.id, self.meanings.name, vector, item.updated_at)
            log.info("significato di %d elementi calcolato", len(items))

    async def _read_link(self, item):
        resolved = await self.reader.resolve(item.url)  # un link breve rimasto tale all'ingresso
        if resolved != item.url and self.memory.relink(item.id, resolved):
            log.info("elemento %s: link breve portato al suo indirizzo", item.id)
        platform = parse_link(resolved).platform
        videos = self.videos is not None and platform in self.videos.platforms
        try:
            extract = await self.reader.read(resolved)
        except ReadError:
            if not (videos and platform in VIDEO_IF_NEEDED):
                raise
            log.info("elemento %s: l'anteprima del reel non si legge, si chiede il video", item.id)
            extract = await self._video_after_all(item, Extract(None, None, None, False))  # niente anteprima
            if extract is None:
                raise
            return extract
        if videos and platform not in VIDEO_IF_NEEDED:
            try:
                extract = await self.videos.read(resolved, extract)
            except ReadError as err:  # YouTube che blocca: riprovare subito non aiuta
                log.warning("elemento %s: del video resta l'anteprima (%s)", item.id, err)
        return extract

    def _reel(self, item):
        """True per un link di una piattaforma di cui il video si scarica solo se serve."""
        current = self.memory.get(item.id)
        return (self.videos is not None and current is not None and current.source == "link"
                and current.platform in VIDEO_IF_NEEDED and current.platform in self.videos.platforms)

    def _video_needed(self, item, extract, description):
        """True se di un reel didascalia e copertina non bastano: Claude non ne capisce nulla o non
        ne sa fare un riassunto (senza Claude: se non c'è la didascalia)."""
        if not self._reel(item) or item.id in self.watched:  # il video c'è già: non si chiede due volte
            return False
        if description is None:
            return not extract.text
        return not description.useful or not description.summary

    async def _video_after_all(self, item, preview):
        """Il video di un reel di cui l'anteprima non basta, chiesto senza account; None se
        Instagram non lo dà: resta l'anteprima."""
        try:
            extract = await self.videos.read(self.memory.get(item.id).url, preview)
        except ReadError as err:
            log.warning("elemento %s: il video del reel non si scarica (%s), resta l'anteprima", item.id, err)
            return None
        log.info("elemento %s: il video del reel è arrivato, senza account", item.id)
        self.watched.add(item.id)
        return extract

    async def _read_file(self, item):
        """Scarica il file da Telegram in una cartella temporanea e lo legge: una foto la
        guarda Claude, un documento si sfoglia (o si legge tutto), il resto si ascolta. Un
        documento che è un'immagine, un audio o un video si tratta come tale."""
        media = item.media or {}
        big = (media.get("file_size") or 0) > FILE_MAX
        if big and self.big_files is None:
            raise ReadError("file oltre i 20 MB dell'API dei bot, e MTProto non è configurato", permanent=True)
        mime = media.get("mime_type") or ""
        with tempfile.TemporaryDirectory(prefix="sazed-") as work:
            path = Path(work) / "file"
            await self._download(item, media, path, big)
            if item.source in PICTURES or (item.source in PAPERS and mime.startswith("image/")):
                return await self._read_picture(path, mime or "image/jpeg")
            if item.source in PAPERS and not (mime.startswith(("audio/", "video/")) and self.listener):
                return await self.documents.read(path, media.get("file_name"), mime, full=item.read_full)
            return await self.listener.listen(path, video=item.source in ("video", "video_note")
                                              or mime.startswith("video/"))

    async def _read_picture(self, path, mime):
        """Una foto: Claude la guarda (rimpicciolita da ffmpeg se è troppo grande, o in un formato
        che l'API non accetta, come l'HEIC dell'iPhone), e dai suoi dati, se è arrivata come file, si
        sa dove e quando è stata scattata (R8)."""
        image = None
        if mime in IMAGE_TYPES:  # mai tutto il file in memoria: al più quanto Claude accetta
            with open(path, "rb") as file:
                data = file.read(MAX_IMAGE + 1)
            image = (mime, data) if len(data) <= MAX_IMAGE else None
        if image is None and self.listener is not None:
            small = await self.listener.picture(path)
            image = ("image/jpeg", small) if small else None
        return Extract(None, None, None, True, (image,) if image else (), shot=shot_of(path))

    async def _download(self, item, media, path, big):
        """Il file da Telegram: con l'API dei bot fino a 20 MB, oltre via MTProto (R7). Anche un
        file senza dimensione che l'API dei bot rifiuta perché troppo grande passa da MTProto."""
        if not big:
            try:
                await self.telegram.download(await self.telegram.get_file(media["file_id"]), path)
                return
            except TelegramError as err:
                if self.big_files is None or "too big" not in str(err):
                    raise
        log.info("elemento %s: file grande, scaricato via MTProto", item.id)
        await self.big_files.download(item.chat_id, _held_at(item), path)

    def _item_language(self, item):
        entry = self.journal.of_message(item.chat_id, item.message_id)
        if entry is None and item.imported:  # non ha un messaggio in chat: vale l'ultimo che l'utente ha mandato
            entry = next(iter(self.journal.recent(item.chat_id, float("inf"), 0, 1)), None)
        return self._language(entry.update if entry else {})

    # --- comandi, errori, voce ---

    async def _command(self, entry):
        if "callback_query" in entry.update:
            if await self._button(entry):
                return  # una pulizia che aspetta le sue riletture: il tocco si riguarda fra poco
            self.journal.advance(entry.update_id, "done")
            log.info("elemento %s completato: pulsante", entry.update_id)
            return
        if _command_of(entry.update) in FORGET_COMMANDS:
            await self._ask_to_forget(entry)
            self.journal.advance(entry.update_id, "done")
            log.info("elemento %s completato: dimenticare un messaggio", entry.update_id)
            return
        balance = _command_of(entry.update) in BALANCE_COMMANDS
        if entry.reply_message_id is None:
            t, hello = self._voice(entry)
            buttons = below = ()
            if balance:
                counts, readings = self.journal.balance(entry.chat_id), self.memory.readings(entry.chat_id)
                text = t["balance"](sum(counts.values()), counts["done"], sum(counts[s] for s in ACTIVE),
                                    counts["failed"], readings["retry"], readings["gone"], readings["unread"])
                if counts["failed"] + readings["retry"]:
                    buttons = ((t["show_them"], "show:retry"), (t["retry_all"], "retry:all"))
                if self.memory.gone(entry.chat_id) and not self._cleaning(entry.chat_id):
                    below = ((t["clean_gone"], "clean:ask"),)  # le fonti sparite si possono togliere
            else:
                counts = self.journal.counts("acquisition")
                text = t["status"](self.bot_name, sum(counts[s] for s in ACTIVE), counts["failed"], self.memory.count())
            reply_id = await self.telegram.send_message(entry.chat_id, f"{hello}, {text}", reply_to=entry.message_id,
                                                        buttons=buttons, below=below)
            self.journal.set_reply(entry.update_id, reply_id)
        self.journal.advance(entry.update_id, "done")
        log.info("elemento %s completato: %s inviato", entry.update_id, "bilancio" if balance else "stato")

    async def _button(self, entry):
        """Il tocco di un pulsante, solo dalla stessa chat. Riprova: il messaggio messo da parte (o
        la lettura fallita) riparte da capo, e 👍 torna sul messaggio; Riprova tutti: lo stesso per
        tutti quelli da riprovare. Si risponde subito al tocco e il pulsante sparisce, così un
        secondo tocco non riprova due volte; un pulsante vecchio dice che non c'è più nulla. Un
        elemento importato non ha un messaggio su cui far tornare 👍: di quelli dice sazed, e il
        tocco resta in attesa (True) finché non sono riletti (_retried).
        Mostrameli: sazed risponde a ciascuno da riprovare, SHOW_MAX per volta, con il suo Riprova;
        Più indietro: i successivi, andando indietro nella chat."""
        query = entry.update["callback_query"]
        message = query.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        t = messages_for(self.language, (query.get("from") or {}).get("language_code"))
        data = query.get("data") or ""
        if data.startswith("forget:"):
            await self._forget(query, chat_id, message, t, data)
            return
        if data.startswith("clean:"):
            return await self._clean(entry, query, chat_id, message, t, data)
        if data.startswith("show:retry"):
            cursor = data.removeprefix("show:retry")
            before = _cursor(cursor)
            shown = 0
            if chat_id is not None and (before is not None or not cursor):
                shown = await self._show_retry(chat_id, t, before)
            imported = 0 if shown or chat_id is None else sum(i.imported for i in self.memory.to_retry(chat_id))
            with contextlib.suppress(TelegramError):
                await self.telegram.answer_button(query.get("id"), t["showing"](shown) if shown else
                                                  t["imported_to_retry"] if imported else t["nothing_to_retry"])
            if cursor and chat_id is not None and message.get("message_id") is not None:
                with contextlib.suppress(TelegramError):  # Più indietro serve una volta sola
                    await self.telegram.remove_button(chat_id, message["message_id"])
            return
        work = (entry.interpretation or {}).get("retrying")
        if work is not None:  # un Riprova che aspetta le riletture degli importati
            return await self._retried(entry, query, t, work)
        again = []  # i messaggi (o gli elementi) di nuovo da elaborare
        kind, _, ref = data.removeprefix("retry:").partition(":")
        with self.journal.transaction():  # ciò che riparte e chi ne aspetta l'esito, insieme
            if data == "retry:all" and chat_id is not None:
                again = [e for e in self.journal.set_aside(chat_id) if self.journal.reopen(e.update_id, chat_id)]
                again += [i for i in self.memory.to_retry(chat_id) if self.memory.read_again(i.id, chat_id)]
            elif data.startswith("retry:") and ref.isdigit():
                if kind == "message" and self.journal.reopen(int(ref), chat_id):
                    again = [self.journal.get(int(ref))]
                elif kind == "item" and self.memory.read_again(int(ref), chat_id):
                    again = [self.memory.get(int(ref))]
            quiet = [i.id for i in again if getattr(i, "imported", False)]  # senza un messaggio che porti il segno
            if quiet:
                work = {"chat": chat_id, "asked": message.get("message_id"), "ids": quiet}
                self.journal.set_interpretation(entry.update_id, {"retrying": work})
        for done in again:  # subito: la lettura ripresa può finire, anche con 🤷, mentre si risponde al pulsante
            await self._react(chat_id, done.message_id, self.reactions.received)
        with contextlib.suppress(TelegramError):
            await self.telegram.answer_button(query.get("id"), t["retrying_many"](len(again)) if again
                                              else t["nothing_to_retry"])
        if chat_id is not None and message.get("message_id") is not None:
            with contextlib.suppress(TelegramError):
                await self.telegram.remove_button(chat_id, message["message_id"])
        if again:
            log.info("%d di nuovo da elaborare, come chiesto dall'utente", len(again))
            self.notify()
        return work is not None and await self._retried(entry, query, t, work)

    async def _retried(self, entry, query, t, work):
        """Un Riprova che ha rimesso in lettura degli elementi importati. Si leggono in silenzio e
        non hanno un messaggio nella chat: perciò sazed dice subito che li riprova, in risposta al
        messaggio del pulsante, e a letture finite dice com'è andata (quanti ora si leggono, quanti
        restano da riprovare, quanti non si recuperano). Finché una lettura manca il tocco resta in
        attesa (True); ciò che aspetta è annotato nel registro, così dopo un arresto si riprende da
        lì senza ripetere il primo avviso."""
        hello = t["hello"]((query.get("from") or {}).get("first_name"))
        chat_id, notice = work["chat"], entry.reply_message_id
        if notice is None:
            notice = await self.telegram.send_message(
                chat_id, f"{hello}, {t['retrying_imported'](len(work['ids']))}", reply_to=work["asked"])
            self.journal.set_reply(entry.update_id, notice)
        items = [i for i in map(self.memory.get, work["ids"]) if i is not None]
        if any(i.extraction == "pending" for i in items):
            self.journal.hold(entry.update_id, TAP_POLL)
            return True
        if items:
            read = sum(i.extraction in ("complete", "partial") for i in items)
            again = sum(i.extraction == "failed" and i.retryable for i in items)
            log.info("riprova degli importati: %d ora letti, %d ancora da riprovare, %d non recuperabili",
                     read, again, len(items) - read - again)
            await self.telegram.send_message(
                chat_id, f"{hello}, {t['retried_imported'](read, again, len(items) - read - again)}", reply_to=notice)
        return False

    async def _show_retry(self, chat_id, t, before=None):
        """Risponde a ciascun messaggio da riprovare (messo da parte, o con una fonte non letta per
        un problema passeggero), SHOW_MAX per volta, dal più recente nella chat (o da prima di
        before), con il suo Riprova: toccando la citazione, la chat salta al messaggio. Se ne
        restano di più vecchi, lo dice con «Più indietro», che riparte dall'ultimo indicato: un
        segno nella chat, non una posizione, così nessuno salta né si ripete se intanto altri
        vengono riprovati. Quanti ne ha indicati."""
        pending = [(e.message_id, "message", e.update_id) for e in self.journal.set_aside(chat_id)]
        pending += [(i.message_id, "item", i.id) for i in self.memory.to_retry(chat_id)
                    if i.message_id is not None and not i.imported]  # un importato non ha un messaggio da indicare
        pending = [p for p in sorted(pending, reverse=True) if before is None or p < before]
        page, rest = pending[:SHOW_MAX], len(pending) - SHOW_MAX
        shown = 0
        for message_id, kind, ref in page:
            with contextlib.suppress(TelegramError):
                await self.telegram.send_message(chat_id, t["to_retry"], reply_to=message_id,
                                                 buttons=((t["retry"], f"retry:{kind}:{ref}"),))
                shown += 1
        if shown and rest > 0:
            last = ":".join(map(str, page[-1]))
            with contextlib.suppress(TelegramError):
                await self.telegram.send_message(chat_id, t["older"](rest),
                                                 buttons=((t["further_back"], f"show:retry:{last}"),))
        return shown

    async def _report_failure(self, entry):
        """Avvisa una volta sola che un messaggio è stato messo da parte, con Riprova. Se non
        riesce, lo annota."""
        if entry.chat_id is None:
            return
        failed = self.journal.get(entry.update_id)
        t, hello = self._voice(entry)
        try:
            await self.telegram.send_message(entry.chat_id, f"{hello}, {t['failed'](failed.attempts)}",
                                             reply_to=entry.message_id,
                                             buttons=((t["retry"], f"retry:message:{entry.update_id}"),))
        except TelegramError as err:
            log.warning("avviso di errore per %s non inviato: %s", entry.update_id, err)
        await self._react(entry.chat_id, entry.message_id, self.reactions.failed)

    def _language(self, update):
        return language_for(self.language, (_message(update).get("from") or {}).get("language_code"))

    async def _ask_to_forget(self, entry):
        """/dimentica in risposta a un messaggio: sazed chiede conferma, in risposta a quel messaggio,
        con Sì e No. Senza un messaggio a cui risponde spiega come si fa; uno che non custodisce (di
        sazed, un comando, uno già dimenticato) non ha nulla da dimenticare."""
        if entry.reply_message_id is not None:
            return  # già chiesto, prima di un arresto
        t, hello = self._voice(entry)
        target = (_message(entry.update).get("reply_to_message") or {}).get("message_id")
        buttons = ()
        if target is None:
            text, reply_to = t["forget_how"], entry.message_id
        elif not self.journal.kept(entry.chat_id, target):
            text, reply_to = t["forget_nothing"], entry.message_id
        else:
            text, reply_to = t["forget_ask"], target
            buttons = ((t["forget_yes"], f"forget:yes:{target}:{entry.message_id}"),
                       (t["forget_no"], f"forget:no:{target}:{entry.message_id}"))
        reply_id = await self.telegram.send_message(entry.chat_id, f"{hello}, {text}", reply_to=reply_to,
                                                    buttons=buttons)
        self.journal.set_reply(entry.update_id, reply_id)

    async def _forget(self, query, chat_id, message, t, data):
        """Sì: il messaggio esce da coppermind e dal registro, poi dalla chat con le risposte di
        sazed, il comando e la domanda di conferma. Telegram lascia cancellare solo per 48 ore: un
        messaggio più vecchio resta, e la domanda diventa un avviso che lo dice. No: via comando e
        domanda, il messaggio resta. Ripetuto (un secondo tocco, o dopo un errore da riprovare) fa
        di nuovo solo ciò che serve: dimenticare non cambia più nulla, cancellare salta ciò che non
        c'è più."""
        _, answer, target, command = (data.split(":") + [""] * 4)[:4]
        asked = message.get("message_id")
        known = self.journal.of_message(chat_id, int(target)) if chat_id is not None and target.isdigit() else None
        if (known is None or known.lane != "acquisition" or not command.isdigit() or asked is None
                or answer not in ("yes", "no")):
            with contextlib.suppress(TelegramError):
                await self.telegram.answer_button(query.get("id"), t["nothing_to_forget"])
            if chat_id is not None and asked is not None:
                with contextlib.suppress(TelegramError):
                    await self.telegram.remove_button(chat_id, asked)
            return
        target, command = int(target), int(command)
        if answer == "no":
            with contextlib.suppress(TelegramError):
                await self.telegram.answer_button(query.get("id"), t["kept"])
            try:
                await self.telegram.delete_messages(chat_id, [command, asked])
            except TelegramError:
                with contextlib.suppress(TelegramError):
                    await self.telegram.remove_button(chat_id, asked)
            log.info("messaggio da dimenticare: l'utente lo tiene")
            return
        self.journal.forget(chat_id, target)
        gone, changed = self.memory.forget(chat_id, target)
        self.memory.scrub()
        self.wake["meaning"].set()
        self.wake["places"].set()
        log.info("messaggio dimenticato su richiesta: %d elementi tolti, %d cambiati", len(gone), len(changed))
        with contextlib.suppress(TelegramError):
            await self.telegram.answer_button(query.get("id"), t["forgotten"])
        sent = _message(known.update).get("date")
        too_old = sent is None or self.clock() - sent > FORGET_WINDOW
        mine = self.journal.replies_to(chat_id, target)
        doomed = [command] + ([] if too_old else [target, asked]) + [i for i in mine if i != asked]
        hello = self._voice(known)[1]
        note = t["forgotten_too_old"] if too_old else None
        try:
            await self.telegram.delete_messages(chat_id, doomed)
        except TelegramError as err:
            if not err.permanent:
                raise  # si riprova il tocco: dimenticare non cambia più nulla, cancellare sì
            log.warning("messaggio dimenticato ma non tolto dalla chat: %s", err)
            note = note or t["forgotten_still_here"]
        if note:
            with contextlib.suppress(TelegramError):
                await self.telegram.edit_text(chat_id, asked, f"{hello}, {note}")

    # --- la pulizia delle fonti sparite ---

    def _cleanings(self):
        """Le pulizie in corso: i tocchi che aspettano le riletture, con ciò che hanno chiesto
        (chat, messaggio della domanda, elementi da ricontrollare, e l'esito appena c'è)."""
        return [(e, e.interpretation["cleaning"]) for e in self.journal.pending("commands", ACTIVE)
                if "callback_query" in e.update and (e.interpretation or {}).get("cleaning")]

    def _cleaning(self, chat_id):
        return any(work["chat"] == chat_id for _, work in self._cleanings())

    def _rechecked(self):
        """Gli elementi che una pulizia sta facendo ricontrollare: come va lo dirà lei."""
        return {item_id for _, work in self._cleanings() for item_id in work["ids"]}

    async def _clean(self, entry, query, chat_id, message, t, data):
        """La pulizia delle fonti sparite, dal pulsante sotto il bilancio. Riguarda solo i link la
        cui fonte non c'è più e che non hanno parole dell'utente (memory.gone). ask: sazed dice
        quanti sono e chiede conferma. yes: tornano da leggere per un ultimo controllo, e questo
        tocco resta in attesa (True) finché la corsia di lettura li ha riguardati tutti; allora
        quelli ancora spariti escono da coppermind e sazed dice com'è andata, in risposta alla sua
        domanda. no: restano, e la domanda sparisce. Ciò che si è chiesto e l'esito si annotano nel
        registro: dopo un arresto si riprende da lì, e il conto si dice una volta sola."""
        work = (entry.interpretation or {}).get("cleaning")
        hello = t["hello"]((query.get("from") or {}).get("first_name"))
        if work is not None:
            return await self._clean_up(entry, t, hello, work)
        asked, answer = message.get("message_id"), data.removeprefix("clean:")
        if chat_id is None or asked is None or answer not in ("ask", "yes", "no"):
            with contextlib.suppress(TelegramError):
                await self.telegram.answer_button(query.get("id"), t["nothing_gone"])
            return False
        if answer == "no":
            with contextlib.suppress(TelegramError):
                await self.telegram.answer_button(query.get("id"), t["clean_kept"])
            try:
                await self.telegram.delete_messages(chat_id, [asked])
            except TelegramError:
                with contextlib.suppress(TelegramError):
                    await self.telegram.remove_button(chat_id, asked)
            return False
        if self._cleaning(chat_id):
            with contextlib.suppress(TelegramError):
                await self.telegram.answer_button(query.get("id"), t["cleaning_already"])
            if answer == "yes":
                with contextlib.suppress(TelegramError):
                    await self.telegram.remove_button(chat_id, asked)
            return False
        found = self.memory.gone(chat_id)
        if answer == "ask":
            with contextlib.suppress(TelegramError):
                await self.telegram.answer_button(query.get("id"), t["clean_counted"](len(found)) if found
                                                  else t["nothing_gone"])
            if found and entry.reply_message_id is None:  # non due volte, dopo un arresto
                reply_id = await self.telegram.send_message(
                    chat_id, f"{hello}, {t['clean_ask'](len(found))}", reply_to=asked,
                    buttons=((t["clean_yes"], "clean:yes"), (t["clean_no"], "clean:no")))
                self.journal.set_reply(entry.update_id, reply_id)
            return False
        with self.journal.transaction():  # ciò che si ricontrolla e chi lo aspetta, insieme
            ids = [i.id for i in found if self.memory.read_again(i.id, chat_id, gone=True)]
            if ids:
                self.journal.set_interpretation(entry.update_id, {"cleaning": {"chat": chat_id, "asked": asked,
                                                                               "ids": ids}})
        with contextlib.suppress(TelegramError):
            await self.telegram.answer_button(query.get("id"), t["cleaning"](len(ids)) if ids else t["nothing_gone"])
        if not ids:
            with contextlib.suppress(TelegramError):
                await self.telegram.remove_button(chat_id, asked)
            return False
        log.info("pulizia: %d fonti sparite da ricontrollare, come chiesto dall'utente", len(ids))
        with contextlib.suppress(TelegramError):
            await self.telegram.edit_text(chat_id, asked, f"{hello}, {t['clean_started'](len(ids))}")
        self.wake["reading"].set()
        self.journal.hold(entry.update_id, TAP_POLL)
        return True

    async def _clean_up(self, entry, t, hello, work):
        """Una pulizia in attesa: finché una rilettura manca si aspetta ancora; poi ciò che è ancora
        sparito esce da coppermind (con l'esito annotato nella stessa transazione) e sazed lo dice."""
        chat_id, result = work["chat"], work.get("result")
        if result is None:
            items = [i for i in map(self.memory.get, work["ids"]) if i is not None]
            if any(i.extraction == "pending" for i in items):
                self.journal.hold(entry.update_id, TAP_POLL)
                return True
            back = [i for i in items if i.extraction in ("complete", "partial")]
            with self.journal.transaction():
                left = self.memory.let_go(chat_id, work["ids"])
                result = {"gone": len(left), "back": len(back),
                          "unsure": sum(i.extraction == "failed" for i in items)}
                self.journal.set_interpretation(entry.update_id, {"cleaning": {**work, "result": result}})
            log.info("pulizia: %d fonti sparite tolte, %d rispondono di nuovo, %d non controllate",
                     result["gone"], result["back"], result["unsure"])
            for item in back:  # di nuovo leggibile: sul suo messaggio torna 👍
                await self._react(item.chat_id, item.message_id, self.reactions.received)
        await self.telegram.send_message(chat_id, f"{hello}, {t['clean_done'](**result)}", reply_to=work["asked"])
        return False

    def _voice(self, entry):
        """I testi nella lingua di chi scrive, e il saluto con il suo nome preso da Telegram."""
        sender = _message(entry.update).get("from") or {}
        t = messages_for(self.language, sender.get("language_code"))
        return t, t["hello"](sender.get("first_name"))

    async def _react(self, chat_id, message_id, emoji):
        if chat_id is None or message_id is None or message_id < 0:  # negativo: importato, non è in chat
            return
        try:
            await self.telegram.set_reaction(chat_id, message_id, emoji)
        except TelegramError as err:
            log.warning("reazione %s non impostata sul messaggio %s: %s", emoji, message_id, err)

    @contextlib.asynccontextmanager
    async def _typing(self, chat_id):
        """"Sta scrivendo..." finché il lavoro dura: Telegram lo mostra per 5 secondi al massimo."""
        with contextlib.suppress(TelegramError):
            await self.telegram.send_typing(chat_id)

        async def keep_typing():
            while True:
                await asyncio.sleep(self.typing_interval)
                with contextlib.suppress(TelegramError):
                    await self.telegram.send_typing(chat_id)
        task = asyncio.create_task(keep_typing())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _summary(meaning):
    """Che cosa ha capito Claude, senza le parole dell'utente: per i log."""
    parts = [name for name, present in (("nota", meaning.note), ("commento", meaning.comment),
                                        ("domanda", meaning.question),
                                        ("lettura completa", meaning.read_in_full or meaning.read_in_full_named))
             if present]
    return ", ".join(parts) or "niente da custodire nelle parole"
