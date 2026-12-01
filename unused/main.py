import argparse
import time
from dane import Reader, OKNO
from cechy import BrakDanych, features
from model import train


def update(rows, params, model):
    if not rows:
        return "BRAK DANYCH — brak nowych ramek"
    start = rows[-1][0] + 1 - OKNO
    try:
        vector = features(rows, start, params)
    except BrakDanych as exc:
        return f"BRAK DANYCH — {exc}"
    label = model.classify(vector)
    if label is None:
        return "NIEJEDNOZNACZNE — słabe dopasowanie lub zbliżone profile"
    z1, z2 = map(int, label.split(","))
    return f"Z1={z1}  Z2={z2}  łącznie={z1+z2}"


def main():
    parser = argparse.ArgumentParser(description="Estymacja obsady dwóch stref co 4 s")
    parser.add_argument("manifest")
    parser.add_argument("live_csv")
    args = parser.parse_args()
    params, model = train(args.manifest)
    reader = Reader(args.live_csv)
    try:
        reader.skip_existing()
        deadline = time.monotonic() + 4
        print("Monitoring od końca CSV. Ctrl+C kończy.", flush=True)
        while True:
            time.sleep(max(0, deadline-time.monotonic()))
            rows = reader.read_new()
            print(time.strftime("%H:%M:%S"), update(rows, params, model),
                  f"| błędne wiersze od startu: {sum(reader.bad.values())}", flush=True)
            deadline += 4
            if deadline <= time.monotonic():
                deadline = time.monotonic()+4
    except KeyboardInterrupt:
        pass
    finally:
        reader.file.close()


if __name__ == "__main__":
    main()
