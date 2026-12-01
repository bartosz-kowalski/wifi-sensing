"""CSV rejestratora -> (time_us, link, amplituda) dla każdego wiersza CSI.

Format kolumny data z firmware: 51 podnośnych (-26..-1, +2..+26), każda jako
para (część urojona, część rzeczywista), czyli 102 liczby int8:
    [im0, re0, im1, re1, ...]
Amplituda podnośnej k to sqrt(re_k^2 + im_k^2) -> 51 wartości na wiersz.
"""
import csv
import json
import os
from collections import Counter
import numpy as np

from lacza import PAIRS
OKNO = 4_000_000  # mikrosekundy

# Pierwsze rundy po starcie HOST-a mają niepewne znaczniki czasu: node, który
# jeszcze nie usłyszał nowego HOST-a, używa starego zegara (w logach nawet
# 18 s różnicy), a filtr zegara potrzebuje kilku rund, żeby się ustalić.
WARMUP_ROUNDS = 3


def amplitudes(raw):
    """102 liczby (im, re, im, re, ...) -> 51 amplitud podnośnych."""
    values = np.array(raw, dtype=float)
    imag = values[0::2]
    real = values[1::2]
    return np.hypot(real, imag)


class Reader:
    def __init__(self, path):
        self.file = open(path, "rb")
        try:
            self.header = next(csv.reader([self.file.readline().decode("utf-8-sig")]))
            # Nagłówek: type, round, time_us, tx, rx, rssi, noise_floor, dropped, len, data
            for name in ("time_us", "tx", "rx", "data"):
                self.header.index(name)
        except (ValueError, StopIteration, UnicodeError) as exc:
            self.file.close()
            raise ValueError(f"{path}: wymagany nagłówek z time_us, tx, rx i data") from exc
        self.bad = Counter()

    def skip_existing(self):
        self.file.seek(-1, 2)
        self.skip_fragment = self.file.read(1) != b"\n"

    def read_new(self):
        rows = []
        end = self.file.seek(0, 1)
        limit = os.fstat(self.file.fileno()).st_size
        while end < limit:
            line = self.file.readline(limit - end)
            if not line.endswith(b"\n"):
                self.file.seek(end)
                break
            end += len(line)
            if getattr(self, "skip_fragment", False):
                self.skip_fragment = False
                continue
            try:
                fields = next(csv.reader([line.decode("ascii")], strict=True))
                if len(fields) != len(self.header):
                    raise ValueError("liczba kolumn")
                r = dict(zip(self.header, fields))

                if "round" in r and int(r["round"]) <= WARMUP_ROUNDS:
                    self.bad["rozgrzewka"] += 1
                    continue

                link = PAIRS.index((int(r["tx"]), int(r["rx"])))
                t = int(r["time_us"])
                raw = json.loads(r["data"])

                if (t < 0 or not isinstance(raw, list) or not raw
                        or len(raw) % 2 != 0
                        or len(raw) != int(r.get("len", len(raw)))
                        or any(type(v) is not int or not -128 <= v <= 127 for v in raw)):
                    raise ValueError("wartości CSI")

                rows.append((t, link, amplitudes(raw)))
            except (ValueError, TypeError, csv.Error):
                self.bad["odrzucone"] += 1

        # Bez wygładzania między pakietami: każdy pakiet ma własne wzmocnienie
        # (AGC), więc uśrednianie surowych amplitud sąsiednich pakietów miesza
        # różne skale. Normalizacja na pakiet dzieje się dalej (cechy, przejscia).
        return sorted(rows, key=lambda row: row[0])


def recording(path):
    reader = Reader(path)
    try:
        rows = reader.read_new()
        rejected = {k: v for k, v in reader.bad.items() if k != "rozgrzewka"}
        if rejected:
            print(path, rejected)
        return rows
    finally:
        reader.file.close()
