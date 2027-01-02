"""Registro locale degli ingressi: ogni messaggio ricevuto dal Worker, con il suo stato.

Vive nello stesso database di coppermind, sulla stessa connessione (db): un salvataggio in
coppermind e il cambio di stato del messaggio stanno in una sola transaction(). Un messaggio
si conferma al Worker solo dopo che record() è tornato: a quel punto è scritto su disco (WAL
con synchronous=FULL) e sopravvive a un arresto improvviso. Il registro è idempotente
sull'update_id di Telegram.

Stati, nell'ordine: received → read → saved → answered → done; failed da qualunque stato non
finale. Uno stato può solo avanzare: dopo un arresto si riprende da quello registrato.
L'interpretazione del modello si annota appena arriva (set_interpretation): dopo un arresto si
riusa quella, senza chiederla una seconda volta. Lo stesso vale per gli indirizzi veri dei link
brevi (set_links) e per il testo della risposta (set_reply), che serve a tenere il filo della
conversazione (recent), con i file che la risposta rimanda dopo di sé (send_back).

Un messaggio mandato per sbaglio si dimentica (forget): tutte le sue versioni restano, segnate
con forgotten_at, ma escono dal filo e dal bilancio, e un tentativo ancora in corso non cambia
più il loro stato. Restano solo per riconoscere un doppione o una modifica, che nasce già
dimenticata: del messaggio si tengono numeri, data, chat e mittente (BARE), e si cancellano
parole, file, interpretazione, link, risposta ed errori (EMPTIED), anche quelli che un tentativo
in corso proverebbe a scrivere dopo. Telegram ne mette una copia in ogni messaggio che lo cita
(reply_to_message, con il brano citato in quote; anche nel messaggio di un pulsante, come la
domanda di /dimentica): anche quelle copie restano BARE, nel registro e in ciò che arriva dopo
(_strip). I messaggi di sazed in risposta a uno dell'utente si annotano (note_sent), per
toglierli dalla chat insieme a lui.
"""

import json
import time
from dataclasses import dataclass

from .coppermind import connect, transaction

STATES = ("received", "read", "saved", "answered", "done", "failed")
FINAL = ("done", "failed")
LANES = ("commands", "acquisition")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS inbox (
  update_id        INTEGER PRIMARY KEY,
  queue_id         INTEGER NOT NULL,
  received_at      REAL    NOT NULL,
  chat_id          INTEGER,
  message_id       INTEGER,
  lane             TEXT    NOT NULL CHECK (lane IN {LANES}),
  state            TEXT    NOT NULL CHECK (state IN {STATES}),
  attempts         INTEGER NOT NULL DEFAULT 0,
  next_attempt_at  REAL    NOT NULL,
  last_error       TEXT,
  reply_message_id INTEGER,
  updated_at       REAL    NOT NULL,
  payload          TEXT    NOT NULL,
  interpretation   TEXT,
  links            TEXT,
  reply_text       TEXT,
  send_back        TEXT,
  unknown          TEXT,
  reply_parts      INTEGER NOT NULL DEFAULT 1,  -- una risposta lunga va in più messaggi: quanti ne sono partiti
  forgotten_at     REAL                         -- l'utente ha chiesto di dimenticarlo: come se non fosse arrivato
);
CREATE INDEX IF NOT EXISTS inbox_due ON inbox (lane, state, next_attempt_at);
CREATE INDEX IF NOT EXISTS inbox_chat ON inbox (chat_id, received_at);

-- I messaggi di sazed in risposta a uno dell'utente (reply_to), per toglierli dalla chat con lui.
CREATE TABLE IF NOT EXISTS replies (
  chat_id     INTEGER NOT NULL,
  message_id  INTEGER NOT NULL,
  reply_to    INTEGER NOT NULL,
  sent_at     REAL    NOT NULL,
  PRIMARY KEY (chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS replies_to ON replies (chat_id, reply_to);
"""

# Telegram lascia cancellare un messaggio solo per 48 ore: dopo, le risposte annotate non servono più.
DELETE_WINDOW = 48 * 3600

# I messaggi di una chat (?), ciascuno nella sua ultima versione: una modifica crea un altro ingresso.
LATEST = ("i.lane = 'acquisition' AND i.chat_id = ? AND i.message_id IS NOT NULL AND i.forgotten_at IS NULL"
          " AND i.update_id = ("
          "SELECT update_id FROM inbox WHERE chat_id = i.chat_id AND message_id = i.message_id"
          " ORDER BY received_at DESC, update_id DESC LIMIT 1)")

# L'album di cui un messaggio fa parte: Telegram dà lo stesso media_group_id ai file mandati insieme.
ALBUM = "json_extract(payload, '$.message.media_group_id')"

# Di un messaggio dimenticato restano solo questi campi: bastano a riconoscerlo e a salutare chi
# l'ha scritto (nome e lingua) se il Sì va ripetuto. E queste colonne si svuotano.
BARE = ("message_id", "date", "edit_date", "chat", "from")
EMPTIED = ("interpretation", "links", "reply_text", "send_back", "unknown", "last_error")

# Colonne aggiunte dopo la prima versione: i registri di prima le ricevono all'avvio.
ADDED = {"interpretation": "TEXT", "links": "TEXT", "reply_text": "TEXT", "send_back": "TEXT", "unknown": "TEXT",
         "reply_parts": "INTEGER NOT NULL DEFAULT 1", "forgotten_at": "REAL"}


class JournalError(Exception):
    """Operazione non ammessa sul registro (per esempio uno stato che torna indietro)."""


@dataclass(frozen=True)
class Entry:
    update_id: int
    queue_id: int
    received_at: float
    chat_id: int
    message_id: int
    lane: str
    state: str
    attempts: int
    next_attempt_at: float
    last_error: str
    reply_message_id: int
    update: dict
    interpretation: dict | None
    links: dict | None = None        # link breve → indirizzo vero
    reply_text: str | None = None
    send_back: tuple = ()            # gli elementi di cui la risposta rimanda il messaggio originale
    unknown: dict | None = None      # elementi letti senza capirne nulla, prima che le parole fossero salvate
    reply_parts: int = 1             # i messaggi della risposta già partiti, se è lunga


class Journal:
    def __init__(self, path, clock=time.time):
        self.clock = clock
        self.db = connect(path)
        existing = {r["name"] for r in self.db.execute("PRAGMA table_info(inbox)")}
        for column, kind in ADDED.items() if existing else ():
            if column not in existing:
                self.db.execute(f"ALTER TABLE inbox ADD COLUMN {column} {kind}")  # registri di prima
        self.db.executescript(SCHEMA)
        with self.transaction():  # i messaggi dimenticati prima che il registro li svuotasse, e le loro copie
            self._empty("forgotten_at IS NOT NULL", ())
            self._strip_copies({(r[0], r[1]) for r in self.db.execute(
                "SELECT chat_id, message_id FROM inbox WHERE lane = 'acquisition' AND forgotten_at IS NOT NULL")})

    def close(self):
        self.db.close()

    def transaction(self):
        """Una transazione sul database del registro, che è anche quello di coppermind."""
        return transaction(self.db)

    def record(self, queue_id, update, lane):
        """Registra un messaggio arrivato dal Worker. True se è nuovo, False se c'era già."""
        if lane not in LANES:
            raise JournalError(f"corsia sconosciuta: {lane}")
        msg = update.get("message") or update.get("edited_message") or {}
        now = self.clock()
        with self.transaction():
            forgotten = {ref for ref in _quoted(update) if self._is_forgotten(*ref)}
            if forgotten:  # cita un messaggio dimenticato: la copia non entra nel registro
                update = json.loads(json.dumps(update))
                _strip(update, forgotten)
            cur = self.db.execute(
                "INSERT OR IGNORE INTO inbox (update_id, queue_id, received_at, chat_id, message_id,"
                " lane, state, next_attempt_at, updated_at, payload)"
                " VALUES (?, ?, ?, ?, ?, ?, 'received', ?, ?, ?)",
                (update["update_id"], queue_id, now, (msg.get("chat") or {}).get("id"),
                 msg.get("message_id"), lane, now, now, json.dumps(update, ensure_ascii=False)),
            )
            if cur.rowcount == 1 and lane == "acquisition" and self.db.execute(
                    "SELECT 1 FROM inbox WHERE lane = 'acquisition' AND chat_id = ? AND message_id = ?"
                    " AND forgotten_at IS NOT NULL LIMIT 1",
                    ((msg.get("chat") or {}).get("id"), msg.get("message_id"))).fetchone():
                # una modifica di un messaggio dimenticato: nasce dimenticata, senza contenuto
                self.db.execute("UPDATE inbox SET forgotten_at = ?, state = 'done' WHERE update_id = ?",
                                (now, update["update_id"]))
                self._empty("update_id = ?", (update["update_id"],))
        return cur.rowcount == 1

    def get(self, update_id):
        row = self.db.execute("SELECT * FROM inbox WHERE update_id = ?", (update_id,)).fetchone()
        return _entry(row) if row else None

    def due(self, lane, limit=1, states=None):
        """Gli elementi non finali di una corsia da lavorare adesso, in ordine di arrivo; con
        states, solo quelli in uno di questi stati. limit=None li restituisce tutti."""
        where, params = _states(states)
        rows = self.db.execute(
            f"SELECT * FROM inbox WHERE lane = ? AND state NOT IN ('done', 'failed'){where}"
            " AND next_attempt_at <= ? ORDER BY received_at, update_id LIMIT ?",
            (lane, *params, self.clock(), -1 if limit is None else limit),
        ).fetchall()
        return [_entry(r) for r in rows]

    def pending(self, lane, states):
        """Tutti gli elementi di una corsia in questi stati, anche quelli che aspettano un
        tentativo, in ordine di arrivo."""
        where, params = _states(states)
        rows = self.db.execute(f"SELECT * FROM inbox WHERE lane = ?{where} ORDER BY received_at, update_id",
                               (lane, *params)).fetchall()
        return [_entry(r) for r in rows]

    def recent(self, chat_id, before, since, limit):
        """I messaggi della chat arrivati prima di before e non prima di since, i più vicini
        per primi, al massimo limit: il filo della conversazione."""
        rows = self.db.execute(
            "SELECT * FROM inbox WHERE chat_id = ? AND lane = 'acquisition' AND forgotten_at IS NULL"
            " AND received_at < ? AND received_at >= ? ORDER BY received_at DESC, update_id DESC LIMIT ?",
            (chat_id, before, since, limit)).fetchall()
        return [_entry(r) for r in rows]

    def chats(self):
        """Le chat da cui sono arrivati messaggi da custodire: di norma una, quella dell'utente."""
        return [r[0] for r in self.db.execute("SELECT DISTINCT chat_id FROM inbox WHERE lane = 'acquisition'"
                                              " AND chat_id IS NOT NULL ORDER BY chat_id")]

    def of_message(self, chat_id, message_id):
        """L'ultimo ingresso di un messaggio (una modifica ne crea un altro), o None."""
        row = self.db.execute(
            "SELECT * FROM inbox WHERE chat_id = ? AND message_id = ? ORDER BY received_at DESC LIMIT 1",
            (chat_id, message_id)).fetchone()
        return _entry(row) if row else None

    def album(self, chat_id, message_id):
        """I messaggi mandati insieme a questo, lui compreso (un album di Telegram: foto, video o
        documenti scelti insieme arrivano come messaggi separati con lo stesso segno), ciascuno nel
        suo ultimo ingresso e in ordine di numero; nessuno se è stato mandato da solo. Il segno
        dell'album sta nel messaggio com'è arrivato la prima volta (una modifica può non ripeterlo);
        uno dimenticato non ne fa più parte, perché di lui quel segno non resta."""
        mark = self.db.execute(  # fra le versioni del messaggio, quella che lo porta
            f"SELECT MAX({ALBUM}) FROM inbox WHERE chat_id = ? AND message_id = ? AND lane = 'acquisition'",
            (chat_id, message_id)).fetchone()[0]
        if mark is None:
            return []
        together = self.db.execute(
            f"SELECT DISTINCT message_id FROM inbox WHERE chat_id = ? AND lane = 'acquisition' AND {ALBUM} = ?"
            f" ORDER BY message_id", (chat_id, mark)).fetchall()
        return [self.of_message(chat_id, r[0]) for r in together]

    def newer(self, entry):
        """True se dello stesso messaggio è arrivata una versione più recente (una modifica, che
        Telegram numera dopo): è lei a dire che cosa custodire, e questa non scrive più nulla."""
        if entry.chat_id is None or entry.message_id is None:
            return False
        return self.db.execute(
            "SELECT 1 FROM inbox WHERE lane = ? AND chat_id = ? AND message_id = ? AND update_id > ? LIMIT 1",
            (entry.lane, entry.chat_id, entry.message_id, entry.update_id)).fetchone() is not None

    def answered_before(self, entry):
        """True se sazed ha già risposto a un'altra versione dello stesso messaggio."""
        if entry.chat_id is None or entry.message_id is None:
            return False
        return self.db.execute(
            "SELECT 1 FROM inbox WHERE lane = ? AND chat_id = ? AND message_id = ? AND update_id != ?"
            " AND reply_message_id IS NOT NULL LIMIT 1",
            (entry.lane, entry.chat_id, entry.message_id, entry.update_id)).fetchone() is not None

    def forget(self, chat_id, message_id):
        """L'utente chiede di dimenticare un suo messaggio: tutte le versioni si chiudono (quelle
        in errore restano tali) e perdono il contenuto, e da qui in poi nessun tentativo cambia il
        loro stato né vi scrive. Rifatto non cambia nulla. False se il messaggio non è fra quelli
        custoditi (comandi esclusi)."""
        now = self.clock()
        where, params = "lane = 'acquisition' AND chat_id = ? AND message_id = ?", (chat_id, message_id)
        with self.transaction():
            cur = self.db.execute(
                "UPDATE inbox SET forgotten_at = COALESCE(forgotten_at, ?),"
                " state = CASE WHEN state IN ('done', 'failed') THEN state ELSE 'done' END,"
                f" updated_at = ? WHERE {where}", (now, now, *params))
            self._empty(where, params)
            if cur.rowcount:
                self._strip_copies({(chat_id, message_id)})
        return cur.rowcount > 0

    def _strip_copies(self, refs):
        """Nei messaggi registrati, le copie dei messaggi refs ((chat, message_id)) che li citano
        restano BARE. Va chiamato in una transazione."""
        if not refs:
            return
        rows = self.db.execute("SELECT update_id, payload FROM inbox WHERE payload LIKE '%\"reply_to_message\"%'"
                               " OR payload LIKE '%\"pinned_message\"%'").fetchall()
        for row in rows:
            update = json.loads(row["payload"])
            if _strip(update, refs):
                self.db.execute("UPDATE inbox SET payload = ? WHERE update_id = ?",
                                (json.dumps(update, ensure_ascii=False), row["update_id"]))

    def _empty(self, where, params):
        """Le righe dimenticate fra quelle scelte (where) perdono il contenuto: del messaggio resta
        BARE, le colonne EMPTIED si svuotano. Va chiamato in una transazione."""
        rows = self.db.execute(f"SELECT update_id, payload, {', '.join(EMPTIED)} FROM inbox"
                               f" WHERE ({where}) AND forgotten_at IS NOT NULL", params).fetchall()
        emptied = ", ".join(f"{column} = NULL" for column in EMPTIED)
        for row in rows:
            bare = _bare(row["payload"])
            if bare != row["payload"] or any(row[column] is not None for column in EMPTIED):
                self.db.execute(f"UPDATE inbox SET payload = ?, {emptied} WHERE update_id = ?",
                                (bare, row["update_id"]))

    def forgotten(self, entry):
        """True se l'utente ha chiesto di dimenticare il messaggio di questo ingresso."""
        return self._is_forgotten(entry.chat_id, entry.message_id)

    def forgotten_message(self, chat_id, message_id):
        """True se l'utente ha chiesto di dimenticare quel suo messaggio."""
        return self._is_forgotten(chat_id, message_id)

    def _is_forgotten(self, chat_id, message_id):
        if chat_id is None or message_id is None:
            return False
        return self.db.execute(
            "SELECT 1 FROM inbox WHERE lane = 'acquisition' AND chat_id = ? AND message_id = ?"
            " AND forgotten_at IS NOT NULL LIMIT 1", (chat_id, message_id)).fetchone() is not None

    def kept(self, chat_id, message_id):
        """Gli ingressi di un messaggio custodito e non dimenticato, dal primo: [] se non c'è."""
        rows = self.db.execute(
            "SELECT * FROM inbox WHERE lane = 'acquisition' AND chat_id = ? AND message_id = ?"
            " AND forgotten_at IS NULL ORDER BY received_at, update_id", (chat_id, message_id)).fetchall()
        return [_entry(r) for r in rows]

    def note_sent(self, chat_id, message_id, reply_to):
        """sazed ha mandato message_id in risposta al messaggio reply_to dell'utente."""
        if reply_to is None:
            return
        now = self.clock()
        with self.transaction():
            self.db.execute("INSERT OR IGNORE INTO replies (chat_id, message_id, reply_to, sent_at) VALUES (?, ?, ?, ?)",
                            (chat_id, message_id, reply_to, now))
            self.db.execute("DELETE FROM replies WHERE sent_at < ?", (now - DELETE_WINDOW,))

    def replies_to(self, chat_id, message_id):
        """I messaggi di sazed in risposta a quel messaggio, ancora cancellabili (le ultime 48 ore):
        quelli annotati e le prime parti delle risposte registrate (di un messaggio arrivato nelle
        ultime 48 ore: la risposta segue di poco, e updated_at cambia anche quando lo si dimentica)."""
        since = self.clock() - DELETE_WINDOW
        ids = {r[0] for r in self.db.execute(
            "SELECT message_id FROM replies WHERE chat_id = ? AND reply_to = ? AND sent_at >= ?",
            (chat_id, message_id, since))}
        ids |= {r[0] for r in self.db.execute(
            "SELECT reply_message_id FROM inbox WHERE chat_id = ? AND message_id = ? AND reply_message_id IS NOT NULL"
            " AND received_at >= ?", (chat_id, message_id, since))}
        return sorted(ids)

    def of_reply(self, chat_id, message_id):
        """L'ingresso a cui sazed ha risposto con quel messaggio, o None: l'utente che risponde a
        sazed parla di ciò a cui sazed rispondeva."""
        row = self.db.execute(
            "SELECT * FROM inbox WHERE chat_id = ? AND reply_message_id = ? ORDER BY received_at DESC LIMIT 1",
            (chat_id, message_id)).fetchone()
        return _entry(row) if row else None

    def advance(self, update_id, state, reply_message_id=None):
        """Porta un elemento a uno stato successivo. Uno stato non torna mai indietro."""
        if state not in STATES or state == "failed":
            raise JournalError(f"stato non ammesso per advance: {state}")
        with self.transaction():
            if self._forgotten(update_id):
                return  # dimenticato mentre lo si elaborava: resta chiuso
            current = self._state(update_id)
            if STATES.index(state) <= STATES.index(current) or current in FINAL:
                raise JournalError(f"{update_id}: da {current} non si va a {state}")
            self.db.execute(
                "UPDATE inbox SET state = ?, reply_message_id = COALESCE(?, reply_message_id),"
                " last_error = NULL, updated_at = ? WHERE update_id = ?",
                (state, reply_message_id, self.clock(), update_id),
            )

    def set_reply_parts(self, update_id, parts):
        """Annota che della risposta sono partiti parts messaggi."""
        with self.transaction():
            self.db.execute("UPDATE inbox SET reply_parts = ?, updated_at = ? WHERE update_id = ?",
                            (parts, self.clock(), update_id))

    def set_reply(self, update_id, reply_message_id, text=None, send_back=()):
        """Annota il message_id della risposta appena Telegram lo restituisce, il suo testo e gli
        elementi di cui rimanda il messaggio originale."""
        with self.transaction():
            self.db.execute(  # di un messaggio dimenticato si annota solo il numero della risposta
                "UPDATE inbox SET reply_message_id = ?,"
                " reply_text = CASE WHEN forgotten_at IS NULL THEN COALESCE(?, reply_text) END,"
                " send_back = CASE WHEN forgotten_at IS NULL THEN COALESCE(?, send_back) END,"
                " updated_at = ? WHERE update_id = ?",
                (reply_message_id, text, json.dumps(list(send_back)) if send_back else None, self.clock(),
                 update_id),
            )

    def add_unknown(self, update_id, item_id, reason):
        """Un elemento del messaggio di cui non si capisce nulla, letto prima che le parole del
        messaggio fossero salvate: l'avviso lo decide l'ingresso, quando sa se l'utente ha scritto
        qualcosa."""
        with self.transaction():
            row = self.db.execute("SELECT unknown FROM inbox WHERE update_id = ?", (update_id,)).fetchone()
            unknown = dict(json.loads(row["unknown"]) if row and row["unknown"] else {}, **{str(item_id): reason})
            self.db.execute("UPDATE inbox SET unknown = ?, updated_at = ? WHERE update_id = ? AND forgotten_at IS NULL",
                            (json.dumps(unknown), self.clock(), update_id))

    def set_links(self, update_id, links):
        """Annota gli indirizzi veri dei link brevi del messaggio (link breve → indirizzo)."""
        with self.transaction():
            self.db.execute("UPDATE inbox SET links = ?, updated_at = ? WHERE update_id = ? AND forgotten_at IS NULL",
                            (json.dumps(links, ensure_ascii=False), self.clock(), update_id))

    def set_interpretation(self, update_id, interpretation):
        """Annota ciò che il modello ha capito del messaggio, come dizionario JSON."""
        with self.transaction():
            self.db.execute(
                "UPDATE inbox SET interpretation = ?, updated_at = ? WHERE update_id = ? AND forgotten_at IS NULL",
                (json.dumps(interpretation, ensure_ascii=False), self.clock(), update_id),
            )

    def next_attempt(self, lane, states=None):
        """L'istante del prossimo tentativo in programma nella corsia (con states, fra gli
        elementi in quegli stati), o None se non c'è nulla."""
        where, params = _states(states)
        row = self.db.execute(
            f"SELECT MIN(next_attempt_at) FROM inbox WHERE lane = ? AND state NOT IN ('done', 'failed'){where}",
            (lane, *params)).fetchone()
        return row[0]

    def retry_later(self, update_id, error, delays, min_delay=0):
        """Un tentativo è fallito: si riprova dopo l'attesa successiva, o l'elemento fallisce.

        min_delay allunga l'attesa quando chi ha rifiutato ha chiesto di aspettare (429).
        Restituisce lo stato risultante: quello di prima se si riproverà, "failed" se le
        attese sono finite.
        """
        with self.transaction():
            if self._forgotten(update_id):
                return "done"
            current = self._state(update_id)
            if current in FINAL:
                raise JournalError(f"{update_id}: è già {current}")
            attempts = self.db.execute(
                "SELECT attempts FROM inbox WHERE update_id = ?", (update_id,)).fetchone()[0] + 1
            now = self.clock()
            if attempts > len(delays):
                state, next_at = "failed", now
            else:
                state, next_at = current, now + max(delays[attempts - 1], min_delay or 0)
            self.db.execute(
                "UPDATE inbox SET attempts = ?, state = ?, next_attempt_at = ?, last_error = ?,"
                " updated_at = ? WHERE update_id = ?",
                (attempts, state, next_at, str(error)[:500], now, update_id),
            )
        return state

    def hold(self, update_id, seconds):
        """Un elemento che aspetta qualcosa che non dipende da lui (delle riletture): lo si riguarda
        fra seconds secondi, senza contare un tentativo né annotare un errore."""
        with self.transaction():
            now = self.clock()
            self.db.execute("UPDATE inbox SET next_attempt_at = ?, updated_at = ? WHERE update_id = ?"
                            " AND state NOT IN ('done', 'failed')", (now + seconds, now, update_id))

    def postpone(self, update_id, seconds, error):
        """Rimanda un elemento senza contare un tentativo: il problema non è suo (per esempio
        un token rifiutato), e non deve fargli consumare le attese."""
        with self.transaction():
            if self._forgotten(update_id):
                return
            if self._state(update_id) in FINAL:
                raise JournalError(f"{update_id}: è già finale")
            now = self.clock()
            self.db.execute(
                "UPDATE inbox SET next_attempt_at = ?, last_error = ?, updated_at = ? WHERE update_id = ?",
                (now + seconds, str(error)[:500], now, update_id),
            )

    def fail(self, update_id, error):
        """Errore definitivo (per esempio Telegram rifiuta in modo permanente): niente tentativi."""
        with self.transaction():
            if self._forgotten(update_id):
                return
            current = self._state(update_id)
            if current in FINAL:
                raise JournalError(f"{update_id}: è già {current}")
            self.db.execute(
                "UPDATE inbox SET state = 'failed', attempts = attempts + 1, last_error = ?,"
                " updated_at = ? WHERE update_id = ?",
                (str(error)[:500], self.clock(), update_id),
            )

    def balance(self, chat_id):
        """I messaggi della chat (non i comandi né i tocchi sui pulsanti), ciascuno nell'ultima
        versione se è stato modificato, contati per stato."""
        rows = self.db.execute(f"SELECT state, COUNT(*) FROM inbox AS i WHERE {LATEST} GROUP BY state",
                               (chat_id,)).fetchall()
        counts = {state: 0 for state in STATES}
        counts.update({state: n for state, n in rows})
        return counts

    def set_aside(self, chat_id, limit=None):
        """I messaggi della chat messi da parte dopo i tentativi, i più recenti per primi."""
        rows = self.db.execute(f"SELECT * FROM inbox AS i WHERE {LATEST} AND state = 'failed'"
                               " ORDER BY received_at DESC, update_id DESC LIMIT ?",
                               (chat_id, -1 if limit is None else limit)).fetchall()
        return [_entry(r) for r in rows]

    def reopen(self, update_id, chat_id):
        """Un messaggio in errore della chat chat_id, che l'utente chiede di riprovare, torna da
        elaborare da capo, con i tentativi azzerati: ogni passo è idempotente (l'interpretazione
        annotata si riusa, una risposta già mandata non si rimanda). False se non è in errore."""
        with self.transaction():
            row = self.db.execute("SELECT state, chat_id, forgotten_at FROM inbox WHERE update_id = ?",
                                  (update_id,)).fetchone()
            if row is None or row["state"] != "failed" or row["chat_id"] != chat_id or row["forgotten_at"]:
                return False
            now = self.clock()
            self.db.execute("UPDATE inbox SET state = 'received', attempts = 0, next_attempt_at = ?, last_error = NULL,"
                            " updated_at = ? WHERE update_id = ?", (now, now, update_id))
        return True

    def counts(self, lane=None):
        """Quanti elementi per stato, in tutto o in una corsia, per /stato."""
        if lane is None:
            rows = self.db.execute("SELECT state, COUNT(*) AS n FROM inbox GROUP BY state").fetchall()
        else:
            rows = self.db.execute(
                "SELECT state, COUNT(*) AS n FROM inbox WHERE lane = ? GROUP BY state", (lane,)).fetchall()
        found = {r["state"]: r["n"] for r in rows}
        return {state: found.get(state, 0) for state in STATES}

    def _forgotten(self, update_id):
        row = self.db.execute("SELECT forgotten_at FROM inbox WHERE update_id = ?", (update_id,)).fetchone()
        return row is not None and row[0] is not None

    def _state(self, update_id):
        row = self.db.execute("SELECT state FROM inbox WHERE update_id = ?", (update_id,)).fetchone()
        if row is None:
            raise JournalError(f"{update_id} non è nel registro")
        return row[0]


def _states(states):
    if states is None:
        return "", ()
    return f" AND state IN ({', '.join('?' * len(states))})", tuple(states)


def _quoted(node):
    """I messaggi (chat, message_id) citati dentro un update: quelli a cui un messaggio risponde
    e quelli fissati, anche nel messaggio di un pulsante."""
    found = set()
    if isinstance(node, list):
        for value in node:
            found |= _quoted(value)
    elif isinstance(node, dict):
        for key in ("reply_to_message", "pinned_message"):
            inner = node.get(key)
            if isinstance(inner, dict):
                found.add(((inner.get("chat") or {}).get("id"), inner.get("message_id")))
        for value in node.values():
            found |= _quoted(value)
    return found


def quotes(update, refs):
    """True se l'update tiene ancora una copia intera di uno dei messaggi refs ((chat, message_id)),
    che _strip ridurrebbe; l'update non cambia."""
    return _strip(json.loads(json.dumps(update)), refs)


def _strip(node, refs):
    """Le copie dei messaggi refs ((chat, message_id)) citate dentro un update restano BARE, e il
    brano citato (quote) di chi risponde loro se ne va. True se ha tolto qualcosa."""
    changed = False
    if isinstance(node, list):
        for value in node:
            changed = _strip(value, refs) or changed
    elif isinstance(node, dict):
        for key in ("reply_to_message", "pinned_message"):
            inner = node.get(key)
            if isinstance(inner, dict) and ((inner.get("chat") or {}).get("id"), inner.get("message_id")) in refs:
                bare = {k: v for k, v in inner.items() if k in BARE}
                if bare != inner:
                    node[key], changed = bare, True
                if key == "reply_to_message" and "quote" in node:
                    del node["quote"]
                    changed = True
        for value in node.values():
            changed = _strip(value, refs) or changed
    return changed


def _bare(payload):
    """Di un messaggio dimenticato, ciò che resta dell'update di Telegram: i campi BARE."""
    update = json.loads(payload)
    bare = {"update_id": update.get("update_id")}
    for key in ("message", "edited_message"):
        if isinstance(update.get(key), dict):
            bare[key] = {k: v for k, v in update[key].items() if k in BARE}
    return json.dumps(bare, ensure_ascii=False)


def _entry(row):
    return Entry(
        update_id=row["update_id"], queue_id=row["queue_id"], received_at=row["received_at"],
        chat_id=row["chat_id"],
        message_id=row["message_id"], lane=row["lane"], state=row["state"],
        attempts=row["attempts"], next_attempt_at=row["next_attempt_at"],
        last_error=row["last_error"], reply_message_id=row["reply_message_id"],
        update=json.loads(row["payload"]),
        interpretation=json.loads(row["interpretation"]) if row["interpretation"] else None,
        links=json.loads(row["links"]) if row["links"] else None, reply_text=row["reply_text"],
        send_back=tuple(json.loads(row["send_back"])) if row["send_back"] else (),
        unknown=json.loads(row["unknown"]) if row["unknown"] else None, reply_parts=row["reply_parts"],
    )
