"""Odporne profile statystyczne obsady dwóch stref."""
import csv
from itertools import groupby
from pathlib import Path

import numpy as np
from cechy import BrakDanych, calibrate, features
from dane import OKNO, recording


def sessions(manifest):
    root = Path(manifest).resolve().parent
    with open(manifest, encoding="utf-8-sig", newline="") as f:
        for record in csv.DictReader(f):
            a, b = int(record["z1"]), int(record["z2"])
            if min(a, b) < 0:
                raise ValueError("Ujemna liczba osób")
            yield (root / record["plik"]).resolve(), f"{a},{b}"


def windows(rows, params):
    previous = None
    for index, group in groupby(rows, key=lambda r: r[0]//OKNO):
        if previous is not None:
            for _ in range(previous + 1, index):
                yield None
        previous = index
        try:
            yield features(list(group), index*OKNO, params)
        except BrakDanych:
            yield None


class Profiles:
    def __init__(self, groups):
        self.labels = list(groups)
        self.centers = np.stack([np.median(groups[k], axis=0) for k in groups])
        deviations = [np.abs(np.asarray(groups[k])-center)
                      for k, center in zip(self.labels, self.centers)]
        # Wspólna skala wewnątrz klas i dolne ograniczenie dla cech prawie stałych.
        noise = np.median([np.median(d, axis=0) for d in deviations], axis=0)
        span = np.ptp(self.centers, axis=0)
        self.scale = np.maximum(1.4826*noise, np.maximum(0.1*span, 1e-6))
        self.radius = [max(0.25, 1.25*np.quantile(self.distance(d), 0.95))
                       for d in deviations]

    def distance(self, deviations):
        return np.minimum(deviations/self.scale, 8).mean(axis=-1)

    def classify(self, vector):
        distances = self.distance(np.abs(self.centers-vector))
        best, second = np.argsort(distances)[:2]
        if distances[best] > self.radius[best] or distances[best] >= 0.9*distances[second]:
            return None
        return self.labels[best]


def train(manifest):
    files = list(sessions(manifest))
    empty = [row for path, label in files if label == "0,0" for row in recording(path)]
    params = calibrate(empty)
    groups = {}
    for path, label in files:
        good = [v for v in windows(recording(path), params) if v is not None]
        if not good:
            raise ValueError(f"{path}: brak użytecznych okien")
        groups.setdefault(label, []).extend(good)
        print(f"{path.name}: {len(good)} okien {label}")
    if len(groups) < 2 or any(len(v)<5 for v in groups.values()):
        raise ValueError("Potrzebne co najmniej dwie klasy i 5 poprawnych okien na klasę.")
    return params, Profiles(groups)
