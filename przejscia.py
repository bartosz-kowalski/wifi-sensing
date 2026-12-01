"""Bramka statystyczna A (korytarz) -> B (pokój)."""
from itertools import groupby
import numpy as np
from dane import recording
from lacza import NAMES

BIN = 200_000
MIN_SAMPLES = 2

def block(rows, link):
    a = [amp for _, i, amp in rows if i == link]
    if len(a) < MIN_SAMPLES:
        return None
    if len({len(v) for v in a}) != 1:
        return None
    return np.stack(a)

def score(a, mask, reference):
    x = a[:, mask]
    x = x / np.maximum(x.mean(axis=1, keepdims=True), 1e-9)
    return float(np.median(np.mean(np.abs(x-reference), axis=1)))

def background(path):
    rows = recording(path)
    bins = [list(g) for _, g in groupby(rows, key=lambda r: r[0]//BIN)]
    params = []
    links = sorted({i for _, i, _ in rows})
    for link in links:
        groups = [a for g in bins if (a := block(g, link)) is not None]
        if len(groups) < 10:
            raise ValueError(f"{NAMES[link]}: za mało przedziałów tła")
        a = np.vstack(groups)
        mask = a.any(axis=0)
        x = a[:, mask]
        ref = np.median(x/np.maximum(x.mean(axis=1, keepdims=True), 1e-9), axis=0)
        scores = np.array([score(g, mask, ref) for g in groups])
        center = np.median(scores)
        mad = np.median(np.abs(scores-center))
        high = max(np.quantile(scores, .99), center+5*1.4826*mad, center+1e-6)
        params.append((mask, ref, high, center+.55*(high-center)))
    return params

class Gate:
    def __init__(self, params, initial=0):
        self.params = params
        self.people = initial
        self.balance = 0
        self.groups = ((0,), (1,)) if len(params) == 2 else ((0, 2), (1, 3), (4, 5))
        self.active = [False] * len(self.groups)
        self.link_active = [False] * len(params)
        self.onsets = {}
        self.quiet = 0
        self.armed = False
        self.ambiguous = False
        self.loss_tolerance = 0  # Licznik tolerancji utraty pakietów
        self.MAX_LOSS_BINS = 3   # Pozwól na 3 puste przedziały z rzędu (600 ms) bez resetu

    def step(self, index, rows):
        measured = []
        for i, (mask, ref, high, low) in enumerate(self.params):
            a = block(rows, i)
            valid = a is not None and a.shape[1] == len(mask)
            active = score(a, mask, ref) > (low if self.link_active[i] else high) if valid else None
            self.link_active[i] = bool(active)
            measured.append(active)
            
        flags = [any(measured[i] for i in group) for group in self.groups]
        
        # Jeśli straciliśmy sygnał, zużywaj bufor tolerancji.
        if any(all(measured[i] is None for i in group) for group in self.groups[:2]):
            self.loss_tolerance += 1
            if self.loss_tolerance > self.MAX_LOSS_BINS:
                # Twardy reset bramki, jeśli strata trwała zbyt długo
                self.active = [False] * len(self.groups)
                self.link_active = [False] * len(self.params)
                self.onsets.clear()
                self.armed = self.ambiguous = False
                self.quiet = 0
                self.loss_tolerance = 0
                return "BRAK_DANYCH", None
            else:
                # Brak danych, ale bramka czeka (soft state retention)
                return "BRAK_DANYCH_IGNOROWANY", None
        
        # Zresetuj tolerancję, jeśli przyszły normalne pakiety
        self.loss_tolerance = 0
        
        event = None
        if any(flags):
            self.quiet = 0
            if self.armed:
                for i, flag in enumerate(flags):
                    if flag and not self.active[i]:
                        if i < 2 and i in self.onsets:
                            self.ambiguous = True
                        self.onsets.setdefault(i, index)
                if self.onsets and index-min(self.onsets.values()) > 15:
                    self.ambiguous = True
        else:
            self.quiet += 1
            if self.quiet >= 2:
                if self.onsets:
                    event = "NIEPELNE"
                    if self.ambiguous:
                        event = "NIEJEDNOZNACZNE"
                    elif 0 in self.onsets and 1 in self.onsets:
                        lag = self.onsets[1]-self.onsets[0]
                        event = "NIEJEDNOZNACZNE"
                        if 1 <= abs(lag) <= 10:
                            # Logika dla nowego niesymetrycznego układu (wejście/wyjście)
                            event = "WEJSCIE" if lag > 0 else "WYJSCIE"
                            delta = 1 if lag > 0 else -1
                            self.balance += delta
                            self.people = max(0, self.people+delta)
                    elif 2 in self.onsets:
                        event = "RUCH_PRZY_PROGU"
                self.armed = True
                self.onsets.clear()
                self.ambiguous = False
        self.active = flags
        return "OK", event