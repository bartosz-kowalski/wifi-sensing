"""Dwa okna obecnego podglądu: pomiar CSI i widok po filtracji."""

import argparse
from collections import defaultdict
from pathlib import Path
import subprocess
import sys

import numpy as np

import podglad
from dane import Reader, recording
from filtr_czasteczkowy import FiltrBoku
from lacza import PAIRS
from przejscia import BIN, background, block, score


BOKI = (
    ((0, 1), (1, 0)),
    ((0, 2), (2, 0)),
    ((1, 2), (2, 1)),
)


class ReaderPoFiltracji(Reader):
    def __init__(self, path, parametry, tlo_amplitud):
        super().__init__(path)
        self.parametry = parametry
        self.tlo_amplitud = tlo_amplitud
        self.okna = defaultdict(list)
        self.nastepne = None
        self.boki = [
            (PAIRS.index(a), PAIRS.index(b), FiltrBoku(seed=i))
            for i, (a, b) in enumerate(BOKI)
        ]

    def ocena_kierunku(self, rows, link):
        maska, odniesienie, prog, _ = self.parametry[link]
        probki = block(rows, link)
        if probki is None or probki.shape[1] != len(maska):
            return None
        return score(probki, maska, odniesienie) / prog

    def filtruj_okno(self, rows):
        wagi = {}
        for a, b, filtr in self.boki:
            wynik = filtr.krok(
                self.ocena_kierunku(rows, a),
                self.ocena_kierunku(rows, b),
            )
            if wynik is not None:
                wagi[a] = wagi[b] = wynik

        wynikowe = []
        for czas, link, amplituda in rows:
            if link not in wagi:
                continue
            tlo = self.tlo_amplitud[link]
            amplituda = np.asarray(amplituda, dtype=float)
            if amplituda.shape == tlo.shape:
                widok = tlo + wagi[link] * (amplituda - tlo)
                wynikowe.append((czas, link, widok))
        return wynikowe

    def read_new(self):
        nowe = super().read_new()
        if not nowe:
            return []

        if self.nastepne is None:
            self.nastepne = min(row[0] for row in nowe) // BIN

        for row in nowe:
            indeks = row[0] // BIN
            if indeks >= self.nastepne:
                self.okna[indeks].append(row)

        if not self.okna:
            return []

        # Pozostaw poprzednie i bieżące okno otwarte na spóźnione
        # rekordy z kierunku powrotnego.
        najnowsze = max(self.okna)
        gotowe = []
        while self.nastepne < najnowsze - 1:
            rows = self.okna.pop(self.nastepne, [])
            gotowe.extend(self.filtruj_okno(rows))
            self.nastepne += 1
        return gotowe


def uruchom_widok(tryb, tlo, argumenty):
    import matplotlib.pyplot as plt

    if tryb == "filtr":
        parametry = background(tlo)
        if len(parametry) != 6:
            raise ValueError("Nagranie tła musi zawierać sześć kierunków CSI.")

        grupy = defaultdict(list)
        for _, link, amplituda in recording(tlo):
            grupy[link].append(amplituda)
        tlo_amplitud = {
            link: np.median(np.stack(probki), axis=0)
            for link, probki in grupy.items()
        }

        # Podmieniamy źródło próbek tylko w procesie drugiego okna.
        def czytnik(path):
            return ReaderPoFiltracji(path, parametry, tlo_amplitud)

        podglad.Reader = czytnik

    oryginalny_setup = podglad.setup_figure
    nazwa = "CSI — pomiar" if tryb == "surowy" else "CSI — po filtracji"

    def setup_z_nazwa(*args, **kwargs):
        wynik = oryginalny_setup(*args, **kwargs)
        plt.gcf().canvas.manager.set_window_title(nazwa)
        return wynik

    podglad.setup_figure = setup_z_nazwa
    sys.argv = ["podglad.py", *argumenty]
    podglad.main()


def main():
    parser = argparse.ArgumentParser(
        description="Porównanie CSI przed i po filtracji na żywo.",
        allow_abbrev=False,
    )
    parser.add_argument("--tlo", type=Path, required=True)
    parser.add_argument("--widok", choices=("surowy", "filtr"),
                        help=argparse.SUPPRESS)
    args, pozostale = parser.parse_known_args()
    argumenty = [*pozostale, "--tlo", str(args.tlo)]

    if args.widok:
        uruchom_widok(args.widok, args.tlo, argumenty)
        return

    if not args.tlo.is_file():
        parser.error(f"Nie znaleziono nagrania tła: {args.tlo}")

    procesy = []
    try:
        for tryb in ("surowy", "filtr"):
            procesy.append(subprocess.Popen([
                sys.executable, str(Path(__file__).resolve()),
                "--widok", tryb, *argumenty,
            ]))
        for proces in procesy:
            proces.wait()
    except KeyboardInterrupt:
        pass
    finally:
        for proces in procesy:
            if proces.poll() is None:
                proces.terminate()
        for proces in procesy:
            proces.wait()


if __name__ == "__main__":
    main()