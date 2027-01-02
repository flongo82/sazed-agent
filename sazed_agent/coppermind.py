"""coppermind, la memoria di sazed: il catalogo di ciò che l'utente ha voluto custodire.

Un unico file SQLite, lo stesso del registro degli ingressi, così che un salvataggio e il
cambio di stato del messaggio da cui nasce stiano in una sola transazione (transaction()).
Il modulo non dipende dal resto dell'agente: di Telegram conosce solo i riferimenti al
messaggio d'origine (chat_id, message_id), con cui il bot può riproporlo.

Ogni elemento nasce da un messaggio: una nota, un link (uno per ogni link del messaggio) o un
file (foto, video, vocale, audio, documento). Il salvataggio è idempotente: rifatto con gli
stessi dati non crea doppioni, e rifatto dopo una modifica del messaggio lo aggiorna. Lo stesso
link, o lo stesso file, mandato una seconda volta resta un elemento solo.

Elemento e messaggi sono separati (mentions, dalla versione 6): ogni messaggio che porta un
elemento, o che ne parla (un commento mandato dopo), ha la sua riga con le sue parole. Una
modifica del messaggio cambia solo le sue righe: le parole degli altri messaggi restano, e un
elemento si cancella solo quando nessun messaggio lo porta più (se lo porta ancora un altro, il
riferimento passa a quello). La nota di un elemento (items.note) è l'insieme di quelle parole.

La lettura di link e file è un lavoro a parte, con i suoi tentativi: ogni elemento da leggere
ha lo stato "pending" e un istante per il prossimo tentativo (to_read, read_done, read_failed).
Ogni volta che un elemento torna da leggere il suo numero di lettura (reading) cresce: l'esito di
una lettura partita prima non si scrive, e i numeri degli elementi non si riusano mai, così una
lettura in ritardo non finisce su un altro elemento.
Di un link o di un file la descrizione (tipo, titolo, autori, argomenti, riassunto) nasce dal
contenuto letto, e un nuovo salvataggio del messaggio non la tocca; di una nota nasce dalle sue
parole. Un documento di norma si legge solo in parte (i dati del file e le prime pagine): tutto
il testo solo se l'utente lo chiede (read_in_full), e dentro un testo lungo passages trova i
punti che parlano di qualcosa.

Luoghi (R8, dalla versione 7): una foto o un video può avere il luogo e il giorno dello scatto,
dai dati della foto o dalle parole dell'utente, che valgono di più; il nome del luogo lo cerca chi
legge la coda places_todo (Nominatim), e le sue risposte restano in geocodes, con le chiavi di
search_key e reverse_key.

Un messaggio dimenticato (forget) non lascia tracce: via le sue righe, gli elementi che solo lui
porta e le risposte di Nominatim di cui nessuno parla più; scrub() compatta l'indice del testo e
svuota il WAL, e secure_delete azzera le pagine liberate.

Un riferimento con message_id negativo non è un messaggio della chat: è qualcosa portato da fuori
(un'importazione; Telegram numera i messaggi da 1). Vale come ogni altro, con la sua data, ma si
legge dopo ciò che arriva dalla chat (to_read) e in chat non ha nulla da mostrare (Item.imported).

Ricerca: filtri esatti (tipo, piattaforma, sito, ingresso, date), che danno elenchi completi e
il loro totale, più il testo con FTS5 (senza badare agli accenti, anche per inizio di parola).
E per significato (by_meaning): ogni elemento letto ha un vettore, calcolato fuori da qui
(to_mean, set_meaning) e legato al modello che l'ha prodotto; quando l'elemento cambia, il suo
vettore va ricalcolato. Il confronto è diretto, con numpy: per decine di migliaia di elementi
basta, senza indici vettoriali.
"""

import json
import math
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

VERSION = 8
SOURCES = ("note", "link", "photo", "video", "video_note", "voice", "audio", "document")
FILES = SOURCES[2:]
EXTRACTIONS = ("pending", "complete", "partial", "failed", "unavailable")

ITEMS_6 = f"""(
  id          INTEGER PRIMARY KEY AUTOINCREMENT,   -- mai riusato
  chat_id     INTEGER NOT NULL,   -- il messaggio che lo porta, il primo fra quelli che ci sono
  message_id  INTEGER NOT NULL,
  source      TEXT    NOT NULL CHECK (source IN {SOURCES}),
  origin      TEXT    UNIQUE,     -- link normalizzato o file: lo stesso è un elemento solo
  url         TEXT,
  platform    TEXT,               -- youtube, instagram, ..., web
  site        TEXT,               -- l'host senza www.
  kind        TEXT,               -- ricetta, articolo, video, ...: lo assegna il modello
  title       TEXT,
  authors     TEXT,               -- lista JSON: chi ha scritto un documento o un libro
  topics      TEXT,               -- lista JSON
  summary     TEXT,
  note        TEXT,               -- le parole dell'utente, da tutti i messaggi che ne parlano (mentions)
  content     TEXT,               -- il testo estratto dalla fonte
  extraction  TEXT    NOT NULL CHECK (extraction IN {EXTRACTIONS}),
  place       TEXT,
  latitude    REAL,
  longitude   REAL,
  taken_at    INTEGER,
  media       TEXT,               -- JSON: file_id, nome, tipo, dimensione, durata
  sent_at     INTEGER NOT NULL,   -- quando l'utente l'ha mandato
  saved_at    REAL    NOT NULL,
  updated_at  REAL    NOT NULL,
  read_attempts INTEGER NOT NULL DEFAULT 0,
  next_read_at  REAL    NOT NULL DEFAULT 0,
  read_error    TEXT,
  read_full     INTEGER NOT NULL DEFAULT 0,  -- 1: l'utente vuole che si legga tutto
  retryable     INTEGER NOT NULL DEFAULT 0,  -- 1: lettura fallita per un problema passeggero: si può riprovare
  reading       INTEGER NOT NULL DEFAULT 0   -- cresce a ogni nuova lettura: l'esito di una vecchia non si scrive
)"""
# Dalla versione 7: da dove viene il luogo (place, latitude, longitude): "photo", i dati della foto,
# o "words", le parole dell'utente, che valgono di più.
ITEMS = ITEMS_6.replace("DEFAULT 0   -- cresce a ogni nuova lettura", "DEFAULT 0,  -- cresce a ogni nuova lettura")
ITEMS = ITEMS[:ITEMS.rindex("\n)")] + "\n  place_source  TEXT\n)"
# Dalla versione 8: dove e quando dice la foto stessa (EXIF), anche quando valgono le parole
# dell'utente: se le parole spariscono, torna questo.
ITEMS = ITEMS[:ITEMS.rindex("\n)")] + (",\n  shot_latitude  REAL,\n  shot_longitude REAL,"
                                        "\n  shot_taken_at  INTEGER\n)")
COLUMNS_5 = ("id, chat_id, message_id, source, origin, url, platform, site, kind, title, authors, topics, summary,"
             " note, content, extraction, place, latitude, longitude, taken_at, media, sent_at, saved_at,"
             " updated_at, read_attempts, next_read_at, read_error, read_full, retryable")

MENTIONS_6 = """(
  item_id     INTEGER NOT NULL,
  chat_id     INTEGER NOT NULL,
  message_id  INTEGER NOT NULL,
  sent_at     INTEGER NOT NULL,
  brings      INTEGER NOT NULL,   -- 1: il messaggio contiene l'elemento; 0: ne parla soltanto
  words       TEXT,               -- le parole di quel messaggio sull'elemento
  PRIMARY KEY (item_id, chat_id, message_id)
)"""
# Dalla versione 8: dove e quando, secondo le parole di quel messaggio (R8). Il luogo e il giorno
# di un elemento vengono dal messaggio più recente che li dice, altrimenti dalla foto.
MENTIONS = MENTIONS_6.replace("\n  PRIMARY KEY", (
    "\n  place       TEXT,               -- il luogo, come l'ha detto l'utente"
    "\n  day         INTEGER,            -- il giorno (mezzogiorno), come l'ha detto l'utente"
    "\n  PRIMARY KEY"))

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS items {ITEMS};
CREATE UNIQUE INDEX IF NOT EXISTS items_note ON items (chat_id, message_id) WHERE origin IS NULL;
CREATE INDEX IF NOT EXISTS items_message ON items (chat_id, message_id);
CREATE INDEX IF NOT EXISTS items_sent ON items (sent_at);
CREATE INDEX IF NOT EXISTS items_reading ON items (extraction, next_read_at);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
  title, authors, topics, summary, note, content, url, place,
  content='items', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS items_fts_insert AFTER INSERT ON items BEGIN
  INSERT INTO items_fts (rowid, title, authors, topics, summary, note, content, url, place)
  VALUES (new.id, new.title, new.authors, new.topics, new.summary, new.note, new.content, new.url, new.place);
END;
CREATE TRIGGER IF NOT EXISTS items_fts_delete AFTER DELETE ON items BEGIN
  INSERT INTO items_fts (items_fts, rowid, title, authors, topics, summary, note, content, url, place)
  VALUES ('delete', old.id, old.title, old.authors, old.topics, old.summary, old.note, old.content, old.url,
          old.place);
END;
CREATE TABLE IF NOT EXISTS meanings (
  item_id     INTEGER PRIMARY KEY,
  model       TEXT    NOT NULL,   -- il modello che ha calcolato il vettore
  vector      BLOB    NOT NULL,   -- float32, normalizzato
  updated_at  REAL    NOT NULL    -- items.updated_at quando si è calcolato: se l'elemento cambia, si ricalcola
);
CREATE TRIGGER IF NOT EXISTS meanings_delete AFTER DELETE ON items BEGIN
  DELETE FROM meanings WHERE item_id = old.id;
END;
CREATE TRIGGER IF NOT EXISTS items_fts_update
AFTER UPDATE OF title, authors, topics, summary, note, content, url, place ON items BEGIN
  INSERT INTO items_fts (items_fts, rowid, title, authors, topics, summary, note, content, url, place)
  VALUES ('delete', old.id, old.title, old.authors, old.topics, old.summary, old.note, old.content, old.url,
          old.place);
  INSERT INTO items_fts (rowid, title, authors, topics, summary, note, content, url, place)
  VALUES (new.id, new.title, new.authors, new.topics, new.summary, new.note, new.content, new.url, new.place);
END;
CREATE TABLE IF NOT EXISTS mentions {MENTIONS};
CREATE INDEX IF NOT EXISTS mentions_message ON mentions (chat_id, message_id);
CREATE TRIGGER IF NOT EXISTS mentions_delete AFTER DELETE ON items BEGIN
  DELETE FROM mentions WHERE item_id = old.id;
END;
CREATE TABLE IF NOT EXISTS places_todo (
  item_id     INTEGER PRIMARY KEY,
  source      TEXT    NOT NULL,   -- "photo": se ne cerca il nome dalle coordinate; "words": il luogo detto
  query       TEXT,               -- il luogo come l'ha detto l'utente
  latitude    REAL,
  longitude   REAL,
  attempts    INTEGER NOT NULL DEFAULT 0,
  next_at     REAL    NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS places_todo_delete AFTER DELETE ON items BEGIN
  DELETE FROM places_todo WHERE item_id = old.id;
END;
CREATE TABLE IF NOT EXISTS geocodes (
  query       TEXT    PRIMARY KEY,  -- la domanda a Nominatim: lo stesso luogo non si chiede due volte
  result      TEXT,                 -- JSON (nome, coordinate), o NULL se non ha trovato nulla
  asked_at    REAL    NOT NULL
);
"""

# Da una versione dello schema alla successiva: ciò che manca a un database di prima. Dopo una
# migrazione l'indice del testo si ricostruisce da items (la versione 3 gli aggiunge gli autori).
MIGRATIONS = {
    2: ("ALTER TABLE items ADD COLUMN read_attempts INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE items ADD COLUMN next_read_at REAL NOT NULL DEFAULT 0",
        "ALTER TABLE items ADD COLUMN read_error TEXT"),
    3: ("ALTER TABLE items ADD COLUMN authors TEXT",
        "ALTER TABLE items ADD COLUMN read_full INTEGER NOT NULL DEFAULT 0",
        "DROP TRIGGER items_fts_insert", "DROP TRIGGER items_fts_delete", "DROP TRIGGER items_fts_update",
        "DROP TABLE items_fts"),
    4: (),  # la tabella dei significati, nuova: la crea lo schema
    5: ("ALTER TABLE items ADD COLUMN retryable INTEGER NOT NULL DEFAULT 0",),
    # numeri mai riusati (AUTOINCREMENT) e numero di lettura: la tabella si rifà, con i suoi dati
    6: (f"CREATE TABLE items_v6 {ITEMS_6}", f"INSERT INTO items_v6 ({COLUMNS_5}) SELECT {COLUMNS_5} FROM items",
        "DROP TRIGGER IF EXISTS items_fts_insert", "DROP TRIGGER IF EXISTS items_fts_delete",
        "DROP TRIGGER IF EXISTS items_fts_update", "DROP TRIGGER IF EXISTS meanings_delete",
        "DROP TABLE items", "ALTER TABLE items_v6 RENAME TO items", "DROP TABLE IF EXISTS items_fts"),
    # i luoghi (R8): da dove vengono, la coda per Nominatim, e il luogo nell'indice del testo
    7: ("ALTER TABLE items ADD COLUMN place_source TEXT",
        "DROP TRIGGER IF EXISTS items_fts_insert", "DROP TRIGGER IF EXISTS items_fts_delete",
        "DROP TRIGGER IF EXISTS items_fts_update", "DROP TABLE IF EXISTS items_fts"),
    # da quale messaggio vengono luogo e giorno detti dall'utente, e i dati della foto a parte. Un
    # catalogo di prima della versione 6 non ha ancora mentions: la si crea com'era allora.
    8: (f"CREATE TABLE IF NOT EXISTS mentions {MENTIONS_6}",
        "ALTER TABLE mentions ADD COLUMN place TEXT", "ALTER TABLE mentions ADD COLUMN day INTEGER",
        "ALTER TABLE items ADD COLUMN shot_latitude REAL", "ALTER TABLE items ADD COLUMN shot_longitude REAL",
        "ALTER TABLE items ADD COLUMN shot_taken_at INTEGER"),
}
# Dopo lo schema: i dati che una tabella nuova eredita. Le parole di prima restano tutte al
# messaggio che porta l'elemento: quale messaggio avesse aggiunto che cosa non si sa più.
FILLS = {
    6: ("INSERT OR IGNORE INTO mentions (item_id, chat_id, message_id, sent_at, brings, words)"
        " SELECT id, chat_id, message_id, sent_at, 1, note FROM items",),
    # Le coordinate di prima che vengono dalla foto sono le sue. Di luoghi e giorni già detti non si
    # sa da quale messaggio: restano come sono finché un messaggio non ne dice altri.
    8: ("UPDATE items SET shot_latitude = latitude, shot_longitude = longitude, shot_taken_at = taken_at"
        " WHERE place_source = 'photo'",),
}

# Peso di ogni colonna di items_fts nell'ordinamento per pertinenza (bm25).
WEIGHTS = (4.0, 3.0, 3.0, 2.0, 2.0, 1.0, 1.0, 3.0)
PASSAGE = 1500   # caratteri di un passaggio di un testo lungo

# Le piattaforme che si riconoscono dall'indirizzo: nome, come si scrive, domini.
PLATFORMS = {
    "youtube": ("YouTube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    "instagram": ("Instagram", ("instagram.com", "instagr.am")),
    "tiktok": ("TikTok", ("tiktok.com",)),
    "facebook": ("Facebook", ("facebook.com", "fb.com", "fb.watch")),
    "x": ("X", ("x.com", "twitter.com")),
    "reddit": ("Reddit", ("reddit.com", "redd.it")),
    "vimeo": ("Vimeo", ("vimeo.com",)),
    "spotify": ("Spotify", ("spotify.com",)),
    "github": ("GitHub", ("github.com",)),
    "linkedin": ("LinkedIn", ("linkedin.com",)),
}

# Parametri che servono solo a tracciare chi condivide: via dagli indirizzi salvati.
TRACKING = {"fbclid", "gclid", "dclid", "msclkid", "yclid", "mc_cid", "mc_eid", "igsh", "igshid",
            "_hsenc", "_hsmi", "mkt_tok", "shem"}
PLATFORM_TRACKING = {"youtube": {"si", "feature", "pp"}, "spotify": {"si"}, "x": {"s", "t"},
                     "instagram": None, "tiktok": None}  # None: nessun parametro serve


class CoppermindError(Exception):
    """Database non utilizzabile da questa versione del modulo."""


@dataclass(frozen=True)
class Draft:
    """Un elemento da salvare, come lo ricava chi legge il messaggio; tipo, argomenti e
    riassunto (e il titolo, se c'è) li aggiunge il modello."""
    source: str
    url: str | None = None
    note: str | None = None
    title: str | None = None
    media: dict | None = None
    kind: str | None = None
    topics: tuple = ()
    summary: str | None = None
    look_up: bool = False   # una nota che nomina opere: resta da leggere, e la sua scheda nasce con i cataloghi

    @property
    def described(self):
        return self.kind is not None or self.summary is not None or bool(self.topics)


@dataclass(frozen=True)
class Item:
    id: int
    chat_id: int
    message_id: int
    source: str
    url: str
    platform: str
    site: str
    kind: str
    title: str
    authors: list
    topics: list
    summary: str
    note: str
    content: str
    extraction: str
    place: str
    latitude: float
    longitude: float
    taken_at: int
    media: dict
    sent_at: int
    saved_at: float
    read_error: str | None = None
    read_full: bool = False    # l'utente ha chiesto di leggerlo tutto
    retryable: bool = False    # la lettura è fallita per un problema passeggero: si può riprovare
    updated_at: float = 0.0    # l'ultimo cambiamento: il significato calcolato prima va rifatto
    reading: int = 0           # il numero della lettura: l'esito si scrive solo se è ancora quello
    place_source: str | None = None   # "photo" (i dati della foto) o "words" (le parole dell'utente)

    @property
    def imported(self):
        """Portato da fuori, non da un messaggio della chat: in chat non ha nulla da mostrare."""
        return self.message_id is not None and self.message_id < 0


@dataclass(frozen=True)
class PlaceJob:
    """Un luogo da chiedere a Nominatim: il nome dalle coordinate di una foto ("photo"), o il luogo
    che l'utente ha detto ("words")."""
    item_id: int
    source: str
    query: str | None
    latitude: float | None
    longitude: float | None
    attempts: int = 0


@dataclass(frozen=True)
class Outcome:
    """Che ne è stato di un elemento: "saved" se è di questo messaggio, "already" se c'era già."""
    item: Item
    status: str


@dataclass(frozen=True)
class Results:
    items: list
    total: int   # quanti elementi rispondono ai criteri, anche oltre il limite


@dataclass(frozen=True)
class Link:
    url: str        # l'indirizzo senza i parametri di tracciamento
    key: str        # la forma con cui si riconosce lo stesso link
    platform: str
    site: str


def connect(path):
    """Il database, pronto per un arresto improvviso: WAL e synchronous=FULL."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA secure_delete=ON")  # ciò che si cancella non resta nelle pagine liberate
    return db


def search_key(words, language):
    """La chiave in geocodes di un luogo detto, in una lingua."""
    return f"search:{language}:{_said(words)}"


def reverse_key(latitude, longitude, language):
    """La chiave in geocodes del nome del posto a quelle coordinate, in una lingua."""
    return f"reverse:{language}:{_spot(latitude, longitude)}"


def _said(words):
    return " ".join(str(words or "").split()).casefold()


def _spot(latitude, longitude):
    return f"{latitude:.4f},{longitude:.4f}"


def _geocode_key(query):
    """Da una chiave di geocodes, il tipo ("search" o "reverse") e il luogo o il punto, senza la lingua."""
    kind, _, rest = query.partition(":")
    return kind, rest.partition(":")[2]


class transaction:
    """BEGIN IMMEDIATE ... COMMIT, con ROLLBACK in caso di errore.

    Dentro una transazione già aperta non apre nulla: le operazioni annidate diventano parte
    di quella esterna, che decide per tutte.
    """

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.outer = self.db.in_transaction
        if not self.outer:
            self.db.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, exc, tb):
        if not self.outer:
            self.db.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


class Coppermind:
    def __init__(self, db, clock=time.time):
        self.db, self.clock = db, clock
        self.forgets = 0  # i messaggi dimenticati da quando è partito: una risposta chiesta prima va ricontrollata
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > VERSION:
            raise CoppermindError(f"database alla versione {version}, questo modulo arriva alla {VERSION}")
        with transaction(db):
            older = version and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'items'").fetchone()
            if older:
                for step in range(version + 1, VERSION + 1):
                    for statement in MIGRATIONS.get(step, ()):
                        db.execute(statement)
            for statement in _statements(SCHEMA):
                db.execute(statement)
            if older:
                for step in range(version + 1, VERSION + 1):
                    for statement in FILLS.get(step, ()):
                        db.execute(statement)
            if version < VERSION:
                db.execute("INSERT INTO items_fts (items_fts) VALUES ('rebuild')")
                db.execute(f"PRAGMA user_version = {VERSION}")

    def save(self, chat_id, message_id, sent_at, drafts, notes=True):
        """Salva gli elementi di un messaggio e ne restituisce l'esito, nello stesso ordine.

        Rifatto con gli stessi dati non cambia nulla; dopo una modifica del messaggio aggiorna
        i suoi elementi e le sue parole, e lascia quelli che non porta più (cancellati se non li
        porta nessun altro messaggio). Di una nota, una descrizione nuova del modello sostituisce
        la vecchia; senza, se cambiano le parole, la vecchia decade (e se la nota era da leggere,
        si rilegge). Di link e file la descrizione e il testo letto restano finché resta la fonte.
        Con notes falso il salvataggio non sa ancora quale sia la nota del messaggio (le parole
        non sono ancora interpretate): la lascia com'è.
        """
        now = self.clock()
        drafts = unique(drafts)
        with transaction(self.db):
            kept = []
            for draft in drafts:
                origin = _origin(draft)
                row = self._holder(chat_id, message_id, origin)
                values = _values(draft)
                if row is None:
                    item_id = self.db.execute(
                        "INSERT INTO items (chat_id, message_id, source, origin, url, platform, site,"
                        " kind, title, topics, summary, note, media, extraction, sent_at, saved_at, updated_at,"
                        " next_read_at)"
                        " VALUES (:chat_id, :message_id, :source, :origin, :url, :platform, :site,"
                        " :kind, :title, :topics, :summary, :note, :media, :extraction, :sent_at, :now, :now, :now)",
                        dict(values, chat_id=chat_id, message_id=message_id, origin=origin,
                             sent_at=sent_at, now=now)).lastrowid
                elif (row["chat_id"], row["message_id"]) == (chat_id, message_id):
                    item_id = row["id"]
                    same = self._words(item_id, chat_id, message_id) == (draft.note or None)
                    self.db.execute(
                        "UPDATE items SET source = :source, url = :url, platform = :platform, site = :site,"
                        " media = :media, sent_at = :sent_at, updated_at = :now,"
                        " kind = CASE WHEN source != 'note' THEN kind WHEN :described THEN :kind"
                        "  WHEN :same THEN kind END,"
                        " title = CASE WHEN source != 'note' THEN COALESCE(title, :title)"
                        "  WHEN :described OR NOT :same THEN :title ELSE title END,"
                        " topics = CASE WHEN source != 'note' THEN topics WHEN :described THEN :topics"
                        "  WHEN :same THEN topics END,"
                        " summary = CASE WHEN source != 'note' THEN summary WHEN :described THEN :summary"
                        "  WHEN :same THEN summary END,"
                        # una nota cambiata: la lettura di prima non vale più, e se è da leggere si rilegge
                        " extraction = CASE WHEN source != 'note' OR :same THEN extraction"
                        "  ELSE :extraction END,"
                        " reading = CASE WHEN source != 'note' OR :same THEN reading ELSE reading + 1 END,"
                        " read_attempts = CASE WHEN source != 'note' OR :same THEN read_attempts ELSE 0 END,"
                        " next_read_at = CASE WHEN source != 'note' OR :same THEN next_read_at ELSE :now END"
                        " WHERE id = :id",
                        dict(values, sent_at=sent_at, now=now, id=item_id, described=draft.described, same=same))
                else:
                    item_id = row["id"]  # c'era già, portato da un altro messaggio: questo lo porta di nuovo
                self._mention(item_id, chat_id, message_id, sent_at, True, draft.note)
                kept.append(item_id)
            marks = ", ".join("?" * len(kept))
            spared = "" if notes else " AND item_id NOT IN (SELECT id FROM items WHERE source = 'note')"
            gone = [r[0] for r in self.db.execute(
                f"SELECT item_id FROM mentions WHERE chat_id = ? AND message_id = ? AND brings"
                f" AND item_id NOT IN ({marks}){spared}", (chat_id, message_id, *kept))]
            for item_id in gone:
                said = self.db.execute("SELECT place, day FROM mentions WHERE item_id = ? AND chat_id = ?"
                                       " AND message_id = ?", (item_id, chat_id, message_id)).fetchone()
                self.db.execute("DELETE FROM mentions WHERE item_id = ? AND chat_id = ? AND message_id = ?",
                                (item_id, chat_id, message_id))
                self._settle(item_id, now)
                if said["place"] is not None or said["day"] is not None:  # se l'elemento resta, non vale più
                    self._locate(item_id, said["place"] is not None, said["day"] is not None, now)
            for item_id in kept:
                self._gather(item_id, now)
        return self.outcomes(chat_id, message_id, drafts)

    def forget(self, chat_id, message_id):
        """Un messaggio mandato per sbaglio, come se non fosse mai arrivato: via tutte le sue righe
        (gli elementi che porta, le sue parole, ciò che dice di luogo e giorno). Un elemento che
        nessun altro messaggio porta si cancella, con le parole e il significato; gli altri tornano
        a ciò che dicono gli altri messaggi, o la foto. Rifatto non cambia nulla. Restituisce
        (elementi cancellati, elementi cambiati)."""
        now, gone, changed = self.clock(), [], []
        with transaction(self.db):
            said = self.db.execute("SELECT item_id, brings, place, day FROM mentions WHERE chat_id = ?"
                                   " AND message_id = ? ORDER BY item_id", (chat_id, message_id)).fetchall()
            spots = {r["id"]: (r["shot_latitude"], r["shot_longitude"]) for r in self.db.execute(
                "SELECT id, shot_latitude, shot_longitude FROM items WHERE shot_latitude IS NOT NULL"
                " AND shot_longitude IS NOT NULL AND (id IN (SELECT item_id FROM mentions WHERE chat_id = ?"
                " AND message_id = ?) OR (chat_id = ? AND message_id = ?))",
                (chat_id, message_id, chat_id, message_id))}
            self.db.execute("DELETE FROM mentions WHERE chat_id = ? AND message_id = ?", (chat_id, message_id))
            # anche un elemento che ha qui il suo riferimento senza una riga (non dovrebbe accadere)
            held = [r[0] for r in self.db.execute("SELECT id FROM items WHERE chat_id = ? AND message_id = ?",
                                                  (chat_id, message_id))]
            rows = {r["item_id"]: r for r in said}
            for item_id in sorted(rows.keys() | set(held)):
                row = rows.get(item_id)
                if row is None or row["brings"] or item_id in held:
                    self._settle(item_id, now)
                else:
                    self._gather(item_id, now)
                if self.db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone() is None:
                    gone.append(item_id)
                    continue
                if row is not None and (row["place"] is not None or row["day"] is not None):
                    self._locate(item_id, row["place"] is not None, row["day"] is not None, now)
                changed.append(item_id)
            self._unask({r["place"] for r in said if r["place"]}, {spots[i] for i in gone if i in spots})
            self.forgets += 1
        return gone, changed

    def _unask(self, places, spots):
        """Via da geocodes le risposte di Nominatim su luoghi detti (places) e punti delle foto
        (spots) di cui nessun messaggio o elemento parla più, in ogni lingua."""
        said, shot = self._asked_for()
        places, spots = {_said(p) for p in places} - said, {_spot(*s) for s in spots} - shot
        if not places and not spots:
            return
        for (query,) in self.db.execute("SELECT query FROM geocodes").fetchall():
            kind, key = _geocode_key(query)
            if (kind == "search" and key in places) or (kind == "reverse" and key in spots):
                self.db.execute("DELETE FROM geocodes WHERE query = ?", (query,))

    def _asked_for(self):
        """Ciò di cui si può chiedere a Nominatim: i luoghi detti in un messaggio o in coda, e i punti
        delle foto."""
        said = {_said(r[0]) for r in self.db.execute(
            "SELECT place FROM mentions WHERE place IS NOT NULL UNION SELECT query FROM places_todo"
            " WHERE query IS NOT NULL")}
        shot = {_spot(*r) for r in self.db.execute(
            "SELECT shot_latitude, shot_longitude FROM items WHERE shot_latitude IS NOT NULL"
            " AND shot_longitude IS NOT NULL")}
        return said, shot

    def scrub(self):
        """Via le tracce di ciò che si è cancellato: l'indice del testo si compatta (una
        cancellazione vi lascia le parole finché i suoi pezzi non si fondono) e il WAL si svuota
        (vi restano le pagine di prima). Le pagine liberate le azzera secure_delete. Fuori da una
        transazione."""
        self.db.execute("INSERT INTO items_fts (items_fts) VALUES ('optimize')")
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def outcomes(self, chat_id, message_id, drafts):
        """L'esito di un salvataggio già fatto, senza scrivere nulla: serve anche dopo un arresto."""
        found = []
        for draft in unique(drafts):
            row = self._holder(chat_id, message_id, _origin(draft))
            if row is not None:
                mine = (row["chat_id"], row["message_id"]) == (chat_id, message_id)
                found.append(Outcome(_item(row), "saved" if mine else "already"))
        return found

    def comment(self, chat_id, message_id, sent_at, words, item_ids):
        """Le parole di un messaggio su elementi che non porta (un commento mandato dopo): sono le
        sue, e sostituiscono quelle che lo stesso messaggio aveva detto prima; gli elementi di cui
        non parla più le perdono. Restituisce gli elementi annotati (quelli che ci sono)."""
        now, done = self.clock(), []
        with transaction(self.db):
            for item_id in dict.fromkeys(item_ids):
                if words and self.db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
                    self._mention(item_id, chat_id, message_id, sent_at, False, words)
                    done.append(item_id)
            marks = ", ".join("?" * len(done))
            dropped = [r[0] for r in self.db.execute(
                f"SELECT item_id FROM mentions WHERE chat_id = ? AND message_id = ? AND NOT brings"
                f" AND words IS NOT NULL AND item_id NOT IN ({marks})", (chat_id, message_id, *done))]
            # le parole sì, ma ciò che il messaggio dice di luogo e giorno resta: lo decide told
            self.db.execute(f"UPDATE mentions SET words = NULL WHERE chat_id = ? AND message_id = ? AND NOT brings"
                            f" AND item_id NOT IN ({marks})", (chat_id, message_id, *done))
            self._prune(chat_id, message_id)
            for item_id in done + dropped:
                self._gather(item_id, now)
        return done

    def speakers(self, item_ids):
        """I messaggi che dicono qualcosa di questi elementi (parole, luogo o giorno), come
        (chat_id, message_id), dal più vecchio."""
        item_ids = tuple(dict.fromkeys(item_ids))
        rows = self.db.execute(
            f"SELECT chat_id, message_id, MIN(sent_at) AS first FROM mentions"
            f" WHERE item_id IN ({', '.join('?' * len(item_ids))})"
            f" AND (words IS NOT NULL OR place IS NOT NULL OR day IS NOT NULL)"
            f" GROUP BY chat_id, message_id ORDER BY first, message_id", item_ids)
        return [(r["chat_id"], r["message_id"]) for r in rows]

    def relink(self, item_id, url):
        """Porta un link al suo indirizzo vero (dietro un link breve). False, e nulla cambia, se
        quell'indirizzo è già di un altro elemento."""
        link = parse_link(url)
        with transaction(self.db):
            holder = self.db.execute("SELECT id FROM items WHERE origin = ?", ("link:" + link.key,)).fetchone()
            if holder is not None and holder[0] != item_id:
                return False
            self.db.execute("UPDATE items SET url = ?, platform = ?, site = ?, origin = ?, updated_at = ?"
                            " WHERE id = ? AND source = 'link'",
                            (link.url, link.platform, link.site, "link:" + link.key, self.clock(), item_id))
        return True

    def to_read(self, sources, first=()):
        """Il prossimo elemento da leggere adesso fra quelli di questi ingressi: prima quelli
        indicati in first (una domanda li aspetta), poi quelli della chat in ordine di arrivo, e
        solo dopo quelli importati: un'importazione lunga non fa aspettare la chat. None se nessuno."""
        sources, first = tuple(sources), tuple(first)
        if not sources:
            return None
        row = self.db.execute(
            f"SELECT * FROM items WHERE extraction = 'pending' AND next_read_at <= ?"
            f" AND source IN ({', '.join('?' * len(sources))})"
            f" ORDER BY id IN ({', '.join('?' * len(first))}) DESC, COALESCE(message_id, 0) < 0, saved_at, id LIMIT 1",
            (self.clock(), *sources, *first)).fetchone()
        return _item(row) if row else None

    def next_reading(self, sources):
        """L'istante del prossimo tentativo di lettura in programma, o None."""
        sources = tuple(sources)
        if not sources:
            return None
        return self.db.execute(
            f"SELECT MIN(next_read_at) FROM items WHERE extraction = 'pending'"
            f" AND source IN ({', '.join('?' * len(sources))})", sources).fetchone()[0]

    def read_done(self, item_id, extraction, content=None, title=None, kind=None, topics=(), summary=None,
                  authors=(), reading=None):
        """Annota ciò che la lettura ha trovato: il testo e la descrizione che ne nasce. Con
        "unavailable" o "failed" (una fonte che non si legge) nulla di ciò che c'era si perde.
        Con reading, solo se l'elemento è ancora a quella lettura: False se nel frattempo è
        cambiato (va riletto) o non c'è più."""
        if extraction not in EXTRACTIONS or extraction == "pending":
            raise ValueError(f"esito di lettura non ammesso: {extraction}")
        with transaction(self.db):
            return self.db.execute(
                "UPDATE items SET extraction = :extraction, content = COALESCE(:content, content),"
                " title = COALESCE(:title, title), kind = COALESCE(:kind, kind),"
                " authors = COALESCE(:authors, authors),"
                " topics = COALESCE(:topics, topics), summary = COALESCE(:summary, summary),"
                " read_error = NULL, retryable = 0, updated_at = :now"
                " WHERE id = :id AND (:reading IS NULL OR reading = :reading)",
                {"extraction": extraction, "content": content, "title": title, "kind": kind,
                 "authors": json.dumps(list(authors), ensure_ascii=False) if authors else None,
                 "topics": json.dumps(list(topics), ensure_ascii=False) if topics else None,
                 "summary": summary, "now": self.clock(), "id": item_id, "reading": reading}).rowcount > 0

    def read_in_full(self, item_id):
        """L'utente vuole che un documento si legga tutto: torna da leggere, con i suoi
        tentativi da capo. Se è già letto tutto, o in lettura, nulla cambia. False se
        l'elemento non c'è o non è un documento."""
        with transaction(self.db):
            row = self.db.execute("SELECT source, read_full FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None or row["source"] != "document":
                return False
            if not row["read_full"]:
                self.db.execute(
                    "UPDATE items SET read_full = 1, extraction = 'pending', read_attempts = 0,"
                    " reading = reading + 1, next_read_at = ?, read_error = NULL, updated_at = ? WHERE id = ?",
                    (self.clock(), self.clock(), item_id))
        return True

    def read_again(self, item_id, chat_id, gone=False):
        """Una lettura fallita di un elemento della chat chat_id, che l'utente chiede di riprovare:
        torna da leggere, con i tentativi azzerati. False se non è fallita (o non c'è). Con gone
        vale invece per una fonte risultata sparita: un ultimo controllo prima di toglierla."""
        with transaction(self.db):
            row = self.db.execute("SELECT extraction, chat_id FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None or row["extraction"] != ("unavailable" if gone else "failed") or row["chat_id"] != chat_id:
                return False
            self.db.execute("UPDATE items SET extraction = 'pending', read_attempts = 0, next_read_at = ?,"
                            " reading = reading + 1, read_error = NULL, retryable = 0, updated_at = ? WHERE id = ?",
                            (self.clock(), self.clock(), item_id))
        return True

    def readings(self, chat_id):
        """Come sono andate le letture della chat: quante sono da riprovare (fallite per un problema
        passeggero), quante fonti sono sparite (gone: i link che la pulizia può togliere) e quante
        ci sono ancora ma non si lasciano leggere (unread: un accesso negato, un formato ignoto).
        Non conta un elemento con le parole dell'utente: anche senza la sua fonte è custodito, e
        le parole bastano a ritrovarlo."""
        retry, gone, lost = self.db.execute(
            "SELECT COALESCE(SUM(extraction = 'failed' AND retryable), 0),"
            " COALESCE(SUM(extraction = 'unavailable' AND source = 'link'), 0),"
            " COALESCE(SUM(extraction = 'unavailable' OR extraction = 'failed' AND NOT retryable), 0)"
            " FROM items WHERE chat_id = ? AND note IS NULL", (chat_id,)).fetchone()
        return {"retry": retry, "gone": gone, "unread": lost - gone}

    def gone(self, chat_id):
        """I link della chat la cui fonte è sparita e che non hanno parole dell'utente: ciò che si
        può togliere senza perdere nulla. Non i file: restano nella chat, e l'elemento dice dove. Né
        ciò che esiste ma non si lascia leggere (un accesso negato): quel link serve ancora."""
        rows = self.db.execute("SELECT * FROM items WHERE chat_id = ? AND source = 'link' AND extraction ="
                               " 'unavailable' AND note IS NULL ORDER BY id", (chat_id,))
        return [_item(r) for r in rows]

    def let_go(self, chat_id, item_ids):
        """Toglie da coppermind, fra questi elementi della chat, quelli che sono ancora link spariti
        e senza parole dell'utente (gone), con le righe dei messaggi che li portano. Gli altri
        restano come sono. Restituisce i numeri di quelli tolti."""
        left = []
        with transaction(self.db):
            for item_id in item_ids:
                done = self.db.execute("DELETE FROM items WHERE id = ? AND chat_id = ? AND source = 'link'"
                                       " AND extraction = 'unavailable' AND note IS NULL", (item_id, chat_id))
                if done.rowcount:
                    left.append(item_id)
        return left

    def to_retry(self, chat_id, limit=None):
        """Gli elementi della chat la cui lettura è da riprovare, i più recenti per primi; non
        quelli con le parole dell'utente, come in readings. Il loro Riprova, sotto l'avviso della
        fonte non letta, vale ancora: read_again non guarda le parole."""
        rows = self.db.execute("SELECT * FROM items WHERE chat_id = ? AND extraction = 'failed' AND retryable"
                               " AND note IS NULL ORDER BY sent_at DESC, id DESC LIMIT ?",
                               (chat_id, -1 if limit is None else limit))
        return [_item(r) for r in rows]

    def passages(self, item_id, text, limit=5):
        """I punti del testo letto di un elemento che parlano di più delle parole date (anche
        come inizio di parola, senza badare agli accenti), nell'ordine in cui vengono, come
        (posizione in percentuale, passaggio). Per un testo lungo, un libro letto tutto."""
        item = self.get(item_id)
        terms = [t for t in re.findall(r"\w+", _plain(text or "")) if len(t) >= 3] if item and item.content else []
        if not terms:
            return []
        pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + ")")
        chunks, start = [], 0
        while start < len(item.content):  # passaggi di circa PASSAGE caratteri, tagliati a fine paragrafo
            end = min(len(item.content), start + PASSAGE)
            cut = item.content.rfind("\n", start + PASSAGE // 2, end) if end < len(item.content) else -1
            end = cut if cut > 0 else end
            chunks.append((start, item.content[start:end].strip()))
            start = end
        scored = []
        for start, chunk in chunks:
            found = pattern.findall(_plain(chunk))
            if found:  # prima i passaggi con più parole diverse, poi con più occorrenze
                scored.append((len(set(found)), len(found), start, chunk))
        best = sorted(sorted(scored, key=lambda s: (-s[0], -s[1], s[2]))[:limit], key=lambda s: s[2])
        return [(round(100 * start / len(item.content)), chunk) for *_, start, chunk in best]

    def read_failed(self, item_id, error, delays, min_delay=0, final=None, reading=None):
        """Una lettura non è riuscita. Con final ("unavailable" o "failed") è l'esito definitivo;
        altrimenti si riprova dopo l'attesa successiva, e finite le attese l'esito è "failed", ma
        si può riprovare (retryable): il problema era passeggero. Restituisce lo stato di lettura
        risultante; None se l'elemento non c'è più, o con reading non è più a quella lettura."""
        with transaction(self.db):
            row = self.db.execute("SELECT read_attempts, reading FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None or reading is not None and row["reading"] != reading:
                return None
            attempts, now = row[0] + 1, self.clock()
            retryable = final is None and attempts > len(delays)
            if retryable:
                final = "failed"
            next_at = now if final else now + max(delays[attempts - 1], min_delay or 0)
            self.db.execute(
                "UPDATE items SET read_attempts = ?, next_read_at = ?, read_error = ?,"
                " extraction = COALESCE(?, extraction), retryable = ?, updated_at = ? WHERE id = ?",
                (attempts, next_at, str(error)[:500], final, int(retryable), now, item_id))
        return final or "pending"

    def read_later(self, item_id, seconds, error, reading=None):
        """Rimanda una lettura senza contare un tentativo: il problema non è della fonte (per
        esempio la chiave di Claude rifiutata). Con reading, solo se è ancora a quella lettura."""
        with transaction(self.db):
            self.db.execute("UPDATE items SET next_read_at = ?, read_error = ?, updated_at = ?"
                            " WHERE id = ? AND (? IS NULL OR reading = ?)",
                            (self.clock() + seconds, str(error)[:500], self.clock(), item_id, reading, reading))

    def get(self, item_id):
        row = self.db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return _item(row) if row else None

    def of_message(self, chat_id, message_id):
        rows = self.db.execute("SELECT * FROM items WHERE chat_id = ? AND message_id = ? ORDER BY id",
                               (chat_id, message_id)).fetchall()
        return [_item(r) for r in rows]

    def file_sizes(self, chat_id):
        """Le dimensioni, in byte, dei file che la chat custodisce: per non portarne uno che c'è già
        (un documento resta su Telegram così com'è, byte per byte)."""
        rows = self.db.execute("SELECT media FROM items WHERE chat_id = ? AND media IS NOT NULL", (chat_id,))
        return {size for size in (json.loads(r["media"]).get("file_size") for r in rows) if size}

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]

    def search(self, text=None, *, kind=None, platform=None, site=None, source=None, extraction=None,
               since=None, until=None, words="all", limit=20, offset=0):
        """Gli elementi che rispondono a tutti i criteri dati, con il loro totale.

        kind, platform, source ed extraction accettano un valore o una lista; site vale anche
        per i sottodomini; since e until sono istanti Unix (since compreso, until escluso).
        Con il testo, words="all" vuole tutte le parole e "any" almeno una; ogni parola di tre
        lettere o più vale anche come inizio di parola, e l'ordine è per pertinenza. Senza
        testo, dal più recente. limit=None li restituisce tutti.
        """
        if words not in ("all", "any"):
            raise ValueError(f"words deve essere \"all\" o \"any\", non {words!r}")
        where, params = _filters(kind, platform, site, source, extraction, since, until)
        tables, order = "items", "items.sent_at DESC, items.id DESC"
        if text is not None and text.strip():
            match = _match(text, words)
            if match is None:  # niente parole da cercare, solo segni
                return Results([], 0)
            tables = "items JOIN items_fts ON items_fts.rowid = items.id"
            where.append("items_fts MATCH ?")
            params.append(match)
            order = f"bm25(items_fts, {', '.join(map(str, WEIGHTS))}), " + order
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.db.execute(f"SELECT COUNT(*) FROM {tables}{clause}", params).fetchone()[0]
        rows = self.db.execute(f"SELECT items.* FROM {tables}{clause} ORDER BY {order} LIMIT ? OFFSET ?",
                               (*params, -1 if limit is None else limit, offset)).fetchall()
        return Results([_item(r) for r in rows], total)

    def to_mean(self, model, limit=8):
        """Gli elementi di cui calcolare il significato con questo modello: già letti (o note) e
        senza un vettore, o con uno di un altro modello o di prima dell'ultimo cambiamento."""
        rows = self.db.execute(
            "SELECT items.* FROM items LEFT JOIN meanings ON meanings.item_id = items.id"
            " WHERE items.extraction != 'pending' AND (meanings.item_id IS NULL OR meanings.model != ?"
            " OR meanings.updated_at < items.updated_at) ORDER BY items.id LIMIT ?", (model, limit)).fetchall()
        return [_item(r) for r in rows]

    def set_meaning(self, item_id, model, vector, updated_at):
        """Il vettore di un elemento com'era a updated_at (il suo items.updated_at). Se nel frattempo
        l'elemento è sparito, nulla."""
        import numpy  # solo per i significati: il resto va con la libreria standard (anche scripts/backup.py)
        with transaction(self.db):
            if self.db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
                self.db.execute(
                    "INSERT INTO meanings (item_id, model, vector, updated_at) VALUES (?, ?, ?, ?)"
                    " ON CONFLICT(item_id) DO UPDATE SET model = excluded.model, vector = excluded.vector,"
                    " updated_at = excluded.updated_at",
                    (item_id, model, numpy.asarray(vector, dtype=numpy.float32).tobytes(), updated_at))

    def by_meaning(self, vector, model, *, kind=None, platform=None, site=None, source=None, since=None,
                   until=None, limit=10):
        """Gli elementi più vicini per significato a un vettore (normalizzato, dello stesso modello),
        fra quelli che rispondono ai filtri, come (elemento, somiglianza da -1 a 1), i più simili
        per primi."""
        where, params = _filters(kind, platform, site, source, None, since, until)
        rows = self.db.execute(
            "SELECT items.*, meanings.vector AS meaning FROM items JOIN meanings ON meanings.item_id = items.id"
            f" WHERE meanings.model = ?{''.join(' AND ' + w for w in where)}", (model, *params)).fetchall()
        if not rows:
            return []
        import numpy
        matrix = numpy.frombuffer(b"".join(r["meaning"] for r in rows), dtype=numpy.float32).reshape(len(rows), -1)
        scores = matrix @ numpy.asarray(vector, dtype=numpy.float32)
        best = numpy.argsort(-scores)[:limit]
        return [(_item(rows[i]), float(scores[i])) for i in best]

    def _holder(self, chat_id, message_id, origin):
        """L'elemento che ha già questa origine, o la nota di questo messaggio."""
        if origin is None:
            return self.db.execute("SELECT * FROM items WHERE chat_id = ? AND message_id = ? AND origin IS NULL",
                                   (chat_id, message_id)).fetchone()
        return self.db.execute("SELECT * FROM items WHERE origin = ?", (origin,)).fetchone()

    def photo_place(self, item_id, latitude, longitude, taken_at, reading=None):
        """Dove e quando è stata scattata una foto, dai suoi dati (EXIF). Le parole dell'utente
        valgono di più: se ha già detto dov'è, il luogo resta il suo; la data della foto vale solo se
        non se ne sa un'altra. Le coordinate valgono subito, il nome del luogo lo cerca poi Nominatim
        (next_place). Con reading, solo se l'elemento è ancora a quella lettura. I dati della foto si
        conservano comunque a parte: tornano se le parole dell'utente spariscono. True se cambia qualcosa."""
        with transaction(self.db):
            row = self.db.execute("SELECT place_source, taken_at, reading, shot_latitude, shot_longitude,"
                                  " shot_taken_at FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None or reading is not None and row["reading"] != reading:
                return False
            told = row["place_source"] == "words" or self.db.execute(
                "SELECT 1 FROM places_todo WHERE item_id = ? AND source = 'words'", (item_id,)).fetchone()
            shot = {"shot_latitude": latitude, "shot_longitude": longitude,
                    "shot_taken_at": None if taken_at is None else int(taken_at)}
            changes = {column: value for column, value in shot.items() if row[column] != value}
            if latitude is not None and longitude is not None and not told:
                changes.update(latitude=latitude, longitude=longitude, place_source="photo")
                self._want_place(item_id, "photo", None, latitude, longitude)
            if taken_at is not None and row["taken_at"] is None:
                changes["taken_at"] = int(taken_at)
            self._change(item_id, changes)
        return bool(changes)

    def told(self, chat_id, message_id, sent_at, taken):
        """Dove e quando è stata scattata una foto (o girato un video), come lo dicono le parole di
        un messaggio: taken dà, per ogni elemento di cui parla, (luogo o None, giorno o None). Le
        parole valgono più dei dati della foto, e quelle del messaggio più recente più di quelle di
        prima. Ciò che lo stesso messaggio diceva prima (una modifica) e non dice più non vale più:
        torna ciò che dice un altro messaggio, o il dato della foto. Il giorno vale subito, il luogo
        lo cerca poi Nominatim (next_place). Restituisce gli elementi di cui qualcosa è cambiato."""
        now = self.clock()
        with transaction(self.db):
            before = {r["item_id"]: (r["place"], r["day"]) for r in self.db.execute(
                "SELECT item_id, place, day FROM mentions WHERE chat_id = ? AND message_id = ?"
                " AND (place IS NOT NULL OR day IS NOT NULL)", (chat_id, message_id))}
            after = {}
            for item_id, (place, day) in taken.items():
                said = (place or None, None if day is None else int(day))
                if said != (None, None) and self.db.execute("SELECT 1 FROM items WHERE id = ?",
                                                            (item_id,)).fetchone():
                    after[item_id] = said
            for item_id in before.keys() - after.keys():
                self.db.execute("UPDATE mentions SET place = NULL, day = NULL"
                                " WHERE item_id = ? AND chat_id = ? AND message_id = ?", (item_id, chat_id, message_id))
            for item_id, (place, day) in after.items():
                self.db.execute(
                    "INSERT INTO mentions (item_id, chat_id, message_id, sent_at, brings, place, day)"
                    " VALUES (?, ?, ?, ?, 0, ?, ?) ON CONFLICT (item_id, chat_id, message_id)"
                    " DO UPDATE SET place = excluded.place, day = excluded.day",
                    (item_id, chat_id, message_id, sent_at, place, day))
            self._prune(chat_id, message_id)
            changed = []
            for item_id in sorted(before.keys() | after.keys()):
                old, new = before.get(item_id, (None, None)), after.get(item_id, (None, None))
                if old != new:
                    self._locate(item_id, where=old[0] != new[0], when=old[1] != new[1], now=now)
                    changed.append(item_id)
        return changed

    def _locate(self, item_id, where, when, now):
        """Luogo (where) e giorno (when) di un elemento, di nuovo: dalle parole del messaggio più
        recente che li dice, altrimenti dalla foto. Un luogo detto si chiede a Nominatim."""
        row = self.db.execute("SELECT place_source, shot_latitude, shot_longitude, shot_taken_at FROM items"
                              " WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            return
        said = self.db.execute("SELECT place, day FROM mentions WHERE item_id = ?"
                               " AND (place IS NOT NULL OR day IS NOT NULL) ORDER BY sent_at DESC, message_id DESC",
                               (item_id,)).fetchall()
        place = next((r["place"] for r in said if r["place"]), None)
        day = next((r["day"] for r in said if r["day"] is not None), None)
        changes = {}
        if where and place:
            self._want_place(item_id, "words", place, None, None)
        elif where:  # nessun messaggio dice più dov'è: torna ciò che dice la foto, o nulla
            asked = self.db.execute("DELETE FROM places_todo WHERE item_id = ? AND source = 'words'",
                                    (item_id,)).rowcount
            if row["place_source"] == "words" or asked:
                photo = row["shot_latitude"] is not None and row["shot_longitude"] is not None
                changes.update(place=None, latitude=row["shot_latitude"] if photo else None,
                               longitude=row["shot_longitude"] if photo else None,
                               place_source="photo" if photo else None)
                if photo:
                    self._want_place(item_id, "photo", None, row["shot_latitude"], row["shot_longitude"])
        if when:
            changes["taken_at"] = day if day is not None else row["shot_taken_at"]
        self._change(item_id, changes)

    def _prune(self, chat_id, message_id):
        """Via le righe di un messaggio che non portano un elemento e non ne dicono più nulla."""
        self.db.execute("DELETE FROM mentions WHERE chat_id = ? AND message_id = ? AND NOT brings"
                        " AND words IS NULL AND place IS NULL AND day IS NULL", (chat_id, message_id))

    def next_place(self):
        """Il prossimo luogo da chiedere a Nominatim adesso, o None."""
        row = self.db.execute("SELECT * FROM places_todo WHERE next_at <= ? ORDER BY next_at, item_id LIMIT 1",
                              (self.clock(),)).fetchone()
        return PlaceJob(row["item_id"], row["source"], row["query"], row["latitude"], row["longitude"],
                        row["attempts"]) if row else None

    def next_placing(self):
        """L'istante del prossimo luogo da chiedere, o None."""
        return self.db.execute("SELECT MIN(next_at) FROM places_todo").fetchone()[0]

    def place_found(self, job, name, latitude=None, longitude=None):
        """Nominatim ha trovato il luogo. Di una foto resta la posizione esatta e si aggiunge il nome;
        del luogo detto dall'utente si scrivono nome e coordinate. Se nel frattempo è cambiato che
        cosa cercare, questo risultato non vale più."""
        with transaction(self.db):
            if not self._still(job):
                return False
            if job.source == "words":
                self._change(job.item_id, {"place": name, "latitude": latitude, "longitude": longitude,
                                           "place_source": "words"})
            elif self.db.execute("SELECT place_source FROM items WHERE id = ?",
                                 (job.item_id,)).fetchone()[0] != "words":
                self._change(job.item_id, {"place": name})
            self.db.execute("DELETE FROM places_todo WHERE item_id = ?", (job.item_id,))
        return True

    def place_unknown(self, job):
        """Nominatim non conosce il luogo: quello detto dall'utente resta com'è, come parole e senza
        coordinate; di una foto restano le coordinate, senza nome."""
        with transaction(self.db):
            if not self._still(job):
                return False
            if job.source == "words":
                self._change(job.item_id, {"place": job.query, "latitude": None, "longitude": None,
                                           "place_source": "words"})
            self.db.execute("DELETE FROM places_todo WHERE item_id = ?", (job.item_id,))
        return True

    def place_failed(self, job, delays):
        """Nominatim non ha risposto: si riprova dopo l'attesa successiva; finite le attese, il
        luogo resta come se Nominatim non lo conoscesse."""
        if job.attempts >= len(delays):
            return self.place_unknown(job)
        with transaction(self.db):
            if self._still(job):
                self.db.execute("UPDATE places_todo SET attempts = ?, next_at = ? WHERE item_id = ?",
                                (job.attempts + 1, self.clock() + delays[job.attempts], job.item_id))
        return False

    def geocode(self, query):
        """Ciò che Nominatim ha già risposto a query: (True, risultato o None) se lo si è chiesto,
        altrimenti (False, None)."""
        row = self.db.execute("SELECT result FROM geocodes WHERE query = ?", (query,)).fetchone()
        return (True, json.loads(row[0]) if row[0] else None) if row else (False, None)

    def keep_geocode(self, query, result, forgets=None):
        """Conserva ciò che Nominatim ha risposto a query. forgets è il valore di self.forgets quando
        la si è chiesta: se nel frattempo si è dimenticato un messaggio, la risposta si conserva solo
        se qualcuno parla ancora di quel luogo o di quel punto. True se conservata."""
        with transaction(self.db):
            if forgets is not None and forgets != self.forgets:
                said, shot = self._asked_for()
                kind, key = _geocode_key(query)
                if not ((kind == "search" and key in said) or (kind == "reverse" and key in shot)):
                    return False
            self.db.execute("INSERT OR REPLACE INTO geocodes (query, result, asked_at) VALUES (?, ?, ?)",
                            (query, json.dumps(result, ensure_ascii=False) if result else None, self.clock()))
        return True

    def near(self, latitude, longitude, km, *, kind=None, source=None, since=None, until=None, limit=10):
        """Gli elementi con un luogo entro km chilometri dal punto dato, fra quelli che rispondono ai
        filtri, come (elemento, chilometri), i più vicini per primi."""
        where, params = _filters(kind, None, None, source, None, since, until)
        rows = self.db.execute(
            "SELECT * FROM items WHERE latitude IS NOT NULL AND longitude IS NOT NULL"
            f"{''.join(' AND ' + w for w in where)}", params).fetchall()
        found = sorted((d, r["id"], r) for r in rows
                       if (d := _distance(latitude, longitude, r["latitude"], r["longitude"])) <= km)
        return [(_item(r), round(d, 1)) for d, _, r in found[:limit]]

    def _want_place(self, item_id, source, query, latitude, longitude):
        self.db.execute("INSERT OR REPLACE INTO places_todo (item_id, source, query, latitude, longitude,"
                        " attempts, next_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                        (item_id, source, query, latitude, longitude, self.clock()))

    def _still(self, job):
        """True se in coda c'è ancora proprio questo lavoro (l'utente non ha detto altro nel frattempo)."""
        row = self.db.execute("SELECT source, query, latitude, longitude FROM places_todo WHERE item_id = ?",
                              (job.item_id,)).fetchone()
        return row is not None and tuple(row) == (job.source, job.query, job.latitude, job.longitude)

    def _change(self, item_id, changes):
        if changes:
            self.db.execute(f"UPDATE items SET {', '.join(f'{k} = ?' for k in changes)}, updated_at = ? WHERE id = ?",
                            (*changes.values(), self.clock(), item_id))

    def _words(self, item_id, chat_id, message_id):
        """Le parole che un messaggio ha detto di un elemento, o None."""
        row = self.db.execute("SELECT words FROM mentions WHERE item_id = ? AND chat_id = ? AND message_id = ?",
                              (item_id, chat_id, message_id)).fetchone()
        return row[0] if row else None

    def _mention(self, item_id, chat_id, message_id, sent_at, brings, words):
        """Il messaggio porta l'elemento (brings) o ne parla, con queste parole: le sue di prima
        si sostituiscono. Un messaggio che lo porta resta tale anche se poi ne parla soltanto."""
        self.db.execute(
            "INSERT INTO mentions (item_id, chat_id, message_id, sent_at, brings, words) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (item_id, chat_id, message_id) DO UPDATE SET words = excluded.words,"
            " sent_at = excluded.sent_at, brings = MAX(brings, excluded.brings)",
            (item_id, chat_id, message_id, sent_at, int(brings), words or None))

    def _settle(self, item_id, now):
        """Un messaggio non porta più l'elemento: se nessun altro lo porta si cancella (con le sue
        parole e il suo significato), altrimenti passa al primo che lo porta ancora."""
        other = self.db.execute("SELECT chat_id, message_id, sent_at FROM mentions WHERE item_id = ? AND brings"
                                " ORDER BY sent_at, message_id LIMIT 1", (item_id,)).fetchone()
        if other is None:
            self.db.execute("DELETE FROM items WHERE id = ?", (item_id,))
            return
        self.db.execute("UPDATE items SET chat_id = ?, message_id = ?, sent_at = ?, updated_at = ? WHERE id = ?",
                        (other["chat_id"], other["message_id"], other["sent_at"], now, item_id))
        self._gather(item_id, now)

    def _gather(self, item_id, now):
        """La nota dell'elemento: le parole dei messaggi che lo portano, poi quelle dei commenti, in
        ordine di tempo, una volta sola."""
        words = [r[0] for r in self.db.execute(
            "SELECT words FROM mentions WHERE item_id = ? AND words IS NOT NULL"
            " ORDER BY brings DESC, sent_at, message_id",
            (item_id,))]
        note = "\n".join(dict.fromkeys(words)) or None
        self.db.execute("UPDATE items SET note = ?, updated_at = ? WHERE id = ? AND note IS NOT ?",
                        (note, now, item_id, note))


def parse_link(url):
    """Indirizzo pulito, chiave di riconoscimento, piattaforma e sito di un link.

    La chiave ignora protocollo, www., barra finale, frammento e ordine dei parametri, e
    riconduce le forme brevi (youtu.be) a quella completa: lo stesso video è lo stesso link.
    """
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = f":{parts.port}" if parts.port else ""
    except ValueError:  # indirizzo malformato (porta non valida, IPv6 rotto): si tiene com'è
        return Link(url, url, "web", None)
    site = _bare_host(host)
    platform = next((name for name, (_, domains) in PLATFORMS.items()
                     if any(site == d or site.endswith("." + d) for d in domains)), "web")
    dropped = PLATFORM_TRACKING.get(platform, set())
    params = [] if dropped is None else [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.startswith("utm_") and k not in TRACKING and k not in dropped]
    clean = urlunsplit((parts.scheme.lower(), host + port, parts.path, urlencode(params), parts.fragment))
    path = parts.path.rstrip("/")
    key_site, key_params = site, sorted(params)
    if platform == "youtube":
        video = dict(params).get("v")
        if site == "youtu.be" and path:
            path, video = "/watch", path.lstrip("/")
        key_site = "youtube.com"
        if path == "/watch" and video:
            key_params = [("v", video)]
    elif platform == "x":
        key_site = "x.com"
    key = key_site + port + path
    if key_params:
        key += "?" + urlencode(key_params)
    return Link(clean, key, platform, site)


def platform_label(platform):
    """Il nome della piattaforma come si scrive, o None per un sito qualunque."""
    return PLATFORMS.get(platform, (None,))[0]


def _bare_host(host):
    for prefix in ("www.", "m.", "mobile."):
        if host.startswith(prefix):
            return host[len(prefix):]
    return host


def _origin(draft):
    if draft.source == "link":
        return "link:" + parse_link(draft.url).key
    file_id = (draft.media or {}).get("file_unique_id")
    return f"file:{file_id}" if draft.source in FILES and file_id else None


def unique(drafts):
    """Una volta sola ciascuno, nell'ordine dato: un link ripetuto nel messaggio conta una volta."""
    seen, out = set(), []
    for draft in drafts:
        origin = _origin(draft) or ("note", draft.source)
        if origin not in seen:
            seen.add(origin)
            out.append(draft)
    return out


def _values(draft):
    if draft.source not in SOURCES:
        raise ValueError(f"ingresso sconosciuto: {draft.source}")
    link = parse_link(draft.url) if draft.source == "link" else None
    return {"source": draft.source, "url": link and link.url, "platform": link and link.platform,
            "site": link and link.site, "title": draft.title, "note": draft.note or None,
            "kind": draft.kind, "topics": json.dumps(list(draft.topics), ensure_ascii=False) if draft.topics else None,
            "summary": draft.summary,
            "media": json.dumps(draft.media, ensure_ascii=False) if draft.media else None,
            "extraction": "complete" if draft.source == "note" and not draft.look_up else "pending"}


def _match(text, words):
    """La query FTS5 per le parole di un testo: ogni parola tra virgolette, così nessun
    carattere diventa sintassi; da tre lettere in su vale anche come inizio di parola."""
    terms = re.findall(r"\w+", text)
    if not terms:
        return None
    return (" AND " if words == "all" else " OR ").join(
        f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in terms)


def _item(row):
    return Item(
        id=row["id"], chat_id=row["chat_id"], message_id=row["message_id"], source=row["source"],
        url=row["url"], platform=row["platform"], site=row["site"], kind=row["kind"], title=row["title"],
        authors=json.loads(row["authors"]) if row["authors"] else [],
        topics=json.loads(row["topics"]) if row["topics"] else [], summary=row["summary"],
        note=row["note"], content=row["content"], extraction=row["extraction"], place=row["place"],
        latitude=row["latitude"], longitude=row["longitude"], taken_at=row["taken_at"],
        media=json.loads(row["media"]) if row["media"] else {}, sent_at=row["sent_at"],
        saved_at=row["saved_at"], read_error=row["read_error"], read_full=bool(row["read_full"]),
        retryable=bool(row["retryable"]),
        updated_at=row["updated_at"], reading=row["reading"], place_source=row["place_source"],
    )


def _filters(kind, platform, site, source, extraction, since, until):
    """Le condizioni SQL dei filtri esatti, con i loro parametri."""
    where, params = [], []
    for column, value in (("kind", kind), ("platform", platform), ("source", source), ("extraction", extraction)):
        if value is not None:
            values = (value,) if isinstance(value, str) else tuple(value)
            where.append(f"items.{column} IN ({', '.join('?' * len(values))})")
            params += values
    if site:
        site = _bare_host(site.strip().lower())
        where.append("(items.site = ? OR substr(items.site, -?) = ?)")
        params += [site, len(site) + 1, "." + site]
    # per una foto o un video conta il giorno dello scatto, se si sa; per il resto quello dell'invio
    if since is not None:
        where.append("COALESCE(items.taken_at, items.sent_at) >= ?")
        params.append(since)
    if until is not None:
        where.append("COALESCE(items.taken_at, items.sent_at) < ?")
        params.append(until)
    return where, params


def _distance(lat1, lon1, lat2, lon2):
    """I chilometri fra due punti sulla Terra (formula dell'emisenoverso)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(a)))


def _plain(text):
    """Il testo in minuscolo e senza accenti, per confrontare parole come fa la ricerca."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))


def _statements(script):
    """Le istruzioni di uno script SQL, una per una: executescript chiuderebbe la transazione.
    I trigger contengono punti e virgola: un'istruzione finisce solo dove sqlite3 la dà completa."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement.strip()
            statement = ""
