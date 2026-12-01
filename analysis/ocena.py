"""Uruchom: py ocena.py trening.csv test.csv"""
import argparse
from collections import Counter
from model import sessions, train, windows
from dane import recording


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trening")
    parser.add_argument("test")
    args = parser.parse_args()
    known = {p for p, _ in sessions(args.trening)}
    tests = list(sessions(args.test))
    if any(p in known for p, _ in tests):
        parser.error("Pliki testowe muszą pochodzić z osobnych nagrań.")
    params, model = train(args.trening)
    decided = correct = total = 0
    table = Counter()
    for path, truth in tests:
        rows = recording(path)
        if not rows:
            raise ValueError(f"{path}: brak ramek do oceny")
        for feat in windows(rows, params):
            prediction = "BRAK_DANYCH" if feat is None else model.classify(feat)
            table[truth, prediction or "NIEJEDNOZNACZNE"] += 1
            total += 1
            decided += prediction in model.labels
            correct += prediction == truth
    for (truth, pred), number in sorted(table.items()):
        print(f"Faktycznie ({truth}) -> wynik {pred}: {number}")
    print(f"Poprawna para stref / wszystkie okna: {correct}/{total}")
    print(f"Poprawna para / wydane decyzje: {correct}/{decided}")
    print(f"Okna z decyzją / wszystkie: {decided}/{total}")


if __name__ == "__main__":
    main()
