"""photos.py: il luogo e il momento dello scatto dall'EXIF di un JPEG o di un HEIC, costruiti qui
byte per byte; e nulla da una foto compressa da Telegram o da dati guasti."""

import builtins
import datetime
import shutil
import struct
import tempfile
import time
import unittest
from pathlib import Path

from sazed_agent import photos
from sazed_agent.photos import HEAD, MAX_EXIF, Shot, shot, shot_of

ASCII, LONG, RATIONAL = 2, 4, 5


def tiff(ifds, order="<"):
    """Un TIFF con le directory date, in ordine: ogni voce è (tag, tipo, quanti, byte); ("ifd", n)
    come byte è il puntatore alla directory n."""
    starts, pos = [], 8
    for entries in ifds:
        starts.append(pos)
        pos += 2 + 12 * len(entries) + 4
    out = bytearray(b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "I", 8)
    data = bytearray()
    for entries in ifds:
        out += struct.pack(order + "H", len(entries))
        for tag, kind, count, raw in entries:
            if isinstance(raw, tuple):
                raw = struct.pack(order + "I", starts[raw[1]])
            if len(raw) <= 4:
                field = raw.ljust(4, b"\0")
            else:
                field = struct.pack(order + "I", pos + len(data))
                data += raw
            out += struct.pack(order + "HHI", tag, kind, count) + field
        out += struct.pack(order + "I", 0)
    return bytes(out + data)


def exif(latitude=None, longitude=None, when=None, zone=None, order="<"):
    """L'EXIF di uno scatto: coordinate come gradi, primi e secondi, data e fuso."""
    def dms(value):
        value = abs(value)
        d, rest = int(value), (abs(value) - int(value)) * 60
        m, s = int(rest), round((rest - int(rest)) * 60 * 100)
        return struct.pack(order + "6I", d, 1, m, 1, s, 100)

    main, sub = [], [[], []]
    if when:
        sub[0].append((0x9003, ASCII, 20, when.encode() + b"\0"))
        if zone:
            sub[0].append((0x9011, ASCII, 7, zone.encode() + b"\0"))
    if latitude is not None:
        sub[1] += [(1, ASCII, 2, b"N\0" if latitude >= 0 else b"S\0"), (2, RATIONAL, 3, dms(latitude)),
                   (3, ASCII, 2, b"E\0" if longitude >= 0 else b"W\0"), (4, RATIONAL, 3, dms(longitude))]
    main += [(0x8769, LONG, 1, ("ifd", 1)), (0x8825, LONG, 1, ("ifd", 2))]
    return tiff([main, sub[0], sub[1]], order)


def jpeg(tiff_bytes=None):
    """Un JPEG (solo intestazioni): APP0, l'APP1 con l'EXIF se c'è, poi i dati compressi."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0"
    app1 = b"\xff\xe1" + struct.pack(">H", 8 + len(tiff_bytes)) + b"Exif\0\0" + tiff_bytes if tiff_bytes else b""
    return b"\xff\xd8" + app0 + app1 + b"\xff\xda\0\x08immagine" + b"\xff\xd9"


def heic(tiff_bytes, gap=0, length=None):
    """Un HEIC (solo i box che servono): ftyp, meta con iinf e iloc, mdat con l'elemento Exif, dopo
    gap byte d'immagine; length, se c'è, è la lunghezza dell'elemento secondo iloc."""
    def box(kind, body):
        return struct.pack(">I4s", 8 + len(body), kind) + body

    def full(kind, version, body):
        return box(kind, bytes([version, 0, 0, 0]) + body)

    blob = struct.pack(">I", 6) + b"Exif\0\0" + tiff_bytes
    ftyp = box(b"ftyp", b"heic\0\0\0\0mif1heic")
    iinf = full(b"iinf", 0, struct.pack(">H", 2) + full(b"infe", 2, struct.pack(">HH4s", 1, 0, b"hvc1") + b"\0")
                + full(b"infe", 2, struct.pack(">HH4s", 2, 0, b"Exif") + b"\0"))

    def meta(offset):
        iloc = full(b"iloc", 0, bytes([0x44, 0x00]) + struct.pack(">H", 1)
                    + struct.pack(">HHHII", 2, 0, 1, offset, length or len(blob)))
        return full(b"meta", 0, full(b"hdlr", 0, b"\0" * 4 + b"pict" + b"\0" * 13) + iinf + iloc)

    offset = len(ftyp) + len(meta(0)) + 8 + gap
    return ftyp + meta(offset) + box(b"mdat", b"\0" * gap + blob)


class PhotosTest(unittest.TestCase):
    def test_a_jpeg_sent_as_a_file_says_where_and_when(self):
        found = shot(jpeg(exif(37.0755, 15.2866, "2026:08:12 18:30:05", "+02:00")))
        self.assertEqual(found, Shot(37.0755, 15.2866, int(datetime.datetime(
            2026, 8, 12, 16, 30, 5, tzinfo=datetime.timezone.utc).timestamp())))

    def test_an_iphone_heic_too(self):
        found = shot(heic(exif(37.0755, 15.2866, "2026:08:12 18:30:05", "+02:00", order=">")))
        self.assertEqual((found.latitude, found.longitude), (37.0755, 15.2866))

    def test_south_and_west_are_negative_and_a_date_without_zone_is_local(self):
        found = shot(jpeg(exif(-33.8568, -70.6483, "2026:01:05 09:00:00")))
        self.assertEqual((found.latitude, found.longitude), (-33.8568, -70.6483))
        self.assertEqual(found.taken_at, int(time.mktime((2026, 1, 5, 9, 0, 0, 0, 0, -1))))

    def test_a_photo_compressed_by_telegram_or_broken_says_nothing(self):
        self.assertIsNone(shot(jpeg()))  # Telegram toglie l'EXIF alle foto
        self.assertIsNone(shot(b"\x89PNG\r\n\x1a\n" + b"\0" * 40))
        self.assertIsNone(shot(b""))
        broken = jpeg(exif(37.0755, 15.2866, "2026:08:12 18:30:05"))
        self.assertIsNone(shot(broken[:60]))  # tagliato a metà
        self.assertIsNone(shot(heic(b"MM\0*\0\0\0\x08\xff\xff")))  # directory fuori dal file

    def test_null_island_and_impossible_dates_are_ignored(self):
        found = shot(jpeg(exif(0.0, 0.0, "2026:08:12 18:30:05")))
        self.assertEqual((found.latitude, found.longitude), (None, None))  # il GPS non aveva la posizione
        self.assertIsNone(shot(jpeg(exif(None, None, "0000:00:00 00:00:00"))))



class FilesTest(unittest.TestCase):
    """shot_of: dal file, senza mai leggerlo tutto."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.read = 0
        real_open = builtins.open

        def counting_open(*args, **kwargs):
            file = real_open(*args, **kwargs)
            read = file.read

            def counted(size=-1):
                data = read(size)
                self.read += len(data)
                return data
            file.read = counted
            return file
        photos.open = counting_open
        self.addCleanup(delattr, photos, "open")

    def photo(self, data, size=None):
        path = self.dir / "foto"
        with open(path, "wb") as file:
            file.write(data)
            if size:
                file.truncate(size)  # il resto dell'immagine: zeri, senza occupare il disco
        return path

    def test_a_big_jpeg_is_read_only_at_its_start(self):
        path = self.photo(jpeg(exif(37.0755, 15.2866, "2026:08:12 18:30:05", "+02:00")), size=200_000_000)
        self.assertEqual(shot_of(path).latitude, 37.0755)
        self.assertLessEqual(self.read, HEAD)

    def test_a_heic_with_its_exif_far_from_the_start_is_found_without_reading_the_rest(self):
        path = self.photo(heic(exif(37.0755, 15.2866, "2026:08:12 18:30:05", "+02:00", order=">"), gap=3 * HEAD))
        self.assertEqual(shot_of(path).longitude, 15.2866)
        self.assertLessEqual(self.read, HEAD + MAX_EXIF)

    def test_a_heic_that_claims_a_huge_exif_costs_at_most_one_more_megabyte(self):
        data = heic(exif(37.0755, 15.2866, "2026:08:12 18:30:05", order=">"), gap=2 * HEAD, length=1 << 31)
        path = self.photo(data, size=len(data) + 50_000_000)
        shot_of(path)  # dice ciò che trova nel primo MB dell'elemento, o nulla: mai un errore
        self.assertLessEqual(self.read, HEAD + MAX_EXIF)

    def test_a_file_that_is_gone_says_nothing(self):
        self.assertIsNone(shot_of(self.dir / "sparita"))


if __name__ == "__main__":
    unittest.main()
