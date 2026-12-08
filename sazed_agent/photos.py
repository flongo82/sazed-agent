"""Dove e quando è stata scattata una foto, dai suoi dati EXIF (R8): le coordinate GPS e il
momento dello scatto. Solo la libreria standard: il formato TIFF dell'EXIF si legge a mano, dentro
un JPEG (il segmento APP1) o un HEIC dell'iPhone (l'elemento "Exif" del box meta).

Telegram toglie questi dati dalle foto mandate come foto (compresse) e li lascia in quelle mandate
come file: per le prime non si trova nulla, ed è normale. Una foto con dati guasti o inattesi non
è un errore: semplicemente non dice dove né quando.
"""

import datetime
import struct
import time
from dataclasses import dataclass

TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}
EXIF_IFD, GPS_IFD = 0x8769, 0x8825
DATE_TIME, DATE_TIME_ORIGINAL, OFFSET_TIME_ORIGINAL = 0x0132, 0x9003, 0x9011
LAT_REF, LAT, LON_REF, LON = 1, 2, 3, 4
MAX_ENTRIES = 512
HEAD = 1 << 20      # dal file si legge solo l'inizio: l'EXIF di un JPEG sta nei primi 64 KB, il box meta
MAX_EXIF = 1 << 20  # di un HEIC subito dopo ftyp; l'elemento Exif di un HEIC, ovunque sia, al più un MB


@dataclass(frozen=True)
class Shot:
    latitude: float | None = None
    longitude: float | None = None
    taken_at: int | None = None   # istante Unix; senza fuso nei dati, l'ora è quella del computer


def shot_of(path):
    """Come shot, da un file, senza mai leggerlo tutto: l'inizio e, di un HEIC, il pezzo con l'EXIF."""
    try:
        with open(path, "rb") as file:
            def fetch(start, length):
                file.seek(start)
                return file.read(min(length, MAX_EXIF))
            return shot(file.read(HEAD), fetch)
    except OSError:
        return None


def shot(data, fetch=None):
    """Il luogo e il momento dello scatto di una foto (i suoi byte, o l'inizio con fetch(inizio,
    lunghezza) per il resto), o None se non li dice."""
    try:
        tiff = (_jpeg_exif(data) if data[:2] == b"\xff\xd8"
                else _heif_exif(data, fetch) if data[4:8] == b"ftyp" else None)
        found = _from_tiff(tiff) if tiff else None
    except (struct.error, IndexError, ValueError, OverflowError, UnicodeError):
        return None
    return found if found and (found.latitude is not None or found.taken_at is not None) else None


def _jpeg_exif(data):
    """Il TIFF dell'EXIF dentro un JPEG: il segmento APP1 che inizia con "Exif"."""
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker in (0xD9, 0xDA):  # fine dell'immagine, o i dati compressi: niente più segmenti
            return None
        if marker == 0xFF:  # riempimento
            i += 1
            continue
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        segment = data[i + 4:i + 2 + length]
        if marker == 0xE1 and segment.startswith(b"Exif\0\0"):
            return segment[6:]
        i += 2 + length
    return None


def _heif_exif(data, fetch=None):
    """Il TIFF dell'EXIF dentro un HEIC/HEIF: l'elemento di tipo "Exif" dal box meta (iinf dice
    quale, iloc dove sta)."""
    meta = next((body for kind, body in _boxes(data, 0, len(data)) if kind == b"meta"), None)
    if meta is None:
        return None
    start, end = meta[0] + 4, meta[1]  # meta è un FullBox: 4 byte di versione e flag
    children = dict((kind, body) for kind, body in _boxes(data, start, end) if kind in (b"iinf", b"iloc"))
    if b"iinf" not in children or b"iloc" not in children:
        return None
    item = _exif_item(data, *children[b"iinf"])
    where = _location(data, *children[b"iloc"], item) if item is not None else None
    if where is None:
        return None
    start, length = where
    blob = (data[start:start + length] if fetch is None or start + length <= len(data)
            else fetch(start, length))
    offset = struct.unpack(">I", blob[:4])[0]  # dove inizia il TIFF, dopo questi 4 byte
    return blob[4 + offset:]


def _boxes(data, start, end):
    """I box ISOBMFF fra start ed end, come (tipo, (inizio del contenuto, fine))."""
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack(">I4s", data[i:i + 8])
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", data[i + 8:i + 16])[0], 16
        elif size == 0:
            size = end - i
        if size < head or i + size > end:
            return
        yield kind, (i + head, i + size)
        i += size


def _exif_item(data, start, end):
    version = data[start]
    count_size = 2 if version == 0 else 4
    i = start + 4 + count_size
    for kind, (body, stop) in _boxes(data, i, end):
        if kind != b"infe" or data[body] < 2:
            continue
        id_size = 2 if data[body] == 2 else 4
        item_id = int.from_bytes(data[body + 4:body + 4 + id_size], "big")
        item_type = data[body + 4 + id_size + 2:body + 4 + id_size + 6]
        if item_type == b"Exif":
            return item_id
    return None


def _location(data, start, end, wanted):
    """(posizione nel file, lunghezza) del primo pezzo dell'elemento wanted, secondo iloc."""
    version = data[start]
    i = start + 4
    sizes = data[i] >> 4, data[i] & 0x0F, data[i + 1] >> 4, data[i + 1] & 0x0F if version in (1, 2) else 0
    offset_size, length_size, base_size, index_size = sizes
    i += 2
    id_size = 2 if version < 2 else 4
    count = int.from_bytes(data[i:i + id_size], "big")
    i += id_size

    def number(size):
        nonlocal i
        value = int.from_bytes(data[i:i + size], "big") if size else 0
        i += size
        return value

    for _ in range(min(count, MAX_ENTRIES)):
        item_id = number(id_size)
        method = number(2) & 0x0F if version in (1, 2) else 0
        number(2)  # data_reference_index
        base = number(base_size)
        extents = number(2)
        found = None
        for _ in range(min(extents, MAX_ENTRIES)):
            if version in (1, 2) and index_size:
                number(index_size)
            offset, length = number(offset_size), number(length_size)
            if found is None:
                found = (base + offset, length)
        if item_id == wanted and method == 0 and found:  # 0: i dati stanno nel file
            return found if i <= end else None
    return None


def _from_tiff(tiff):
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None or struct.unpack(order + "H", tiff[2:4])[0] != 42:
        return None
    main = _ifd(tiff, struct.unpack(order + "I", tiff[4:8])[0], order)
    exif = _ifd(tiff, _number(main.get(EXIF_IFD), order), order) if EXIF_IFD in main else {}
    gps = _ifd(tiff, _number(main.get(GPS_IFD), order), order) if GPS_IFD in main else {}
    latitude = _coordinate(gps.get(LAT), gps.get(LAT_REF), b"S", 90, order)
    longitude = _coordinate(gps.get(LON), gps.get(LON_REF), b"W", 180, order)
    if latitude is None or longitude is None or (latitude, longitude) == (0.0, 0.0):
        latitude = longitude = None
    when = _text(exif.get(DATE_TIME_ORIGINAL)) or _text(main.get(DATE_TIME))
    return Shot(latitude, longitude, _instant(when, _text(exif.get(OFFSET_TIME_ORIGINAL))))


def _ifd(tiff, offset, order):
    """Le voci di una directory TIFF: tag -> (tipo, quanti, byte del valore)."""
    if not offset or offset + 2 > len(tiff):
        return {}
    count = struct.unpack(order + "H", tiff[offset:offset + 2])[0]
    entries = {}
    for n in range(min(count, MAX_ENTRIES)):
        at = offset + 2 + 12 * n
        if at + 12 > len(tiff):
            break
        tag, kind, many = struct.unpack(order + "HHI", tiff[at:at + 8])
        size = TYPE_SIZES.get(kind, 0) * many
        if not size or size > 65536:
            continue
        if size <= 4:
            raw = tiff[at + 8:at + 8 + size]
        else:
            where = struct.unpack(order + "I", tiff[at + 8:at + 12])[0]
            raw = tiff[where:where + size]
        if len(raw) == size:
            entries[tag] = (kind, many, raw)
    return entries


def _number(entry, order):
    kind, _, raw = entry
    return struct.unpack(order + ("H" if kind == 3 else "I"), raw[:2 if kind == 3 else 4])[0]


def _text(entry):
    return entry[2].split(b"\0")[0].decode("ascii", "replace").strip() if entry and entry[0] == 2 else None


def _coordinate(entry, reference, negative, limit, order):
    """Gradi, primi e secondi (tre razionali) in gradi decimali, con il segno del riferimento."""
    if not entry or entry[0] != 5 or entry[1] < 3:
        return None
    parts = struct.unpack(order + "6I", entry[2][:24])
    if 0 in parts[1::2]:
        return None
    degrees, minutes, seconds = (parts[k] / parts[k + 1] for k in (0, 2, 4))
    value = degrees + minutes / 60 + seconds / 3600
    if reference and reference[2][:1] == negative:
        value = -value
    return round(value, 6) if abs(value) <= limit else None


def _instant(when, offset):
    """L'istante di "AAAA:MM:GG hh:mm:ss", con il fuso (+02:00) se lo dice, altrimenti nell'ora del
    computer. None se non è una data sensata."""
    if not when:
        return None
    try:
        moment = datetime.datetime.strptime(when[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    if not 1990 <= moment.year <= 2100:
        return None
    if offset:
        try:
            zone = datetime.datetime.strptime(offset, "%z").tzinfo
            return int(moment.replace(tzinfo=zone).timestamp())
        except ValueError:
            pass
    return int(time.mktime(moment.timetuple()))
