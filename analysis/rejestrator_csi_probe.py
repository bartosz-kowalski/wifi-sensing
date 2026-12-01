"""Rejestracja CSI LLTF oraz ramek Probe Request (sniffer) z dwóch odbiorników."""
import argparse
import csv
import hashlib
import json
import os
import queue
import re
import sys
import threading
import time
from contextlib import ExitStack
from collections import Counter

FIELDS = ("type slot mac rssi noise_floor rate sig_mode mcs cwb channel "
          "secondary_channel timestamp_us first_word_invalid dropped len data").split()
PROBE_FIELDS = ("pc_time_us timestamp station port label device_id "
                "seq rssi mac ssid").split()

LINKS = ("24:6f:28:aa:bb:01", "24:6f:28:aa:bb:02")

# Konfiguracja sniffera (IE Fingerprinting)
RSSI_THRESHOLD = -65
FIXED_HW_TAGS = {1, 45, 50}
KNOWN_DEVICES = {
    # "e2408765e3": "iPhone (Broadcom BCM4387)",
}


def parse_frame(line, station, arrival_us, expected_len):
    row, = csv.reader([line.decode("ascii")], strict=True)
    if len(row) != len(FIELDS) or row[0] != "CSI_DATA":
        raise ValueError("format ramki")
    radio_mac = row[2].lower()
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", radio_mac):
        raise ValueError("MAC")
    list(map(int, row[3:15]))
    values = json.loads(row[15])
    if (type(values) is not list or len(values) != expected_len
            or int(row[14]) != expected_len or int(row[12]) != 0
            or any(type(v) is not int or not -128 <= v <= 127 for v in values)):
        raise ValueError("niepoprawne CSI")
    row[2] = LINKS[station]
    return row + [radio_mac, station + 1, arrival_us]


def parse_probe_hex(hex_str):
    """Probe Request bez FCS, w postaci wysyłanej przez wifi_sniffer.c."""
    frame = bytes.fromhex(hex_str)
    if len(frame) < 24 or frame[0] != 0x40:
        raise ValueError("nagłówek Probe Request")
    pos = 24
    core = bytearray()
    has_ht = False
    ssid = ""
    while pos < len(frame):
        if pos + 2 > len(frame):
            raise ValueError("ucięty nagłówek IE")
        tag, size = frame[pos:pos + 2]
        end = pos + 2 + size
        if end > len(frame):
            raise ValueError("ucięta zawartość IE")
        if tag == 0:
            ssid = frame[pos + 2:end].decode("utf-8", errors="replace")
        elif tag in FIXED_HW_TAGS:
            core.extend(frame[pos:end])
            has_ht |= tag == 45
        elif tag in {191, 255}:
            core.append(tag)
        pos = end
    if not has_ht:
        return None
    return (hashlib.sha256(core).hexdigest()[:10],
            int.from_bytes(frame[22:24], "little") >> 4,
            frame[10:16].hex(":"), ssid or "<ukryte>")


def process_probe(item, writer, last_seen, aliases, threshold, wall_origin):
    line, station, port, arrival = item
    try:
        prefix, strength, payload = line.decode("ascii").split(",")
        rssi = int(strength)
        if rssi < threshold:
            return "slaby"
        info = parse_probe_hex(payload)
    except ValueError:
        return "bledne"
    if info is None:
        return "bez_HT"
    fingerprint, seq, mac, ssid = info
    device = aliases.setdefault(mac, fingerprint)
    key = station, device, ssid
    if arrival - last_seen.get(key, -3_000_000) < 3_000_000:
        return "wyciszone"
    last_seen[key] = arrival
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S",
                              time.localtime(wall_origin + arrival / 1e6))
    writer.writerow([arrival, timestamp, station + 1, port,
                     KNOWN_DEVICES.get(device, "NIEZNANE"), device, seq, rssi, mac, ssid])
    return "zapisane"


def decode_probes(inbox, output, counts, threshold, wall_origin):
    writer = csv.writer(output)
    last_seen, aliases = {}, {}
    while True:
        item = inbox.get()
        if item is None:
            output.flush()
            return
        status = process_probe(item, writer, last_seen, aliases, threshold, wall_origin)
        counts[item[1]][status] += 1


class Batch:
    """Stan jednej stacji. None = pojedyncze rekordy, 0 = pomiń uszkodzony blok."""
    def __init__(self):
        self.expected = None
        self.lines = []

    def feed(self, line, station, arrival, length, counts):
        if line.startswith(b"CSI_BEGIN,"):
            if self.expected:
                counts["batch_err"] += 1
            self.lines.clear()
            self.expected = 0
            try:
                n = int(line.split(b",", 1)[1])
                if not 1 <= n <= 64:
                    raise ValueError()
                self.expected = n
            except ValueError:
                counts["batch_err"] += 1
        elif line == b"CSI_END":
            expected, lines = self.expected, self.lines
            self.expected, self.lines = None, []
            if not expected or len(lines) != expected:
                counts["batch_err"] += 1
                return []
            try:
                rows = [parse_frame(raw, station, arrival, length) for raw in lines]
                times = [int(row[11]) for row in rows]
                if any(not 0 <= t < 2**32 for t in times):
                    raise ValueError("timestamp_us poza uint32")
                offsets = [(times[-1] - t) % (2**32) for t in times]
                if offsets[0] > 4_000_000 or offsets != sorted(offsets, reverse=True):
                    raise ValueError("kolejność lub czas trwania paczki")
            except (ValueError, csv.Error):
                counts["batch_err"] += 1
                return []
            for row, offset in zip(rows, offsets):
                row[-1] = arrival - offset
            counts["batch_ok"] += 1
            return [row for row in rows if row[-1] >= 0]
        elif line.startswith(b"CSI_DATA,"):
            if self.expected is None:
                try:
                    return [parse_frame(line, station, arrival, length)]
                except (ValueError, csv.Error):
                    counts["CSI_bledne"] += 1
            elif self.expected and len(self.lines) < self.expected:
                self.lines.append(line)
            elif self.expected:
                self.expected = 0
                self.lines.clear()
        return []


def capture(port, station, writer, lock, stop, inbox, counts, expected_len, origin):
    pending = b""
    discard = False
    batch = Batch()
    while not stop.is_set():
        chunk = port.read(min(8192, port.in_waiting or 1))
        arrival = (time.monotonic_ns() - origin) // 1000
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        for line in lines:
            if discard:
                discard = False
                continue
            line = line.rstrip(b"\r")
            if line.startswith(b"CSI_"):
                rows = batch.feed(line, station, arrival, expected_len, counts)
                if rows:
                    with lock:
                        writer.writerows(rows)
                    counts["CSI_ok"] += len(rows)
            elif line.startswith(b"PROBE,"):
                counts["PROBE_rx"] += 1
                try:
                    inbox.put_nowait((line, station, port.port, arrival))
                except queue.Full:
                    counts["PROBE_pelna_kolejka"] += 1
        if len(pending) > 8192:
            discard = True
            pending = b""


def guarded(stop, errors, function, *args):
    try:
        function(*args)
    except Exception as exc:
        errors.put(f"{threading.current_thread().name}: {exc}")
        stop.set()


def report(rx, probes):
    for i in range(2):
        print(f"STA{i+1}: CSI zapisane={rx[i]['CSI_ok']} błędne={rx[i]['CSI_bledne']} | "
              f"paczki OK={rx[i]['batch_ok']} odrzucone={rx[i]['batch_err']} | "
              f"PROBE odebrane={rx[i]['PROBE_rx']} kolejka_pełna={rx[i]['PROBE_pelna_kolejka']} "
              + " ".join(f"{key}={probes[i][key]}" for key in
                         ("zapisane", "slaby", "bez_HT", "wyciszone", "bledne")), flush=True)


def main():
    import serial

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port1")
    parser.add_argument("port2")
    parser.add_argument("csv", help="Ścieżka wyjściowa CSV dla danych CSI")
    parser.add_argument("--probe-csv", default=None,
                        help="Opcjonalna ścieżka CSV dla sniffera (domyślnie <csv>_probes.csv)")
    parser.add_argument("--baud", type=int, default=921600)
    parser.add_argument("--len", type=int, default=128, dest="length")
    parser.add_argument("--rssi", type=int, default=RSSI_THRESHOLD,
                        help="Minimalny próg RSSI dla sniffera (domyślnie -65 dBm)")
    args = parser.parse_args()

    if args.port1.casefold() == args.port2.casefold() or args.length <= 0 or args.length % 2:
        parser.error("Podaj dwa różne porty i dodatnią, parzystą długość CSI.")

    if args.probe_csv is None:
        base, ext = os.path.splitext(args.csv)
        args.probe_csv = f"{base}_probes{ext or '.csv'}"

    paths = (args.csv, args.probe_csv)
    if os.path.abspath(paths[0]) == os.path.abspath(paths[1]) or any(map(os.path.exists, paths)):
        parser.error("Podaj dwie różne, nowe ścieżki CSV.")
    rx, probes = [Counter(), Counter()], [Counter(), Counter()]
    lock, stop = threading.Lock(), threading.Event()
    inbox, errors = queue.Queue(maxsize=512), queue.Queue()
    with ExitStack() as stack:
        ports = [stack.enter_context(serial.Serial(name, args.baud, timeout=0.1))
                 for name in (args.port1, args.port2)]
        csi, probe = [stack.enter_context(open(p, "x", newline="", encoding="utf-8",
                                                buffering=1)) for p in paths]
        writer = csv.writer(csi)
        writer.writerow(FIELDS + ["radio_mac", "station", "pc_time_us"])
        csv.writer(probe).writerow(PROBE_FIELDS)
        for port in ports:
            port.reset_input_buffer()
        origin = time.monotonic_ns()
        worker = threading.Thread(name="PROBE", target=guarded, args=(
            stop, errors, decode_probes, inbox, probe, probes, args.rssi, time.time()))
        worker.start()
        readers = []
        try:
            for i, port in enumerate(ports):
                thread = threading.Thread(name=port.port, target=guarded, args=(
                    stop, errors, capture, port, i, writer, lock, stop, inbox,
                    rx[i], args.length, origin))
                thread.start()
                readers.append(thread)
            print("Nagrywanie. Ctrl+C kończy zapis.", flush=True)
            while not stop.wait(1):
                report(rx, probes)
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            for thread in readers:
                thread.join()
            while worker.is_alive():
                try:
                    inbox.put(None, timeout=0.1)
                    break
                except queue.Full:
                    continue
            worker.join()
    report(rx, probes)
    if not errors.empty():
        sys.exit(errors.get())


if __name__ == "__main__":
    try:
        main()
    except OSError as exc:
        sys.exit(str(exc))