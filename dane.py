"""CSV rejestratora. Czasy rund i osobne serie amplitud (tylko amplituda, nowy format)."""
import csv
import json
import os
from collections import Counter
import numpy as np

from lacza import MAC, PAIRS
OKNO = 4_000_000  # mikrosekundy

def smooth_csi(data, window_size=3):
    """Prosty filtr wygładzający (odpowiednik dolnoprzepustowego) dla sygnału CSI."""
    if len(data) < window_size:
        return data
    # Używamy splotu z oknem uśredniającym wzdłuż osi czasu (axis=0)
    kernel = np.ones(window_size) / window_size
    smoothed = np.apply_along_axis(lambda m: np.convolve(m, kernel, mode='valid'), axis=0, arr=data)
    # Ze względu na mode='valid', tablica jest krótsza. Uzupełniamy powielając brzegi.
    pad_front = (window_size - 1) // 2
    pad_back = window_size - 1 - pad_front
    if len(smoothed) > 0:
        return np.vstack([
            np.tile(smoothed[0], (pad_front, 1)),
            smoothed,
            np.tile(smoothed[-1], (pad_back, 1))
        ])
    return data

class Reader:
    def __init__(self, path):
        self.file = open(path, "rb")
        try:
            self.header = next(csv.reader([self.file.readline().decode("utf-8-sig")]))
            # Nowy nagłówek oczekuje: type, round, time_us, tx, rx, rssi, noise_floor, dropped, len, data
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
                
                link = PAIRS.index((int(r["tx"]), int(r["rx"])))
                t = int(r["time_us"])
                raw = json.loads(r["data"])
                
                # Walidacja wg nowej logiki (brak naprzemiennej fazy/amplitudy, sama amplituda)
                if (t < 0 or not isinstance(raw, list) or not raw 
                        or len(raw) != int(r.get("len", len(raw)))
                        or any(type(v) is not int or not -128 <= v <= 127 for v in raw)):
                    raise ValueError("wartości CSI")
                
                # Wartości w raw to teraz gotowe amplitudy int8 z przedziału -128, 127 (lub 0-255).
                # Zabezpieczamy np.abs(), gdyby wpadły liczby ujemne z racji rzutowania
                rows.append((t, link, np.abs(np.array(raw, dtype=float))))
            except (ValueError, TypeError, csv.Error):
                self.bad["odrzucone"] += 1
                
        sorted_rows = sorted(rows, key=lambda row: row[0])
        # Aplikujemy wygładzanie po posegregowaniu do łączy
        if sorted_rows:
            smoothed_rows = []
            for link_idx in range(6):
                link_data = [(t, l, a) for t, l, a in sorted_rows if l == link_idx]
                if not link_data:
                    continue
                times, links, amps = zip(*link_data)
                amps_matrix = np.stack(amps)
                amps_smoothed = smooth_csi(amps_matrix)
                smoothed_rows.extend(zip(times, links, amps_smoothed))
            return sorted(smoothed_rows, key=lambda row: row[0])
        return sorted_rows

def recording(path):
    reader = Reader(path)
    try:
        rows = reader.read_new()
        if reader.bad:
            print(path, dict(reader.bad))
        return rows
    finally:
        reader.file.close()