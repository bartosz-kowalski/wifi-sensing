#!/usr/bin/env python3
"""Wi-Fi sensing in one program: record CSI from the HOST ESP32, filter it,
and show it live.

Live (ESP32 connected to the PC):
    python wifi_sense.py live recording.csv --start --background tlo.csv
    python wifi_sense.py live COM3 recording.csv --start --sniff --background tlo.csv
    (without a port: /dev/ttyUSB0)

Replay a finished recording (same plots, no ESP32 needed):
    python wifi_sense.py replay recording.csv --background tlo.csv
    python wifi_sense.py replay recording.csv --speed 4

What it does:
  1. A background thread reads the serial port. Every CSI_DATA line is saved
     to recording.csv (same format as rejestrator_espnow.py, so the other
     analysis scripts still read it). PROBE lines go to recording_probes.csv.
  2. Every 200 ms, each direction gets a score: how much its packets of the
     last second differ from a short rolling reference (the --reference
     seconds before, skipping 0.5 s). A lasting change (a moved laptop, a
     chair) therefore stops counting after a few seconds; movement does not.
  3. Each score is divided by that direction's threshold. The thresholds
     come from the background recording (--background), scored in exactly
     the same way, times --margin. Without a background file, the first
     --baseline seconds of data are used instead (keep the room empty and
     still then).
     With --directions combined (default) the two directions of a side are
     combined first: each packet's change against its own direction's
     reference, paired with the other direction's packet of the same round
     and averaged per subcarrier. The radios differ (so the raw shapes do),
     but the change caused by a person is nearly the same (correlation ~0.9),
     while the rounding noise is independent, so it partly cancels. One
     score and one threshold per side then (tlo_4: 5-17 % more contrast).
  4. A particle filter (from filtr_czasteczkowy.py) per side of the
     triangle turns the two directions into P(motion). "Motion" switches on
     above 0.55 and off only below 0.30 (hysteresis, no flicker around 0.55).
  5. The window shows the last 30 s: change per direction (shaded where the
     side is in "motion"), P(motion) per side, and a subcarrier heatmap.
     The title says MOTION when any side moves, plus the side that changed
     most. That side is only a hint: one person near the ESPs changes all
     three links (see tlo_4).
  6. Presence (also of a person standing still), once a second:
     - Each direction's average shape of the last 12 s is compared with an
       empty-room reference (from --background, or the first --baseline
       seconds). The deviation is expressed in "calm spreads" (0 = empty).
     - The reference follows slow drift (temperature, humidity) at most
       --slew per second, and not while something moves. A moved chair
       therefore fades out after a few minutes - and so does a person who
       stands still that long.
     - A CUSUM per side adds up what exceeds PRESENCE_ALLOWANCE (each step
       capped), so small but lasting deviations are caught and single
       spikes are not. Presence: on at PRESENCE_ON, off below PRESENCE_OFF.
     - Zone: one strong side -> near that line, two -> near the ESP they
       share, three -> inside the triangle.
     - Press 'e' in the window when the room is empty to re-learn the
       empty room from the last 20 s (do it whenever furniture moved or
       the background file is old).
     - --auto-empty SECONDS does the same automatically, but only half way:
       once the last SECONDS had no motion and every side's deviation stayed
       steady (within AUTO_STEADY), the empty room moves AUTO_BLEND towards
       the last 20 s. Then it waits another SECONDS. Handles a moved chair; a person sitting very still
       for that long is partly absorbed too, so keep it long (300+ s).
  8. Packet noise (how much consecutive packets differ) is printed for the
     background/baseline and in the 10 s report. Good data: ~2-3 %. Above
     4 % a person hardly stands out (motion thresholds get high, presence
     never settles): fix the CSI settings or the setup first.
  7. Every 10 s the console prints packets/s, median signal level and peak
     per direction. Rounding noise is ~0.3 / level per packet (level 20 ->
     1.5 %), so use this to check firmware changes (slot, CSI scaling).

Close the window or press Ctrl+C to stop.
"""
import argparse
import csv
import json
import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np
import matplotlib.pyplot as plt


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

# Directions (tx, rx), in the same order as lacza.py.
PAIRS = ((0, 1), (0, 2), (1, 0), (2, 0), (1, 2), (2, 1))
ROLES = ("HOST", "NODE_1", "NODE_2")

# Sides of the triangle: both directions of each pair of boards.
SIDES = (((0, 1), (1, 0)), ((1, 2), (2, 1)), ((0, 2), (2, 0)))

WARMUP_ROUNDS = 3        # First rounds after HOST start have unreliable timestamps
STEP_S = 0.2             # Filter step: one per 200 ms
SCORE_WINDOW_S = 1.0     # Each score uses the packets of the last second
                         # (~12 per direction; 200 ms alone has only 2-3)
REFERENCE_GAP_S = 0.5    # Rolling reference ends this long before the score window
MIN_REFERENCE_SHAPES = 10
PAIR_MAX_GAP_S = 0.05    # --directions combined: A->B and B->A packets at most this far
                         # apart count as one pair (same round: 1-2 slots apart)
CLOSE_DELAY_S = 0.4      # Score a step this long after it ends
                         # (records from the nodes arrive up to a round late)
MOTION_OFF = 0.30        # Hysteresis: "motion" ends below this P(motion)
                         # (it starts above SideFilter.THRESHOLD = 0.55)
LINE_BIN_S = 0.25        # Line plots: median per 0.25 s
REFRESH_S = 0.5          # Redraw interval
QUALITY_EVERY_S = 10.0   # Print packets/s and signal level per direction this often

# Presence (also a person standing still): deviation from an empty-room
# reference, collected over time with a CUSUM.
PRESENCE_STEP_S = 1.0    # One presence step per second
PRESENCE_AVG_S = 12.0    # Average packets over 12 s to suppress short spikes
PRESENCE_ALLOWANCE = 4.0 # CUSUM: deviation (in calm spreads) that counts as nothing
PRESENCE_CAP = 8.0       # CUSUM: one step adds at most this much (no single spike decides)
PRESENCE_MAX = 24.0      # CUSUM: upper limit, keeping a false onset from staying visible
PRESENCE_ON = 18.0       # Presence switches on at this sum ...
PRESENCE_OFF = 6.0       # ... and off below this (hysteresis)
PRESENCE_STRONG = 0.55   # Zone: sides with at least 55% of the strongest deviation count
RELEARN_S = 10.0         # Key "e": re-learn the empty room from the last 10 s
AUTO_STEADY = 3.0        # --auto-empty: each side's deviation may vary at most this
                         # much (5th-95th percentile, in calm spreads) during the calm time
AUTO_BLEND = 0.8         # --auto-empty: move the reference this far towards the new one
                         # (0.5 = half way, so one wrong refresh is not the whole story)
NEAR_LIMIT_AMP = 100     # Amplitude this high means a value close to the int8 limit (127)
NOISY_PACKET_PCT = 5.0   # Packet noise above this (% of amplitude) is reported as too noisy.
                         # Good data (tlo_4): 1.7-3 %. test_6/7: 3.4-14 %.

DEFAULT_PORT = "/dev/ttyUSB0"

# CSV columns, identical to rejestrator_espnow.py.
CSV_HEADER = ["type", "round", "time_us", "tx", "rx", "rssi", "noise_floor",
              "dropped", "len", "data", "uart_arrival_us"]
PROBE_HEADER = ["uart_arrival_us", "rssi", "frame_hex"]

# Colours.
BLUE = "#257de0"         # direction a -> b
ORANGE = "#f47230"       # direction b -> a
SIDE_COLORS = ("#00b894", "#6a4ce2", "#ee7fac")
SIDE_STYLES = ("-", "--", ":")
TEXT = "#191919"
TEXT2 = "#666666"
GRID = "#e6e6e6"
MOTION_SHADE = "#f2f2f2"


def side_name(side):
    (a, b), _ = side
    return f"{ROLES[a]} ↔ {ROLES[b]}"


# ---------------------------------------------------------------------------
# CSI decoding
# ---------------------------------------------------------------------------

def amplitudes(values):
    """102 numbers (imag, real, imag, real, ...) -> 51 subcarrier amplitudes."""
    v = np.array(values, dtype=float)
    return np.hypot(v[1::2], v[0::2])


def normalized(amp):
    """Divide by the packet mean so the receiver gain (AGC) cancels out."""
    return amp / max(amp.mean(), 1e-9)


def parse_csi_line(text):
    """Parses one CSI_DATA line. Returns the CSV fields, or raises ValueError."""
    fields = next(csv.reader([text], strict=True))
    if len(fields) != 10 or fields[0] != "CSI_DATA":
        raise ValueError("not a CSI_DATA line")
    rnd, time_us, tx, rx, rssi, noise, dropped, length = map(int, fields[1:9])
    values = json.loads(fields[9])
    if (tx, rx) not in PAIRS:
        raise ValueError("bad tx/rx")
    if type(values) is not list or len(values) != length or length % 2 != 0:
        raise ValueError("bad CSI values")
    return fields


# ---------------------------------------------------------------------------
# Particle filter (from filtr_czasteczkowy.py, translated)
# ---------------------------------------------------------------------------

class SideFilter:
    """Filter for one side of the triangle. One step per 200 ms window.

    Three hidden states: calm, disturbance, motion. The particle counts per
    state are kept instead of a list of particles (same result, faster)."""

    THRESHOLD = 0.55
    # Row: previous state. Column: calm, disturbance, motion.
    TRANSITIONS = np.array([[.94, .04, .02],
                            [.72, .24, .04],
                            [.25, .05, .70]])

    def __init__(self, seed=0, count=512):
        self.rng = np.random.default_rng(seed)
        self.count = count
        self.particles = np.array([count, 0, 0])

    def step(self, a, b):
        """a, b: score / threshold of the two directions. Missing: None.
        Returns the probability of motion, or None if a direction is missing."""
        prior = (self.particles / self.count) @ self.TRANSITIONS
        complete = a is not None and b is not None and np.isfinite(a) and np.isfinite(b)
        if complete:
            # Soft "above threshold" per direction. Clipping keeps one
            # extreme peak from dominating.
            x, y = 1 / (1 + np.exp(-np.clip(10 * (np.array([a, b]) - 1), -8, 8)))
            weights = np.array([(1 - x) * (1 - y),
                                (x * (1 - y) + (1 - x) * y) / 2,
                                x * y])
            posterior = prior * weights
            posterior /= posterior.sum()
        else:
            posterior = prior
        self.particles = self.rng.multinomial(self.count, posterior)
        return float(posterior[2]) if complete else None


# ---------------------------------------------------------------------------
# Scores and thresholds (the same code is used live and for the background)
# ---------------------------------------------------------------------------

def score_at(times, shapes, end, reference_s):
    """Score of one direction for the step ending at `end` (seconds).

    times, shapes: numpy arrays of that direction's recent packets.
    Window: [end - SCORE_WINDOW_S, end). Reference: median shape of
    [window start - REFERENCE_GAP_S - reference_s, window start - REFERENCE_GAP_S).
    Score: median over the window's packets of the mean absolute difference
    to the reference (as in przejscia.py).

    Returns (score, reference) or (None, None) if there is not enough data."""
    window_start = end - SCORE_WINDOW_S
    in_window = (times >= window_start) & (times < end)
    ref = reference_at(times, shapes, end, reference_s)
    if not in_window.any() or ref is None:
        return None, None
    diffs = np.mean(np.abs(shapes[in_window] - ref), axis=1)
    return float(np.median(diffs)), ref


def reference_at(times, shapes, end, reference_s):
    """Rolling reference for the score window ending at `end`: median shape of
    [window start - REFERENCE_GAP_S - reference_s, window start - REFERENCE_GAP_S).
    None if there are too few packets."""
    ref_end = end - SCORE_WINDOW_S - REFERENCE_GAP_S
    in_reference = (times >= ref_end - reference_s) & (times < ref_end)
    if in_reference.sum() < MIN_REFERENCE_SHAPES:
        return None
    return np.median(shapes[in_reference], axis=0)


def paired_changes(times_a, shapes_a, ref_a, times_b, shapes_b, ref_b, start, end):
    """Both directions of one side, combined packet by packet.

    For each packet of direction a in [start, end), take the packet of
    direction b closest in time (at most PAIR_MAX_GAP_S away, so from the
    same round). Each packet's change is taken against its OWN direction's
    reference (the two radios differ, the change caused by a person is
    nearly the same: correlation ~0.9 in tlo_4), and the two changes are
    averaged per subcarrier. Independent rounding noise partly cancels.

    Returns (times, values): value = mean absolute averaged change."""
    out_times, out_values = [], []
    in_a = np.where((times_a >= start) & (times_a < end))[0]
    near_b = np.where((times_b >= start - PAIR_MAX_GAP_S) & (times_b < end + PAIR_MAX_GAP_S))[0]
    if len(near_b) == 0:
        return out_times, out_values
    for i in in_a:
        j = near_b[np.argmin(np.abs(times_b[near_b] - times_a[i]))]
        if abs(times_b[j] - times_a[i]) > PAIR_MAX_GAP_S:
            continue
        change = ((shapes_a[i] - ref_a) + (shapes_b[j] - ref_b)) / 2
        out_times.append(times_a[i])
        out_values.append(float(np.mean(np.abs(change))))
    return out_times, out_values


def side_score_at(times_a, shapes_a, times_b, shapes_b, end, reference_s):
    """Score of one side (both directions combined) for the step ending at `end`:
    median over the window's packet pairs (see paired_changes). None if not enough data."""
    ref_a = reference_at(times_a, shapes_a, end, reference_s)
    ref_b = reference_at(times_b, shapes_b, end, reference_s)
    if ref_a is None or ref_b is None:
        return None
    _, values = paired_changes(times_a, shapes_a, ref_a, times_b, shapes_b, ref_b,
                               end - SCORE_WINDOW_S, end)
    if not values:
        return None
    return float(np.median(values))


def threshold_from_scores(scores, margin):
    """margin x max(99.5th percentile, median + 6 x MAD) of calm-room scores."""
    scores = np.array(scores)
    center = np.median(scores)
    mad = np.median(np.abs(scores - center))
    return margin * max(np.quantile(scores, 0.995), center + 6 * 1.4826 * mad, 1e-6)


def thresholds_from_rows(rows, reference_s, margin):
    """Calm-room thresholds per direction, from rows (time_s, link, amplitude).

    Every 200 ms step of the background is scored exactly like live data.
    Threshold = margin x max(99.5th percentile, median + 6 x MAD)."""
    thresholds = {}
    for link in range(len(PAIRS)):
        mine = [(t, normalized(a)) for t, l, a in rows if l == link]
        if len(mine) < MIN_REFERENCE_SHAPES * 3:
            continue
        times = np.array([t for t, _ in mine])
        shapes = np.stack([s for _, s in mine])

        scores = []
        end = times.min() + reference_s + REFERENCE_GAP_S + SCORE_WINDOW_S
        while end <= times.max():
            score, _ = score_at(times, shapes, end, reference_s)
            if score is not None:
                scores.append(score)
            end += STEP_S
        if len(scores) < 20:
            continue

        thresholds[link] = threshold_from_scores(scores, margin)
    return thresholds


def side_thresholds_from_rows(rows, reference_s, margin):
    """Calm-room thresholds per side (both directions combined), from rows
    (time_s, link, amplitude). Scored exactly like live data."""
    times = {}
    shapes = {}
    for link in range(len(PAIRS)):
        mine = [(t, normalized(a)) for t, l, a in rows if l == link]
        if len(mine) < MIN_REFERENCE_SHAPES * 3:
            continue
        times[link] = np.array([t for t, _ in mine])
        shapes[link] = np.stack([s for _, s in mine])

    thresholds = {}
    for s, side in enumerate(SIDES):
        a = PAIRS.index(side[0])
        b = PAIRS.index(side[1])
        if a not in times or b not in times:
            continue
        scores = []
        end = max(times[a].min(), times[b].min()) + reference_s + REFERENCE_GAP_S + SCORE_WINDOW_S
        last = min(times[a].max(), times[b].max())
        while end <= last:
            score = side_score_at(times[a], shapes[a], times[b], shapes[b], end, reference_s)
            if score is not None:
                scores.append(score)
            end += STEP_S
        if len(scores) >= 20:
            thresholds[s] = threshold_from_scores(scores, margin)
    return thresholds


# ---------------------------------------------------------------------------
# Presence: slow empty-room reference + CUSUM
# ---------------------------------------------------------------------------

def average_shape(times, shapes, end):
    """Mean shape of one direction's packets in [end - PRESENCE_AVG_S, end).
    None if there are too few packets."""
    in_window = (times >= end - PRESENCE_AVG_S) & (times < end)
    if in_window.sum() < MIN_REFERENCE_SHAPES:
        return None
    return shapes[in_window].mean(axis=0)


def empty_room_from_shapes(times, shapes):
    """Empty-room reference of one direction, from packets of the empty room.

    Returns [reference shape, calm level, calm spread] or None.
    The calm level and spread describe the deviation of a 12 s average from
    the reference while the room is empty, so a later deviation can be
    expressed in "calm spreads" (like a z-score)."""
    reference = np.median(shapes, axis=0)
    deviations = []
    end = times.min() + PRESENCE_AVG_S
    while end <= times.max():
        average = average_shape(times, shapes, end)
        if average is not None:
            deviations.append(np.mean(np.abs(average - reference)))
        end += PRESENCE_STEP_S
    if len(deviations) < 5:
        return None

    deviations = np.array(deviations)
    level = np.median(deviations)
    spread = 1.4826 * np.median(np.abs(deviations - level))
    spread = max(spread, 0.1 * level, 1e-6)
    return [reference, level, spread]


def empty_room_from_rows(rows):
    """Empty-room references of all directions, from rows (time_s, link, amplitude)."""
    result = {}
    for link in range(len(PAIRS)):
        mine = [(t, normalized(a)) for t, l, a in rows if l == link]
        if len(mine) < MIN_REFERENCE_SHAPES * 3:
            continue
        times = np.array([t for t, _ in mine])
        shapes = np.stack([s for _, s in mine])
        empty = empty_room_from_shapes(times, shapes)
        if empty is not None:
            result[link] = empty
    return result


def empty_room_from_recent(packet_times, packet_shapes, newest):
    """Empty-room references from the packets of the last RELEARN_S seconds.
    packet_times, packet_shapes: the per-direction lists kept by run()."""
    result = {}
    for link in packet_times:
        times = np.array(packet_times[link])
        if len(times) == 0:
            continue
        recent = times >= newest - RELEARN_S
        if recent.sum() < MIN_REFERENCE_SHAPES:
            continue
        empty = empty_room_from_shapes(times[recent], np.stack(packet_shapes[link])[recent])
        if empty is not None:
            result[link] = empty
    return result


def packet_noise_pct(shapes):
    """Fast noise of one direction in % of amplitude: how much consecutive
    packets differ (median of the mean absolute difference, divided by
    sqrt(2) because both packets carry noise). Slow changes (a person) hardly
    count; rounding noise, interference and a bad CSI setting do."""
    if len(shapes) < 3:
        return np.nan
    steps = np.mean(np.abs(np.diff(np.stack(shapes), axis=0)), axis=1)
    return 100 * float(np.median(steps)) / np.sqrt(2)


def report_noise(rows, where):
    """Prints the packet noise per direction of rows (time_s, link, amplitude)
    and warns if it is too high: then thresholds and the empty room are too
    coarse for a person to stand out."""
    print(f"Packet noise in {where} (% of amplitude, good: below {NOISY_PACKET_PCT:.0f}):", flush=True)
    for link in range(len(PAIRS)):
        shapes = [normalized(a) for t, l, a in rows if l == link]
        noise = packet_noise_pct(shapes)
        a, b = PAIRS[link]
        warning = "   <- TOO NOISY (check CSI settings, interference, placement)" \
            if noise > NOISY_PACKET_PCT else ""
        print(f"  {ROLES[a]:>6} -> {ROLES[b]:<6} {noise:5.1f}{warning}", flush=True)


def presence_zone(present, strengths):
    """Turns the per-side presence into a rough zone.

    Only sides that are present and at least PRESENCE_STRONG x the strongest
    one count: 1 side -> near that line, 2 sides -> near the ESP they share,
    3 sides -> inside the triangle."""
    sides = [s for s in range(len(SIDES)) if present[s] and np.isfinite(strengths[s])]
    if not sides:
        return "empty"
    top = max(strengths[s] for s in sides)
    strong = [s for s in sides if strengths[s] >= PRESENCE_STRONG * top]

    if len(strong) == 1:
        return "near the line " + side_name(SIDES[strong[0]])
    if len(strong) == 3:
        return "inside the triangle"
    roles_a = set(SIDES[strong[0]][0])
    roles_b = set(SIDES[strong[1]][0])
    shared = (roles_a & roles_b).pop()
    return "near " + ROLES[shared]


def read_csv_rows(path):
    """Reads a recording -> list of (time_s, link, amplitude, dropped)."""
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                if "round" in r and int(r["round"]) <= WARMUP_ROUNDS:
                    continue
                link = PAIRS.index((int(r["tx"]), int(r["rx"])))
                rows.append((int(r["time_us"]) / 1e6, link,
                             amplitudes(json.loads(r["data"])), int(r.get("dropped") or 0)))
            except (ValueError, KeyError, TypeError):
                continue
    rows.sort(key=lambda row: row[0])
    return rows


# ---------------------------------------------------------------------------
# Data sources (run in a background thread, put items into a queue)
# ---------------------------------------------------------------------------

def serial_worker(port, csv_path, items, stop, send_start, send_sniff):
    """Reads the serial port, saves CSI and PROBE lines, queues CSI for the plots."""
    probes_path = csv_path.with_name(csv_path.stem + "_probes.csv")
    probes_file = None
    probes_writer = None
    origin = time.monotonic_ns()
    pending = b""
    bad = 0

    with csv_path.open("x", encoding="utf-8", newline="", buffering=1) as out:
        writer = csv.writer(out)
        writer.writerow(CSV_HEADER)

        if send_start or send_sniff:
            time.sleep(2)
            port.reset_input_buffer()
            if send_start:
                port.write(b"start\n")
            if send_sniff:
                port.write(b"start_sniff\n")
            port.flush()

        try:
            while not stop.is_set():
                chunk = port.read(min(4096, port.in_waiting or 1))
                if not chunk:
                    continue
                arrival_us = (time.monotonic_ns() - origin) // 1000
                lines = (pending + chunk).split(b"\n")
                pending = lines.pop()
                if len(pending) > 4096:
                    pending = b""

                for raw in lines:
                    line = raw.rstrip(b"\r").decode("ascii", errors="replace")

                    if line.startswith("CSI_DATA,"):
                        try:
                            fields = parse_csi_line(line)
                        except (ValueError, csv.Error):
                            bad += 1
                            continue
                        writer.writerow([*fields, arrival_us])
                        if int(fields[1]) > WARMUP_ROUNDS:
                            link = PAIRS.index((int(fields[3]), int(fields[4])))
                            amp = amplitudes(json.loads(fields[9]))
                            items.put(("csi", int(fields[2]) / 1e6, link, amp, int(fields[7])))

                    elif line.startswith("PROBE,"):
                        parts = line.split(",")
                        if len(parts) != 3:
                            bad += 1
                            continue
                        if probes_file is None:
                            probes_file = probes_path.open("x", encoding="utf-8", newline="", buffering=1)
                            probes_writer = csv.writer(probes_file)
                            probes_writer.writerow(PROBE_HEADER)
                        probes_writer.writerow([arrival_us, parts[1], parts[2]])
                        items.put(("probe",))

                    elif line.startswith(("CMD_", "STATUS", "HELP")):
                        items.put(("text", line))
        finally:
            if probes_file is not None:
                probes_file.close()
            items.put(("text", f"Recording closed: {csv_path} ({bad} malformed lines)"))


def replay_worker(rows, items, stop, speed):
    """Feeds a finished recording at real-time speed (times `speed`)."""
    if not rows:
        items.put(("text", "No CSI rows in the file."))
        return
    first = rows[0][0]
    wall_start = time.monotonic()
    for t, link, amp, dropped in rows:
        if stop.is_set():
            return
        wait = (t - first) / speed - (time.monotonic() - wall_start)
        if wait > 0:
            time.sleep(wait)
        items.put(("csi", t, link, amp, dropped))
    items.put(("text", "Replay finished."))


# ---------------------------------------------------------------------------
# Plot
# ---------------------------------------------------------------------------

def binned_median(times, values, start, end, width):
    """Median per bin of `width` seconds. Empty bins are NaN (shown as gaps)."""
    edges = np.arange(start, end + width, width)
    centers = edges[:-1] + width / 2
    out = np.full(len(centers), np.nan)
    if len(times) == 0:
        return centers, out
    index = np.floor((np.asarray(times) - start) / width).astype(int)
    values = np.asarray(values)
    for b in range(len(centers)):
        in_bin = values[index == b]
        if len(in_bin) > 0:
            out[b] = np.nanmedian(in_bin) if np.isfinite(in_bin).any() else np.nan
    return centers, out


def binned_median_rows(times, matrix, start, end, width):
    """Same as binned_median, for one row of values per packet."""
    edges = np.arange(start, end + width, width)
    out = np.full((len(edges) - 1, matrix.shape[1]), np.nan)
    index = np.floor((np.asarray(times) - start) / width).astype(int)
    for b in range(len(edges) - 1):
        in_bin = matrix[index == b]
        if len(in_bin) > 0:
            out[b] = np.median(in_bin, axis=0)
    return out


def style_axis(ax):
    ax.grid(axis="y", color=GRID)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)


def setup_figure(heat_name, title, combined):
    fig, axes = plt.subplots(6, 1, figsize=(10, 13), sharex=True,
                             gridspec_kw={"height_ratios": [1, 1, 1, 1, 1, 1.3]})
    fig.canvas.manager.set_window_title(title)

    direction_lines = {}
    combined_lines = []
    for ax, side in zip(axes[:3], SIDES):
        for (tx, rx), color, style in zip(side, (BLUE, ORANGE), ("-", "--")):
            line, = ax.plot([], [], color=color, linestyle=style, linewidth=2,
                            label=f"{ROLES[tx]} → {ROLES[rx]}")
            direction_lines[PAIRS.index((tx, rx))] = line
        if combined:
            line, = ax.plot([], [], color=TEXT, linewidth=2.5, label="both, paired (used)")
            combined_lines.append(line)
        ax.set_title(f"Side {side_name(side)}: change vs. reference "
                     "(grey = filter says motion)", loc="left", color=TEXT, fontsize=10)
        ax.set_ylim(0, 5)
        ax.legend(loc="upper left", frameon=False, fontsize=9, ncol=3)
        style_axis(ax)
    axes[1].set_ylabel("change (% of mean amplitude)")

    prob_ax = axes[3]
    side_lines = []
    for side, color, style in zip(SIDES, SIDE_COLORS, SIDE_STYLES):
        line, = prob_ax.plot([], [], color=color, linestyle=style, linewidth=2, label=side_name(side))
        side_lines.append(line)
    prob_ax.axhline(SideFilter.THRESHOLD, color=TEXT2, linestyle=(0, (1, 3)), linewidth=1)
    prob_ax.text(0.995, SideFilter.THRESHOLD, " motion threshold", transform=prob_ax.get_yaxis_transform(),
                 ha="right", va="bottom", fontsize=8, color=TEXT2)
    prob_ax.set_ylim(0, 1.35)            # Room above 1.0 for the legend
    prob_ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0])
    prob_ax.set_title("Filtered probability of motion per side (particle filter, 200 ms steps)",
                      loc="left", color=TEXT, fontsize=10)
    prob_ax.set_ylabel("P(motion)")
    prob_ax.legend(loc="upper left", frameon=False, fontsize=9, ncol=3)
    style_axis(prob_ax)

    presence_ax = axes[4]
    presence_lines = []
    for side, color, style in zip(SIDES, SIDE_COLORS, SIDE_STYLES):
        line, = presence_ax.plot([], [], color=color, linestyle=style, linewidth=2, label=side_name(side))
        presence_lines.append(line)
    presence_ax.axhline(PRESENCE_ALLOWANCE, color=TEXT2, linestyle=(0, (1, 3)), linewidth=1)
    presence_ax.text(0.995, PRESENCE_ALLOWANCE, " counts as nothing below",
                     transform=presence_ax.get_yaxis_transform(),
                     ha="right", va="bottom", fontsize=8, color=TEXT2)
    presence_ax.set_ylim(0, 24)
    presence_ax.set_title("Presence: deviation from the empty room per side (12 s average, in calm spreads)",
                          loc="left", color=TEXT, fontsize=10)
    presence_ax.set_ylabel("deviation")
    presence_ax.legend(loc="upper left", frameon=False, fontsize=9, ncol=3)
    style_axis(presence_ax)

    heat_ax = axes[5]
    heat = heat_ax.imshow(np.full((51, 2), np.nan), aspect="auto", origin="lower",
                          cmap="Blues", vmin=-8, vmax=4, interpolation="nearest")
    bar_ax = heat_ax.inset_axes([1.01, 0, 0.015, 1])
    fig.colorbar(heat, cax=bar_ax, label="dB vs. packet mean")
    heat_ax.set_title(f"{heat_name}: amplitude per subcarrier", loc="left", color=TEXT, fontsize=10)
    heat_ax.set_yticks([0, 25, 50])
    heat_ax.set_yticklabels(["-26", "+2", "+26"])
    heat_ax.set_ylabel("subcarrier")
    heat_ax.set_xlabel("seconds before the newest packet")

    fig.suptitle("Waiting for data…", x=0.01, ha="left", color=TEXT, fontsize=12)
    fig.tight_layout(rect=(0, 0, 0.95, 0.97))
    return fig, axes, direction_lines, combined_lines, side_lines, presence_lines, heat


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def drop_older(times, values, limit):
    """Removes entries older than `limit` from two parallel lists (oldest first)."""
    while times and times[0] < limit:
        times.pop(0)
        values.pop(0)


def run(args, items, stop, title):
    heat_pair = tuple(int(x) for x in args.heatmap.split(","))
    if heat_pair not in PAIRS:
        sys.exit("--heatmap must be two different roles 0..2, e.g. 1,2")
    heat_link = PAIRS.index(heat_pair)
    heat_name = f"{ROLES[heat_pair[0]]} → {ROLES[heat_pair[1]]}"
    links = range(len(PAIRS))

    # Thresholds: from the background file now, or from the first seconds later.
    thresholds = {}         # Per direction (--directions separate)
    side_thresholds = {}    # Per side (--directions combined)
    if args.background:
        background = [(t, l, a) for t, l, a, _ in read_csv_rows(args.background)]
        thresholds = thresholds_from_rows(background, args.reference, args.margin)
        side_thresholds = side_thresholds_from_rows(background, args.reference, args.margin)
        report_noise(background, args.background.name)
        print(f"Thresholds from {args.background}: {len(thresholds)}/6 directions, "
              f"{len(side_thresholds)}/3 sides", flush=True)
        empty_room = empty_room_from_rows(background)
        print(f"Empty room from {args.background}: {len(empty_room)}/6 directions. If it was not "
              "recorded right before, press 'e' in the window once the room is empty.", flush=True)
    else:
        empty_room = {}
    baseline_rows = []
    baseline_done = bool(args.background)

    # The baseline must hold at least ~25 scores (5 s) after the first reference.
    min_baseline = args.reference + REFERENCE_GAP_S + SCORE_WINDOW_S + 5
    if not args.background and args.baseline < min_baseline:
        print(f"--baseline raised to {min_baseline:.1f} s (needs reference + 1.5 s + 5 s of scores)",
              flush=True)
        args.baseline = min_baseline

    # Recent packets per direction: (time, normalized shape). As many seconds
    # as one score needs, or as re-learning the empty room needs.
    keep_s = max(args.reference + REFERENCE_GAP_S + SCORE_WINDOW_S, RELEARN_S) + 1
    packet_times = {link: [] for link in links}
    packet_shapes = {link: [] for link in links}

    # Data for the plots (seconds, HOST clock).
    change_times = {link: [] for link in links}
    change_values = {link: [] for link in links}
    combined_times = [[] for _ in SIDES]
    combined_values = [[] for _ in SIDES]
    heat_times, heat_rows = [], []
    filters = [SideFilter(seed=i) for i in range(len(SIDES))]
    motion = [False] * len(SIDES)               # After hysteresis
    prob_times = [[] for _ in SIDES]
    prob_values = [[] for _ in SIDES]
    motion_values = [[] for _ in SIDES]

    # Link quality since the last report: packet count, signal levels, peak.
    quality_count = {link: 0 for link in links}
    quality_levels = {link: [] for link in links}
    quality_peak = {link: 0.0 for link in links}
    quality_shapes = {link: [] for link in links}
    next_quality = None
    last_ratios = {}

    # Presence state per side.
    presence_sum = [0.0] * len(SIDES)           # CUSUM
    present = [False] * len(SIDES)              # After hysteresis
    presence_times = [[] for _ in SIDES]
    presence_values = [[] for _ in SIDES]
    last_presence = [np.nan] * len(SIDES)
    zone = "empty"
    next_presence = None    # End time of the next presence step
    relearn = [False]       # Set by the 'e' key (a list, so the key handler can change it)
    calm_values = [[] for _ in SIDES]   # --auto-empty: deviations since the last motion

    next_step = None        # End time of the next 200 ms step to score
    first_time = None
    newest = None
    dropped = 0
    probes = 0

    plt.ion()
    combined = args.directions == "combined"
    fig, axes, direction_lines, combined_lines, side_lines, presence_lines, heat = \
        setup_figure(heat_name, title, combined)
    shades = []

    def on_key(event):
        if event.key == "e":
            relearn[0] = True

    fig.canvas.mpl_connect("key_press_event", on_key)

    try:
        while plt.fignum_exists(fig.number):
            # 1. Take everything the reader thread has queued.
            while True:
                try:
                    item = items.get_nowait()
                except queue.Empty:
                    break
                if item[0] == "probe":
                    probes += 1
                    continue
                if item[0] == "text":
                    print(item[1], flush=True)
                    continue

                _, t, link, amp, dropped = item
                shape = normalized(amp)
                if first_time is None:
                    first_time = t
                    next_step = (int(t / STEP_S) + 1) * STEP_S
                    next_presence = t + PRESENCE_AVG_S
                packet_times[link].append(t)
                packet_shapes[link].append(shape)
                if not args.background and t < first_time + args.baseline:
                    baseline_rows.append((t, link, amp))
                quality_count[link] += 1
                quality_levels[link].append(float(np.median(amp)))
                quality_peak[link] = max(quality_peak[link], float(amp.max()))
                quality_shapes[link].append(shape)
                if link == heat_link:
                    heat_times.append(t)
                    heat_rows.append(20 * np.log10(np.maximum(shape, 1e-3)))
                newest = t if newest is None else max(newest, t)

            # Link quality report. The int8 rounding noise is about 0.3 / level,
            # so a level of 20 means ~1.5 % noise per packet; more packets per
            # second and a higher level both lower the noise floor.
            if newest is not None:
                if next_quality is None:
                    next_quality = newest + QUALITY_EVERY_S
                if newest >= next_quality:
                    print(f"Link quality, last {QUALITY_EVERY_S:.0f} s (packets/s, median level, peak, packet noise %):",
                          flush=True)
                    for link in links:
                        a, b = PAIRS[link]
                        count = quality_count[link]
                        level = np.median(quality_levels[link]) if count else 0.0
                        noise = packet_noise_pct(quality_shapes[link])
                        warning = ""
                        if quality_peak[link] >= NEAR_LIMIT_AMP:
                            warning += "   <- near the int8 limit"
                        if noise > NOISY_PACKET_PCT:
                            warning += "   <- too noisy"
                        print(f"  {ROLES[a]:>6} -> {ROLES[b]:<6} {count / QUALITY_EVERY_S:5.1f}"
                              f"  {level:5.1f}  {quality_peak[link]:5.0f}  {noise:5.1f}{warning}", flush=True)
                        quality_shapes[link] = []
                        quality_count[link] = 0
                        quality_levels[link] = []
                        quality_peak[link] = 0.0
                    next_quality = newest + QUALITY_EVERY_S

            # 2. Without a background file: thresholds from the first seconds.
            if not baseline_done and newest is not None and newest >= first_time + args.baseline:
                thresholds = thresholds_from_rows(baseline_rows, args.reference, args.margin)
                side_thresholds = side_thresholds_from_rows(baseline_rows, args.reference, args.margin)
                empty_room = empty_room_from_rows(baseline_rows)
                report_noise(baseline_rows, f"the first {args.baseline:.0f} s")
                baseline_rows = []
                baseline_done = True
                print(f"Thresholds from the first {args.baseline:.0f} s: {len(thresholds)}/6 directions, "
                      f"{len(side_thresholds)}/3 sides", flush=True)

            # 3. Score finished 200 ms steps, oldest first.
            while newest is not None and next_step + CLOSE_DELAY_S <= newest:
                # Arrays of each direction's recent packets.
                times = {}
                shapes = {}
                for link in links:
                    if packet_times[link]:
                        times[link] = np.array(packet_times[link])
                        shapes[link] = np.stack(packet_shapes[link])

                # Score per direction (used with --directions separate, and
                # always for the per-direction lines).
                ratios = {}
                refs = {}
                for link in times:
                    score, ref = score_at(times[link], shapes[link], next_step, args.reference)
                    if score is None:
                        continue
                    refs[link] = ref
                    if link in thresholds:
                        ratios[link] = score / thresholds[link]

                    # Change per packet of this step, in % (for the line plots).
                    in_step = (times[link] >= next_step - STEP_S) & (times[link] < next_step)
                    for t, shape in zip(times[link][in_step], shapes[link][in_step]):
                        change_times[link].append(t)
                        change_values[link].append(100 * np.mean(np.abs(shape - ref)))

                # Score per side, both directions paired (--directions combined).
                combined_ratios = {}
                if combined:
                    for s, side in enumerate(SIDES):
                        a = PAIRS.index(side[0])
                        b = PAIRS.index(side[1])
                        if a not in refs or b not in refs:
                            continue
                        score = side_score_at(times[a], shapes[a], times[b], shapes[b],
                                              next_step, args.reference)
                        if score is not None and s in side_thresholds:
                            combined_ratios[s] = score / side_thresholds[s]
                        pair_times, pair_values = paired_changes(times[a], shapes[a], refs[a],
                                                                 times[b], shapes[b], refs[b],
                                                                 next_step - STEP_S, next_step)
                        combined_times[s].extend(pair_times)
                        combined_values[s].extend(100 * v for v in pair_values)

                # Particle filter per side, then hysteresis.
                for s, (side, side_filter) in enumerate(zip(SIDES, filters)):
                    if combined:
                        # One combined ratio: given to the filter for both inputs.
                        a = combined_ratios.get(s)
                        b = a
                        ready = bool(side_thresholds)
                    else:
                        a = ratios.get(PAIRS.index(side[0]))
                        b = ratios.get(PAIRS.index(side[1]))
                        ready = bool(thresholds)
                    p = side_filter.step(a, b) if ready else None
                    if p is not None:
                        if not motion[s] and p > SideFilter.THRESHOLD:
                            motion[s] = True
                        elif motion[s] and p < MOTION_OFF:
                            motion[s] = False
                    side_ratios = [r for r in (a, b) if r is not None]
                    last_ratios[s] = float(np.mean(side_ratios)) if side_ratios else np.nan
                    prob_times[s].append(next_step - STEP_S / 2)
                    prob_values[s].append(np.nan if p is None else p)
                    motion_values[s].append(motion[s])

                # Forget packets no score needs any more.
                for link in links:
                    drop_older(packet_times[link], packet_shapes[link], next_step - keep_s)
                next_step += STEP_S

            # 4. Key 'e': the room is empty now, re-learn it from the last seconds.
            if relearn[0] and newest is not None:
                relearn[0] = False
                learned = empty_room_from_recent(packet_times, packet_shapes, newest)
                empty_room.update(learned)
                presence_sum = [0.0] * len(SIDES)
                present = [False] * len(SIDES)
                calm_values = [[] for _ in SIDES]
                print(f"Empty room re-learned from the last {RELEARN_S:.0f} s: {len(learned)}/6 directions",
                      flush=True)

            # 5. Presence steps (once a second), oldest first.
            while empty_room and newest is not None and next_presence + CLOSE_DELAY_S <= newest:
                # Deviation of each direction's 12 s average from the empty
                # room, in calm spreads (0 = like the empty room).
                deviation = {}
                for link in links:
                    if link not in empty_room or not packet_times[link]:
                        continue
                    times = np.array(packet_times[link])
                    shapes = np.stack(packet_shapes[link])
                    average = average_shape(times, shapes, next_presence)
                    if average is None:
                        continue
                    reference, level, spread = empty_room[link]
                    deviation[link] = (np.mean(np.abs(average - reference)) - level) / spread

                    # Slow drift: move the reference towards the data, at most
                    # args.slew per subcarrier per second, and not while
                    # something moves.
                    if not any(motion):
                        limit = args.slew * PRESENCE_STEP_S
                        empty_room[link][0] = reference + np.clip(average - reference, -limit, limit)

                for s, side in enumerate(SIDES):
                    values = [deviation[PAIRS.index(pair)] for pair in side if PAIRS.index(pair) in deviation]
                    x = float(np.mean(values)) if values else np.nan
                    if np.isfinite(x):
                        # CUSUM: add what exceeds the allowance (capped), keep within 0..max.
                        presence_sum[s] += min(x, PRESENCE_CAP) - PRESENCE_ALLOWANCE
                        presence_sum[s] = min(max(presence_sum[s], 0.0), PRESENCE_MAX)
                        if not present[s] and presence_sum[s] >= PRESENCE_ON:
                            present[s] = True
                        elif present[s] and presence_sum[s] < PRESENCE_OFF:
                            present[s] = False
                    last_presence[s] = x
                    presence_times[s].append(next_presence)
                    presence_values[s].append(x)

                zone = presence_zone(present, last_presence)
                next_presence += PRESENCE_STEP_S

                # Automatic empty-room refresh (--auto-empty): after
                # args.auto_empty seconds without motion, with every side's
                # deviation steady, the room is probably empty (or someone sits
                # very still - which is why the reference only moves half way).
                if args.auto_empty > 0:
                    if any(motion):
                        calm_values = [[] for _ in SIDES]
                    else:
                        # Keep only the last args.auto_empty seconds (sliding window).
                        keep = int(args.auto_empty / PRESENCE_STEP_S)
                        for s in range(len(SIDES)):
                            if np.isfinite(last_presence[s]):
                                calm_values[s].append(last_presence[s])
                            calm_values[s] = calm_values[s][-keep:]

                    calm_seconds = max(len(v) for v in calm_values) * PRESENCE_STEP_S
                    if calm_seconds >= args.auto_empty:
                        steady = True
                        for values in calm_values:
                            if len(values) >= 2:
                                variation = np.percentile(values, 95) - np.percentile(values, 5)
                                if variation > AUTO_STEADY:
                                    steady = False

                        # Not steady: wait, the window slides on by one step.
                        if steady:
                            learned = empty_room_from_recent(packet_times, packet_shapes, newest)
                            for link, new_empty in learned.items():
                                if link in empty_room:
                                    old_reference = empty_room[link][0]
                                    empty_room[link][0] = old_reference + AUTO_BLEND * (new_empty[0] - old_reference)
                                else:
                                    empty_room[link] = new_empty
                            print(f"Auto: {args.auto_empty:.0f} s calm and steady, empty room moved "
                                  f"{AUTO_BLEND:.0%} towards the last {RELEARN_S:.0f} s "
                                  f"({len(learned)}/6 directions)", flush=True)
                            calm_values = [[] for _ in SIDES]

            # 6. Draw the last `window` seconds.
            if newest is not None:
                start = newest - args.window

                for link, line in direction_lines.items():
                    x, y = binned_median(change_times[link], change_values[link], start, newest, LINE_BIN_S)
                    line.set_data(x - newest, y)
                for s, line in enumerate(combined_lines):
                    x, y = binned_median(combined_times[s], combined_values[s], start, newest, LINE_BIN_S)
                    line.set_data(x - newest, y)

                # Scale of each side panel: at least 0..5 %, more if a line goes higher.
                for s, (ax, side) in enumerate(zip(axes[:3], SIDES)):
                    lines = [direction_lines[PAIRS.index(pair)] for pair in side]
                    if combined:
                        lines.append(combined_lines[s])
                    top = 5.0
                    for line in lines:
                        y = line.get_ydata()
                        if len(y) and np.isfinite(y).any():
                            top = max(top, float(np.nanmax(y)) * 1.1)
                    ax.set_ylim(0, top)

                for shade in shades:
                    shade.remove()
                shades = []
                for s, (line, ax) in enumerate(zip(side_lines, axes[:3])):
                    x = np.array(prob_times[s]) - newest
                    line.set_data(x, np.array(prob_values[s]))
                    if len(x):
                        shades.append(ax.fill_between(x, 0, 1, where=np.array(motion_values[s]), step="mid",
                                                      transform=ax.get_xaxis_transform(),
                                                      color=MOTION_SHADE, zorder=0, linewidth=0))

                if heat_times:
                    h_t = np.array(heat_times)
                    keep = h_t >= start
                    if keep.any():
                        matrix = binned_median_rows(h_t[keep], np.array(heat_rows)[keep],
                                                    start, newest, STEP_S)
                        heat.set_data(matrix.T)
                        heat.set_extent((-args.window, 0, -0.5, 50.5))

                # Presence panel: scale at least 0..20, more if a line goes higher.
                top = 20.0
                for s, line in enumerate(presence_lines):
                    y = np.array(presence_values[s])
                    line.set_data(np.array(presence_times[s]) - newest, y)
                    if len(y) and np.isfinite(y).any():
                        top = max(top, float(np.nanmax(y)) * 1.1)
                axes[4].set_ylim(0, top)

                axes[0].set_xlim(-args.window, 0)

                if not baseline_done:
                    left = first_time + args.baseline - newest
                    status = f"Learning the calm room ({max(left, 0):.0f} s left, keep it empty and still)"
                else:
                    # Any side in motion = something moves near the ESPs (reliable).
                    # Which side is only a hint: one person changes all three
                    # links, so the status names the side that changed most.
                    if any(motion):
                        changes = [last_ratios.get(s, np.nan) for s in range(len(SIDES))]
                        if np.isfinite(changes).any():
                            strongest = side_name(SIDES[int(np.nanargmax(changes))])
                            status = f"MOTION   (changed most: {strongest})"
                        else:
                            status = "MOTION"
                    else:
                        status = "calm"
                if baseline_done and empty_room:
                    status += f"   ·   presence: {zone}"
                fig.suptitle(f"{status}   ·   newest packet {newest:.1f} s (HOST clock)   ·   "
                             f"dropped on ESP32: {dropped}   ·   probes: {probes}",
                             x=0.01, ha="left", color=TEXT, fontsize=11)

                # 7. Forget plot data older than the window.
                limit = start - 1
                for link in links:
                    drop_older(change_times[link], change_values[link], limit)
                for s in range(len(SIDES)):
                    drop_older(combined_times[s], combined_values[s], limit)
                drop_older(heat_times, heat_rows, limit)
                for s in range(len(SIDES)):
                    while prob_times[s] and prob_times[s][0] < limit:
                        prob_times[s].pop(0)
                        prob_values[s].pop(0)
                        motion_values[s].pop(0)
                    drop_older(presence_times[s], presence_values[s], limit)

            plt.pause(REFRESH_S)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest="mode", required=True)

    live = modes.add_parser("live", help="Record from the ESP32 and show it live")
    live.add_argument("files", nargs="+", metavar="[PORT] OUTPUT",
                      help=f"Serial port (default {DEFAULT_PORT}) and a new CSV file for the recording")
    live.add_argument("--baud", type=int, default=921600)
    live.add_argument("--start", action="store_true", help="Send 'start' (CSI rounds) after connecting")
    live.add_argument("--sniff", action="store_true", help="Send 'start_sniff' after connecting")

    replay = modes.add_parser("replay", help="Show a finished recording")
    replay.add_argument("recording", type=Path)
    replay.add_argument("--speed", type=float, default=1.0, help="Replay speed (default 1 = real time)")

    for p in (live, replay):
        p.add_argument("--background", type=Path,
                       help="Recording of the empty, calm room: gives the motion thresholds")
        p.add_argument("--baseline", type=float, default=20.0,
                       help="Without --background: seconds of data used instead (default 20)")
        p.add_argument("--reference", type=float, default=4.0,
                       help="Seconds of rolling reference (default 4). Longer catches slower movement")
        p.add_argument("--margin", type=float, default=1.5,
                       help="Thresholds = background noise level x margin (default 1.5)")
        p.add_argument("--directions", choices=("combined", "separate"), default="combined",
                       help="Motion: combine A->B and B->A packet by packet before scoring "
                            "(default), or score each direction alone (the old way)")
        p.add_argument("--auto-empty", type=float, default=0.0, metavar="SECONDS",
                       help="Presence: after this many seconds without motion and with steady "
                            "deviations, move the empty room half way to the current room "
                            "(e.g. 300; default 0 = off)")
        p.add_argument("--slew", type=float, default=0.0002,
                       help="Presence: how fast the empty-room reference follows slow drift, per "
                            "subcarrier per second (default 0.0002 = 0.02 %%/s). Larger forgets "
                            "a moved chair sooner, but also a person standing still")
        p.add_argument("--window", type=float, default=30.0, help="Seconds shown (default 30)")
        p.add_argument("--heatmap", default="1,2", help="Direction for the heatmap, tx,rx (default 1,2)")
    args = parser.parse_args()

    items = queue.Queue()
    stop = threading.Event()

    if args.mode == "live":
        # "live out.csv" uses the default port; "live COM3 out.csv" a given one.
        if len(args.files) == 1:
            args.port, args.output = DEFAULT_PORT, Path(args.files[0])
        elif len(args.files) == 2:
            args.port, args.output = args.files[0], Path(args.files[1])
        else:
            parser.error("live needs [PORT] OUTPUT")
        if args.output.exists():
            parser.error(f"{args.output} already exists – choose a new file name")
        import serial
        port = serial.Serial(args.port, args.baud, timeout=0.1)
        worker = threading.Thread(target=serial_worker, daemon=True,
                                  args=(port, args.output, items, stop, args.start, args.sniff))
        title = f"Wi-Fi sensing · live · {args.port}"
    else:
        rows = read_csv_rows(args.recording)
        worker = threading.Thread(target=replay_worker, daemon=True,
                                  args=(rows, items, stop, args.speed))
        title = f"Wi-Fi sensing · replay · {args.recording.name}"

    worker.start()
    try:
        run(args, items, stop, title)
    finally:
        stop.set()
        worker.join(timeout=2)
        if args.mode == "live":
            port.close()


if __name__ == "__main__":
    main()
