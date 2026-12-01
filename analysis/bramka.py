"""Odtwarzanie sesji lub obserwacja rosnącego CSV. Opcjonalne porównanie z V1."""
import argparse
import csv
import time
from pathlib import Path
from collections import defaultdict
from dane import Reader
from cechy import BrakDanych, features
from model import train
from przejscia import BIN, Gate, background


def run(args, events, reports):
    gate = Gate(background(args.empty), args.start)
    profile = train(args.trening) if args.trening else None
    reader = Reader(args.csv)
    pending = defaultdict(list)
    window = []
    current = None
    latest = -1
    bad = late = 0
    try:
        # Live także zaczyna od początku pliku, aby odtworzyć pełny bilans.
        while True:
            rows = reader.read_new()
            for row in rows:
                idx = row[0]//BIN
                if current is not None and idx < current:
                    late += 1
                    continue
                pending[idx].append(row)
                latest = max(latest, idx)
            if current is None and pending:
                current = min(pending)
            # Live czeka 1 s na spóźnione paczki. Replay zna cały plik.
            limit = latest-5 if args.live else latest
            while current is not None and current <= limit:
                chunk = sorted(pending.pop(current, []), key=lambda r:r[0])
                window.extend(chunk)
                quality, event = gate.step(current, chunk)
                bad += quality != "OK"
                end = (current+1)*BIN
                if event:
                    events.writerow([end/1e6, event, gate.people, gate.balance])
                if (current+1)%20 == 0:
                    v1 = ""
                    if profile:
                        params, model = profile
                        try:
                            v1 = model.classify(features(window,end-4_000_000,params)) or "NIEJEDNOZNACZNE"
                        except BrakDanych:
                            v1 = "BRAK_DANYCH"
                    reports.writerow([end/1e6, gate.people, gate.balance, bad, late, v1])
                    print(f"{end/1e6:.1f} s | V2 pokój={gate.people}, bilans={gate.balance}, "
                          f"braki={bad}, spóźnione={late} | V1={v1}", flush=True)
                    window = []
                    bad = 0
                current += 1
            if not args.live:
                break
            time.sleep(.2)
    finally:
        reader.file.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("empty")
    p.add_argument("csv")
    p.add_argument("--trening", help="Manifest V1 do równoległego porównania")
    p.add_argument("--start", type=int, default=0, help="Osoby w pokoju na początku CSV")
    p.add_argument("--live", action="store_true")
    p.add_argument("--wynik", default="proba", help="Prefiks nowych plików wynikowych")
    args = p.parse_args()
    paths = [Path(args.wynik+s) for s in ("_zdarzenia.csv","_okna.csv")]
    if args.start < 0 or any(path.exists() for path in paths):
        p.error("Sprawdź początkową obsadę i podaj nowy prefiks wyników")
    with paths[0].open("x", newline="", buffering=1) as ef, paths[1].open("x", newline="", buffering=1) as rf:
        events, reports = csv.writer(ef), csv.writer(rf)
        events.writerow(["potwierdzenie_s","zdarzenie","osoby_pokoj","bilans"])
        reports.writerow(["koniec_s","v2_osoby_pokoj","v2_bilans","braki_bin","spoznione_lacznie","v1_z1_z2"])
        try:
            run(args, events, reports)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
