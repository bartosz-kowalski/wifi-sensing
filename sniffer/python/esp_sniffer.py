import serial
import hashlib
import time
from scapy.all import Dot11, Dot11ProbeReq, Dot11Elt

SERIAL_PORT = "COM3"
BAUD_RATE = 115200
RSSI_THRESHOLD = -65

KNOWN_DEVICES = {
    "2a889dc5a6": "lucian",
    "35dd3b9dca": "iPhone ja i bartek",
    "ef84cae9e1": "mikolaj"
}

# Tagi 1 (Supported Rates), 45 (HT Caps), 50 (Ext Rates) są identyczne w każdej ramce 802.11n/ac/ax
FIXED_HW_TAGS = {1, 45, 50}

def parse_probe_hex(hex_str):
    try:
        raw_bytes = bytes.fromhex(hex_str)
        pkt = Dot11(raw_bytes)
    except Exception:
        return None

    if not pkt.haslayer(Dot11ProbeReq):
        return None

    seq_num = (pkt.SC >> 4) if pkt.SC is not None else -1
    core_bytes = bytearray()
    present_tags = []
    ssid = ""

    elt = pkt.getlayer(Dot11Elt)
    while elt:
        tag_id = elt.ID
        present_tags.append(tag_id)

        if tag_id == 0 and elt.info:
            ssid = elt.info.decode("utf-8", errors="ignore")
        elif tag_id in FIXED_HW_TAGS:
            core_bytes.append(tag_id)
            core_bytes.append(elt.len)
            core_bytes.extend(elt.info)
        elif tag_id in {191, 255}:
            # Zapisujemy sam fakt obsługi Wi-Fi 5 (191) / Wi-Fi 6 (255), bez zmiennych pól dynamicznych
            core_bytes.append(tag_id)

        elt = elt.payload.getlayer(Dot11Elt)

    # Ignorujemy ramki "okrojone" bez tagu 45 (HT Capabilities), które zaburzają spójność ID
    if 45 not in present_tags:
        return None

    stable_id = hashlib.sha256(core_bytes).hexdigest()[:10]
    return {
        "id": stable_id,
        "seq": seq_num,
        "mac": pkt.addr2,
        "ssid": ssid if ssid else "<ukryte>"
    }

def main():
    print(f"Łączenie z ESP32 na porcie {SERIAL_PORT}...")
    ser = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=1)
    print(f"Nasłuchuję (próg sygnału: {RSSI_THRESHOLD} dBm)...\n")

    last_seen = {}
    mac_alias_map = {}

    while True:
        line = ser.readline().decode("utf-8", errors="ignore").strip()
        if not line.startswith("PROBE,"):
            continue

        parts = line.split(",")
        if len(parts) != 3:
            continue

        try:
            rssi = int(parts[1])
        except ValueError:
            continue

        if rssi < RSSI_THRESHOLD:
            continue

        info = parse_probe_hex(parts[2])
        if not info:
            continue

        mac = info["mac"]
        raw_id = info["id"]

        if mac in mac_alias_map:
            fp_id = mac_alias_map[mac]
        else:
            mac_alias_map[mac] = raw_id
            fp_id = raw_id

        now = time.time()
        # Wyciszamy duplikaty dla pary (ID urządzenia + szukane SSID) na 3 sekundy
        dedup_key = (fp_id, info["ssid"])
        if dedup_key in last_seen and (now - last_seen[dedup_key]) < 3.0:
            continue
        last_seen[dedup_key] = now

        label = KNOWN_DEVICES.get(fp_id, "NIEZNANE")
        print(
            f"[{time.strftime('%H:%M:%S')}] "
            f"{label:24} | "
            f"ID: {fp_id} | "
            f"SEQ: {info['seq']:4d} | "
            f"RSSI: {rssi:3d} dBm | "
            f"MAC: {mac} | "
            f"Szuka: {info['ssid']}"
        )

if __name__ == "__main__":
    main()