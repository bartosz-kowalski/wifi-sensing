"""Rejestracja pomiarów sześciu kierunków z jednego UART. Format: time_us i amplituda."""
import argparse
import csv
import json
import time
from collections import Counter
from pathlib import Path

from lacza import NAMES, PAIRS
# Zgodnie z formatem: CSI_DATA,round,time_us,tx,rx,rssi,noise_floor,dropped,len,"[v0,v1,...]"
HEADER = ["type", "round", "time_us", "tx", "rx", "rssi", "noise_floor", "dropped", "len", "data", "uart_arrival_us"]

def parse_line(line, arrival):
    row = next(csv.reader([line.decode("ascii")], strict=True))
    if len(row) != 10 or row[0] != "CSI_DATA":
        raise ValueError("format CSI")
    
    rnd, time_us, tx, rx, rssi, noise, dropped, length = map(int, row[1:9])
    if not (0 <= tx <= 2 and 0 <= rx <= 2 and tx != rx):
        raise ValueError("role nadajnika i odbiornika")
    
    values = json.loads(row[9])
    if (not 1 <= rnd < 2**32 or dropped < 0 or length != len(values)
            or type(values) is not list):
        raise ValueError("niepoprawne dane CSI")
    
    return [*row[:9], json.dumps(values, separators=(",", ":")), arrival]

def capture(port, writer):
    pending = b""
    counts = [Counter() for _ in PAIRS]
    malformed = 0
    origin = time.monotonic_ns()
    next_status = time.monotonic() + 1
    
    try:
        while True:
            chunk = port.read(min(4096, port.in_waiting or 1))
            arrival = (time.monotonic_ns() - origin) // 1000
            lines = (pending + chunk).split(b"\n")
            pending = lines.pop()
            if len(pending) > 4096:
                pending = b""
                
            for line in lines:
                command = line.rstrip(b"\r")
                if command in (b"CMD_OK,start", b"CMD_ERR,start"):
                    print(command.decode("ascii"), flush=True)
                if not line.startswith(b"CSI_DATA,"):
                    continue
                    
                try:
                    row = parse_line(line.rstrip(b"\r"), arrival)
                except (ValueError, csv.Error):
                    malformed += 1
                    continue
                    
                tx, rx = int(row[3]), int(row[4])
                link = PAIRS.index((tx, rx))
                stats = counts[link]
                
                writer.writerow(row)
                stats["zapisane"] += 1
                stats["dropped_UART"] = int(row[7])
                
            if time.monotonic() >= next_status:
                print_stats(counts, malformed)
                next_status = time.monotonic() + 1
    except KeyboardInterrupt:
        print_stats(counts, malformed)

def print_stats(counts, malformed):
    links = " | ".join(f"{NAMES[i]}: {c['zapisane']}" for i, c in enumerate(counts))
    print(f"{links} | błędne linie: {malformed}", flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port")
    parser.add_argument("csv", type=Path)
    parser.add_argument("--baud", type=int, default=921600)
    parser.add_argument("--start", action="store_true")
    args = parser.parse_args()
    import serial

    try:
        with serial.Serial(args.port, args.baud, timeout=.1) as port, \
                args.csv.open("x", encoding="utf-8", newline="", buffering=1) as output:
            writer = csv.writer(output)
            writer.writerow(HEADER)
            port.reset_input_buffer()
            if args.start:
                time.sleep(2)
                port.write(b"start\n")
                port.flush()
            print("Zapis (nowy format amplitudy). Ctrl+C kończy.", flush=True)
            capture(port, writer)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")

if __name__ == "__main__":
    main()