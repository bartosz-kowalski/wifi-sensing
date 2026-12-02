#!/usr/bin/env python3
"""Wi-Fi sensing in one program: record CSI from the HOST ESP32, filter it,
and show it live.

Live (ESP32 connected to the PC), opens the plots and the zone map window:
    python wifi_sense.py live recording.csv --start --background tlo.csv
    python wifi_sense.py live COM3 recording.csv --start --background tlo.csv
    (without a port: /dev/ttyUSB0)

Sniffer only (no CSI: the ESP32 stops the rounds and captures probe
requests; device fingerprints as in esp_sniffer_bez_scapy.py):
    python wifi_sense.py live probes.csv --sniff
    python wifi_sense.py replay probes.csv          (any *_probes.csv works)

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
  6. Line crossings, assuming ONE person (no presence integrals):
     - A crossing is a short time in which one side's score is at least
       CROSS_MIN_PEAK x its threshold and CROSS_DOMINANCE x the second
       strongest side (smoothed over 0.6 s). Bursts in which no side clearly
       wins are not counted. The same line is not counted twice within 2 s.
     - Each line separates the triangle from the area beyond it, so every
       crossing toggles inside <-> outside. Leaving through line s means
       "beyond line s". Outside, the three areas are not closed off (one can
       walk around an ESP without crossing anything), so only "inside the
       triangle" and "which line was used" are certain.
     - --no-go chooses the alarm areas: inside (default) and/or 0, 1, 2 for
       the area beyond that line. --start-inside if the person starts inside.
     - A missed or extra crossing leaves the wrong state until corrected:
       press 'i' (person is inside now) or 'o' (outside now) in the plot
       window.
     - The console prints every crossing; the crossings panel marks them.
  7. Every 10 s the console prints packets/s, median signal level, peak and
     packet noise per direction. Rounding noise is ~0.3 / level per packet
     (level 20 -> 1.5 %), so use this to check firmware changes.
  8. Packet noise (how much consecutive packets differ) is also printed for
     the background/baseline. Good data: ~2-3 %. Above NOISY_PACKET_PCT a
     person hardly stands out: fix the CSI settings or the setup first.
  9. Zone map, right of the plots in the same window (HOST at the bottom,
     NODE_1 left, NODE_2 right): line in its side colour = motion there,
     thick with a glow = just crossed, amber
     dot and area = where the person is, red = person in a no-go area
     (hatched), red ring = ESP lost; below it the last crossings in order.
     --no-map shows the plots only.
 10. A lost ESP does not stop the rest:
     - a direction without packets for LOST_AFTER_S (3 s) is lost; a side
       with both directions lost is switched off (no motion, no crossings,
       dashed grey in the zone map) and its filter starts fresh when it is
       back; an ESP with all its directions lost is reported as LOST;
     - a side with one direction left is scored with that direction alone;
     - the heatmap switches to another direction while its own is lost;
     - an ESP that was off while the thresholds were learned gets its
       thresholds from its first --baseline seconds after it joins (keep
       the room calm then).
     The HOST is the one connected to the PC, so without it nothing arrives.

Close the window or press Ctrl+C to stop.
"""
import argparse
import csv
import hashlib
import json
import zlib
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
LOST_AFTER_S = 3.0       # A direction without packets for this long counts as lost
QUALITY_EVERY_S = 10.0   # Print packets/s and signal level per direction this often

# Line crossings (one person): a crossing is a short time in which one side
# of the triangle changes clearly more than the other two.
CROSS_MIN_PEAK = 1.5     # The side's score must reach 1.5 x its threshold ...
CROSS_DOMINANCE = 1.5    # ... and 1.5 x the second strongest side
CROSS_SMOOTH_STEPS = 3   # Median of the last 3 steps (0.6 s) against single spikes
CROSS_SAME_DEAD_S = 2.0  # The same line is not counted again within 2 s
CROSS_ANY_DEAD_S = 0.6   # Any line: at most one crossing per 0.6 s
CROSS_FLASH_S = 2.0      # Zone map: a crossed line stays highlighted this long
CROSS_HISTORY = 8        # Zone map: how many recent crossings are listed

NEAR_LIMIT_AMP = 120     # Amplitude this high means a value close to the int8 limit (127)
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


def lost_nodes_from(lost_links):
    """ESPs all of whose directions are lost. When all six directions are
    lost, no single ESP is blamed (then simply nothing arrives)."""
    if len(lost_links) == len(PAIRS):
        return []
    nodes = []
    for node in range(len(ROLES)):
        mine = [PAIRS.index(pair) for pair in PAIRS if node in pair]
        if all(link in lost_links for link in mine):
            nodes.append(node)
    return nodes


class CrossingDetector:
    """Finds line crossings in the per-side motion scores.

    Every 200 ms step gets the score / threshold of each side. A side
    "dominates" when its (smoothed) value is at least CROSS_MIN_PEAK and at
    least CROSS_DOMINANCE x the second strongest side. A run of steps in
    which the same side dominates is one crossing candidate; it is reported
    when the run ends, with the time of its peak. Runs on the same line
    within CROSS_SAME_DEAD_S, or any line within CROSS_ANY_DEAD_S, are
    dropped (one crossing seen twice)."""

    def __init__(self):
        self.recent = []          # Last CROSS_SMOOTH_STEPS ratio rows
        self.run = None           # Current run: {"side", "peak", "time", "second"}
        self.last_time = -1e9     # Last reported crossing, any line
        self.last_side_time = [-1e9] * len(SIDES)
        self.smoothed = [np.nan] * len(SIDES)

    def step(self, t, ratios):
        """t: step time, ratios: 3 values (NaN = no data). Returns a finished
        crossing as (time, side, peak, second) or None."""
        row = np.array([0.0 if not np.isfinite(r) else r for r in ratios])
        self.recent.append(row)
        self.recent = self.recent[-CROSS_SMOOTH_STEPS:]
        smooth = np.median(np.array(self.recent), axis=0)
        self.smoothed = list(smooth)

        order = np.argsort(smooth)[::-1]
        best, second = int(order[0]), int(order[1])
        dominates = smooth[best] >= CROSS_MIN_PEAK and \
            smooth[best] >= CROSS_DOMINANCE * max(smooth[second], 1e-6)

        finished = None
        if dominates and self.run is not None and self.run["side"] == best:
            # Same run goes on: remember its peak.
            if smooth[best] > self.run["peak"]:
                self.run.update(peak=smooth[best], time=t, second=smooth[second])
            return None
        if self.run is not None:
            finished = self.run
            self.run = None
        if dominates:
            self.run = {"side": best, "peak": smooth[best], "time": t, "second": smooth[second]}

        if finished is None:
            return None
        side = finished["side"]
        if finished["time"] - self.last_side_time[side] < CROSS_SAME_DEAD_S:
            return None
        if finished["time"] - self.last_time < CROSS_ANY_DEAD_S:
            return None
        self.last_time = finished["time"]
        self.last_side_time[side] = finished["time"]
        return finished["time"], side, finished["peak"], finished["second"]


# Where the person can be. Each line separates the triangle from the area
# beyond that line; outside, the three areas are not closed off from each
# other (one can walk around an ESP), so "beyond line s" only means "left
# the triangle through line s".
REGION_NAMES = {"inside": "inside the triangle", "outside": "outside",
                0: "beyond " + side_name(SIDES[0]), 1: "beyond " + side_name(SIDES[1]),
                2: "beyond " + side_name(SIDES[2])}


class Tripwire:
    """Tracks one person by the lines they cross.

    region: "inside", "outside" (not known where) or a side index s (left
    the triangle through line s). Every crossing toggles inside/outside.
    no_go: set of regions that raise the alarm ("inside" and/or side indexes)."""

    def __init__(self, no_go, start_inside=False):
        self.no_go = no_go
        self.region = "inside" if start_inside else "outside"
        self.counts = [0] * len(SIDES)
        self.history = []        # (time, side, "in"/"out"), newest last

    def cross(self, t, side):
        self.counts[side] += 1
        if self.region == "inside":
            self.region = side
            direction = "out"
        else:
            self.region = "inside"
            direction = "in"
        self.history.append((t, side, direction))
        self.history = self.history[-CROSS_HISTORY:]
        return direction

    def alarm(self):
        return self.region in self.no_go

    def set_region(self, region):
        """Manual correction (keys 'i' and 'o' in the plot window)."""
        self.region = region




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
    """Median per bin of `width` seconds. Empty bins are NaN (shown as gaps).

    The bin edges sit on a fixed grid (multiples of `width`), not at `start`:
    `start` moves with every redraw, and bins that move with it would put a
    packet into a different bin each time - the past would keep changing."""
    start = np.floor(start / width) * width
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
    """Same as binned_median (same fixed grid), for one row of values per
    packet. Returns (rows, first edge, last edge)."""
    start = np.floor(start / width) * width
    edges = np.arange(start, end + width, width)
    out = np.full((len(edges) - 1, matrix.shape[1]), np.nan)
    index = np.floor((np.asarray(times) - start) / width).astype(int)
    for b in range(len(edges) - 1):
        in_bin = matrix[index == b]
        if len(in_bin) > 0:
            out[b] = np.median(in_bin, axis=0)
    return out, edges[0], edges[-1]


def style_axis(ax):
    ax.grid(axis="y", color=GRID)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)


def setup_figure(heat_name, title, combined, with_map):
    """Plots in a column on the left; with_map: the zone map on the right,
    over the full height."""
    if with_map:
        fig = plt.figure(figsize=(18, 13))
        grid = fig.add_gridspec(6, 2, width_ratios=[1.35, 1], wspace=0.08,
                                height_ratios=[1, 1, 1, 1, 1, 1.3])
    else:
        fig = plt.figure(figsize=(10, 13))
        grid = fig.add_gridspec(6, 1, height_ratios=[1, 1, 1, 1, 1, 1.3])
    axes = [fig.add_subplot(grid[0, 0])]
    for row in range(1, 6):
        axes.append(fig.add_subplot(grid[row, 0], sharex=axes[0]))
    for ax in axes[:-1]:
        ax.tick_params(labelbottom=False)
    map_ax = fig.add_subplot(grid[0:4, 1]) if with_map else None
    info_ax = fig.add_subplot(grid[4:6, 1]) if with_map else None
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

    cross_ax = axes[4]
    cross_lines = []
    for side, color, style in zip(SIDES, SIDE_COLORS, SIDE_STYLES):
        line, = cross_ax.plot([], [], color=color, linestyle=style, linewidth=2, label=side_name(side))
        cross_lines.append(line)
    cross_ax.axhline(CROSS_MIN_PEAK, color=TEXT2, linestyle=(0, (1, 3)), linewidth=1)
    cross_ax.text(0.995, CROSS_MIN_PEAK, " crossing needs this",
                  transform=cross_ax.get_yaxis_transform(),
                  ha="right", va="bottom", fontsize=8, color=TEXT2)
    cross_ax.set_ylim(0, 4)
    cross_ax.set_title("Line crossings: score / threshold per side (smoothed); markers = counted crossings",
                       loc="left", color=TEXT, fontsize=10)
    cross_ax.set_ylabel("× threshold")
    cross_ax.legend(loc="upper left", frameon=False, fontsize=9, ncol=3)
    style_axis(cross_ax)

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
    if with_map:
        # The map axes keeps its own (equal) aspect; tight_layout would fight it.
        fig.subplots_adjust(left=0.05, right=0.985, top=0.93, bottom=0.04, hspace=0.5)
    else:
        fig.tight_layout(rect=(0, 0, 0.95, 0.97))
    return fig, axes, direction_lines, combined_lines, side_lines, cross_lines, heat, (map_ax, info_ax)


# ---------------------------------------------------------------------------
# Zone map (drawn in the same window, right of the plots)
# ---------------------------------------------------------------------------

# ESP positions on the map: HOST at the bottom, NODE_1 left, NODE_2 right
# (equilateral triangle, side 2).
MAP_POSITIONS = {0: (0.0, -1.18), 1: (-1.0, 0.55), 2: (1.0, 0.55)}
MAP_DEPTH = 0.85                 # How far the "beyond the line" areas reach

MAP_AREA = "#f3f4f6"             # Area, nothing there
MAP_AREA_EDGE = "#d1d5db"
MAP_PERSON = "#fde9c4"           # Area where the person is
MAP_PERSON_DOT = "#e8930c"
MAP_ALARM = "#fcd4d4"            # Person in a no-go area
MAP_RED = "#d62828"              # Alarm, no-go outline, lost ESP
MAP_LINE_IDLE = "#9ca3af"
MAP_LINE_LOST = "#d1d5db"
MAP_NOGO_HATCH = "#f2b8b8"        # Hatching of no-go areas


class ZoneMap:
    """The triangle seen from above (map_ax) and a text panel (info_ax).

    Shows per line: motion (line in its side colour), a fresh crossing
    (thick line with a glow), "no packets" when lost; per area: where the
    person is (amber dot and fill), no-go areas (red hatching) and the alarm
    (red); lost ESPs (red ring); the last crossings in order."""

    def __init__(self, ax, info_ax):
        self.ax = ax
        ax.set_aspect("equal")
        ax.axis("off")
        ax.set_xlim(-2.0, 2.0)
        ax.set_ylim(-2.05, 1.85)
        info_ax.axis("off")

        corners = {node: np.array(xy) for node, xy in MAP_POSITIONS.items()}
        center = sum(corners.values()) / 3

        # Areas: the triangle and one strip beyond each line.
        self.areas = {}
        self.area_centers = {}
        triangle = [corners[0], corners[1], corners[2]]
        self.areas["inside"] = plt.Polygon(triangle, closed=True, facecolor=MAP_AREA,
                                           edgecolor="none", zorder=1)
        self.area_centers["inside"] = center
        self.edge_points = []
        self.outward = []
        for s, side in enumerate(SIDES):
            (a, b), _ = side
            p, q = corners[a], corners[b]
            normal = np.array([-(q - p)[1], (q - p)[0]])
            normal = normal / np.linalg.norm(normal)
            if np.dot(normal, (p + q) / 2 - center) < 0:
                normal = -normal            # point away from the triangle
            strip = [p, q, q + MAP_DEPTH * normal, p + MAP_DEPTH * normal]
            self.areas[s] = plt.Polygon(strip, closed=True, facecolor=MAP_AREA,
                                        edgecolor="none", zorder=1)
            self.area_centers[s] = (p + q) / 2 + 0.55 * MAP_DEPTH * normal
            self.edge_points.append((p, q))
            self.outward.append(normal)
        for patch in self.areas.values():
            ax.add_patch(patch)

        # No-go hatching, shown only for no-go areas.
        self.nogo = {}
        for key, patch in self.areas.items():
            hatching = plt.Polygon(patch.get_xy(), closed=True, facecolor="none",
                                   edgecolor=MAP_NOGO_HATCH, hatch="///", linewidth=0,
                                   visible=False, zorder=2)
            ax.add_patch(hatching)
            self.nogo[key] = hatching

        # Area names.
        self.area_labels = {}
        for key, (x, y) in self.area_centers.items():
            if key == "inside":
                x, y = x, y + 0.36
            else:
                p, q = self.edge_points[key]
                x, y = (p + q) / 2 + 0.85 * MAP_DEPTH * self.outward[key]
            self.area_labels[key] = ax.text(x, y, "", ha="center", va="center", fontsize=9,
                                            color=TEXT2, zorder=3)

        # Lines: glow (for fresh crossings) under the line itself.
        self.glows = []
        self.lines = []
        self.counts = []
        for s, (p, q) in enumerate(self.edge_points):
            glow, = ax.plot([p[0], q[0]], [p[1], q[1]], color=SIDE_COLORS[s], linewidth=18,
                            alpha=0.25, solid_capstyle="round", visible=False, zorder=4)
            line, = ax.plot([p[0], q[0]], [p[1], q[1]], color=MAP_LINE_IDLE, linewidth=3,
                            solid_capstyle="round", zorder=5)
            middle = (p + q) / 2 + 0.24 * self.outward[s]
            count = ax.text(middle[0], middle[1], "no packets", ha="center", va="center",
                            fontsize=13, fontweight="bold", color=MAP_RED, zorder=6, visible=False,
                            bbox={"boxstyle": "round,pad=0.25", "facecolor": "white",
                                  "edgecolor": SIDE_COLORS[s], "linewidth": 1.5})
            self.glows.append(glow)
            self.lines.append(line)
            self.counts.append(count)

        # ESPs.
        self.nodes = []
        self.node_labels = []
        label_offsets = {0: (0, -0.3), 1: (-0.12, 0.28), 2: (0.12, 0.28)}
        for node, (x, y) in MAP_POSITIONS.items():
            circle = plt.Circle((x, y), 0.12, facecolor="white", edgecolor=TEXT,
                                linewidth=2.5, zorder=7)
            ax.add_patch(circle)
            dx, dy = label_offsets[node]
            label = ax.text(x + dx, y + dy, ROLES[node], ha="center", va="center", fontsize=11,
                            fontweight="bold", color=TEXT, zorder=7)
            self.nodes.append(circle)
            self.node_labels.append(label)

        # The person, the headline and the list of recent crossings.
        self.person, = ax.plot([], [], marker="o", markersize=16, color=MAP_PERSON_DOT,
                               markeredgecolor="white", markeredgewidth=2.5, zorder=8)
        self.headline = ax.text(0, 1.72, "Waiting for data…", ha="center", va="center",
                                fontsize=16, fontweight="bold", color=TEXT, zorder=9)

        # Text panel: recent crossings and a key to the map.
        self.history = info_ax.text(0.04, 0.98, "", ha="left", va="top", fontsize=10,
                                    color=TEXT, family="monospace", linespacing=1.55,
                                    transform=info_ax.transAxes)
        key_items = [
            ("■", MAP_PERSON_DOT, "person is here"),
            ("■", MAP_RED, "person in a no-go area (alarm)"),
            ("▨", MAP_NOGO_HATCH, "no-go area (--no-go)"),
            ("━", SIDE_COLORS[0], "line in colour: motion on that side"),
            ("━", SIDE_COLORS[1], "thick with a glow: just crossed"),
            ("○", MAP_RED, "red ring: ESP lost"),
        ]
        for row, (mark, color, text) in enumerate(key_items):
            y = 0.30 - row * 0.065
            info_ax.text(0.04, y, mark, color=color, fontsize=12, va="center",
                         transform=info_ax.transAxes)
            info_ax.text(0.09, y, text, color=TEXT2, fontsize=9, va="center",
                         transform=info_ax.transAxes)

    def update(self, motion, probs, lost_sides, lost_nodes, tripwire, now, learning_left=None):
        """Redraws everything from the current state. learning_left: seconds
        until the thresholds are learned (None when done)."""
        # Areas: no-go outlines, person, alarm.
        for key, patch in self.areas.items():
            self.nogo[key].set_visible(key in tripwire.no_go)
            here = learning_left is None and key == tripwire.region
            if here and tripwire.alarm():
                patch.set_facecolor(MAP_ALARM)
            elif here:
                patch.set_facecolor(MAP_PERSON)
            else:
                patch.set_facecolor(MAP_AREA)
            label = "inside" if key == "inside" else "beyond"
            if key in tripwire.no_go:
                label += " · NO-GO"
            self.area_labels[key].set_text(label)
            self.area_labels[key].set_color(MAP_RED if key in tripwire.no_go else TEXT2)

        if learning_left is None and tripwire.region in self.area_centers:
            x, y = self.area_centers[tripwire.region]
            self.person.set_data([x], [y])
        else:
            self.person.set_data([], [])

        # Lines: lost (dashed), fresh crossing (glow), motion (side colour).
        fresh = set()
        for t, side, direction in tripwire.history:
            if now - t <= CROSS_FLASH_S:
                fresh.add(side)
        for s in range(len(SIDES)):
            line = self.lines[s]
            if lost_sides[s]:
                line.set_color(MAP_LINE_LOST)
                line.set_linestyle((0, (4, 3)))
                line.set_linewidth(3)
                self.glows[s].set_visible(False)
            else:
                line.set_linestyle("-")
                if s in fresh:
                    line.set_color(SIDE_COLORS[s])
                    line.set_linewidth(8)
                elif motion[s]:
                    line.set_color(SIDE_COLORS[s])
                    line.set_linewidth(5)
                else:
                    line.set_color(MAP_LINE_IDLE)
                    line.set_linewidth(3)
                self.glows[s].set_visible(s in fresh)
            # The label next to a line is only shown for a lost line.
            self.counts[s].set_visible(lost_sides[s])

        # ESPs: red ring when lost.
        for node, circle in enumerate(self.nodes):
            lost = node in lost_nodes
            circle.set_edgecolor(MAP_RED if lost else TEXT)
            self.node_labels[node].set_text(ROLES[node] + (" (lost)" if lost else ""))
            self.node_labels[node].set_color(MAP_RED if lost else TEXT)

        # Headline.
        if learning_left is not None:
            self.headline.set_text(f"Learning the calm room… {max(learning_left, 0):.0f} s")
            self.headline.set_color(TEXT2)
        elif tripwire.alarm():
            self.headline.set_text("ALARM: person in a no-go area")
            self.headline.set_color(MAP_RED)
        else:
            self.headline.set_text("Person: " + REGION_NAMES[tripwire.region])
            self.headline.set_color(TEXT)

        # Recent crossings, newest at the bottom.
        lines = ["Last crossings:"]
        if not tripwire.history:
            lines.append("  none yet")
        for t, side, direction in tripwire.history[-6:]:
            ago = now - t
            word = "in " if direction == "in" else "out"
            lines.append(f"  {ago:5.1f} s ago  {word}  {side_name(SIDES[side])}")
        self.history.set_text("\n".join(lines))


# ---------------------------------------------------------------------------
# Sniffer mode (live --sniff, or replay of a *_probes.csv): only probe
# requests, no CSI. Parsing as in esp_sniffer_bez_scapy.py.
# ---------------------------------------------------------------------------

# Devices you know, by fingerprint ID (from esp_sniffer_bez_scapy.py). Add your own:
# run the sniffer, note the ID of your phone, put it here.
KNOWN_DEVICES = {
    "2a889dc5a6": "lucian",
    "35dd3b9dca": "iPhone ja i bartek",
    "ef84cae9e1": "mikolaj",
}

# Tags 1 (Supported Rates), 45 (HT Capabilities) and 50 (Extended Rates)
# depend on the phone's Wi-Fi chip, not on the (random) MAC address, so they
# give a fingerprint that survives MAC randomisation. 191 / 255 only count as
# "supports Wi-Fi 5 / 6" (their contents change).
FIXED_HW_TAGS = {1, 45, 50}
PROBE_DEDUP_S = 3.0           # Same device + same searched network: log once per 3 s
SNIFF_COLORS = ("#257de0", "#f47230", "#00b894", "#6a4ce2",
                "#ee7fac", "#c99a06", "#0e9aa7", "#8c564b")
SNIFF_OTHER = "#b8bec6"       # Devices after the first 8
SNIFF_TABLE_ROWS = 16
SNIFF_LOG_ROWS = 14

def parse_probe(hex_str):
    """Reads a raw 802.11 probe request sent by the ESP32 (as
    esp_sniffer_bez_scapy.py, no scapy needed). Returns a dict with the
    fingerprint ID, sequence number, MAC and searched SSID, or None.

    Frame: 24-byte header (frame control, duration, 3 addresses, sequence),
    then tagged elements: 1 byte tag, 1 byte length, `length` bytes."""
    try:
        frame = bytes.fromhex(hex_str)
    except (TypeError, ValueError):
        return None

    if len(frame) < 24 or frame[0] != 0x40:        # 0x40 = probe request
        return None

    # Some ESP32 settings append the 4-byte checksum (FCS): drop it if it fits.
    if len(frame) >= 28 and zlib.crc32(frame[:-4]) == int.from_bytes(frame[-4:], "little"):
        frame = frame[:-4]

    # The +HTC flag in a management frame means 4 more header bytes.
    offset = 28 if frame[1] & 0x80 else 24
    core_bytes = bytearray()
    has_ht_caps = False
    ssid = ""
    while offset < len(frame):
        if offset + 2 > len(frame):
            return None                 # cut-off element: unusable frame
        tag_id, length = frame[offset:offset + 2]
        end = offset + 2 + length
        if end > len(frame):
            return None
        if tag_id == 0 and length:
            ssid = frame[offset + 2:end].decode("utf-8", errors="ignore")
        elif tag_id in FIXED_HW_TAGS:
            core_bytes.extend(frame[offset:end])    # tag, length and contents
            if tag_id == 45:
                has_ht_caps = True
        elif tag_id in {191, 255}:
            core_bytes.append(tag_id)
        offset = end

    if not has_ht_caps:                 # Short frames without HT caps: skip
        return None

    return {
        "id": hashlib.sha256(core_bytes).hexdigest()[:10],
        "seq": int.from_bytes(frame[22:24], "little") >> 4,
        "mac": frame[10:16].hex(":"),
        "ssid": ssid or "<hidden>",
    }


def read_probe_rows(path):
    """A *_probes.csv: rows (time_s since the start, rssi, frame_hex)."""
    rows = []
    with Path(path).open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            try:
                rows.append((int(row["uart_arrival_us"]) / 1e6, int(row["rssi"]), row["frame_hex"]))
            except (KeyError, ValueError):
                continue
    return rows


def is_probe_file(path):
    with Path(path).open(encoding="utf-8") as f:
        return "frame_hex" in f.readline()


def sniff_serial_worker(port, path, items, stop):
    """Sniffer only: stops the CSI rounds, starts sniffing, saves every
    PROBE line to `path` and queues it."""
    origin = time.monotonic_ns()
    pending = b""
    with path.open("x", encoding="utf-8", newline="", buffering=1) as out:
        writer = csv.writer(out)
        writer.writerow(PROBE_HEADER)

        time.sleep(2)
        port.reset_input_buffer()
        port.write(b"stop_sense\n")         # only the sniffer runs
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
                    if line.startswith("PROBE,"):
                        parts = line.split(",")
                        if len(parts) != 3:
                            continue
                        try:
                            rssi = int(parts[1])
                        except ValueError:
                            continue
                        writer.writerow([arrival_us, rssi, parts[2]])
                        items.put(("probe", arrival_us / 1e6, rssi, parts[2]))
                    elif line.startswith(("CMD_", "STATUS", "HELP")):
                        items.put(("text", line))
        finally:
            try:
                port.write(b"stop_sniff\n")
                port.flush()
            except Exception:
                pass
            items.put(("text", f"Recording closed: {path}"))


def probe_replay_worker(rows, items, stop, speed):
    """Feeds a finished *_probes.csv at real-time speed (times `speed`)."""
    if not rows:
        items.put(("text", "No probe rows in the file."))
        return
    first = rows[0][0]
    wall_start = time.monotonic()
    for t, rssi, frame_hex in rows:
        if stop.is_set():
            return
        wait = (t - first) / speed - (time.monotonic() - wall_start)
        if wait > 0:
            time.sleep(wait)
        items.put(("probe", t, rssi, frame_hex))
    items.put(("text", "Replay finished."))


def run_sniffer(args, items, stop, title):
    """Sniffer window: RSSI over time per device, a device table and a log."""

    devices = {}            # ID -> dict with everything known about the device
    mac_alias = {}          # MAC -> ID it was first seen with (as the reference)
    last_logged = {}        # (ID, SSID) -> time, for the 3 s dedup
    log_lines = []
    total = 0
    below = 0
    not_probe = 0
    arrivals = []           # Times of accepted probes, for probes/s
    first_time = None
    newest = None

    plt.ion()
    fig = plt.figure(figsize=(17, 10))
    fig.canvas.manager.set_window_title(title)
    grid = fig.add_gridspec(2, 2, width_ratios=[1.25, 1], height_ratios=[1.35, 1],
                            wspace=0.06, hspace=0.25)
    rssi_ax = fig.add_subplot(grid[0, 0])
    table_ax = fig.add_subplot(grid[0, 1])
    log_ax = fig.add_subplot(grid[1, :])
    fig.subplots_adjust(left=0.05, right=0.99, top=0.92, bottom=0.04)

    rssi_ax.set_title("Signal strength of each device's probe requests", loc="left",
                      color=TEXT, fontsize=11)
    rssi_ax.set_xlabel("seconds ago")
    rssi_ax.set_ylabel("RSSI (dBm)")
    rssi_ax.set_xlim(-args.sniff_window, 0)
    rssi_ax.set_ylim(min(args.min_rssi - 10, -70), -20)
    rssi_ax.axhline(args.min_rssi, color=TEXT2, linestyle=(0, (1, 3)), linewidth=1)
    rssi_ax.text(0.995, args.min_rssi, f"min RSSI {args.min_rssi} dBm (weaker ones ignored) ",
                 transform=rssi_ax.get_yaxis_transform(), ha="right", va="bottom",
                 fontsize=8, color=TEXT2)
    style_axis(rssi_ax)
    scatters = {}           # ID -> scatter artist (made on first sight)

    table_ax.axis("off")
    table_ax.set_title("Devices (newest first)", loc="left", color=TEXT, fontsize=11)
    table_ax.text(0.0, 0.97, f"   {'name':<20}{'ID':<12}{'RSSI':>5}{'seen':>7}{'probes':>8}"
                             f"{'MACs':>6}  searching for",
                  family="monospace", fontsize=9, color=TEXT2, va="top",
                  transform=table_ax.transAxes)
    row_dots = []
    row_texts = []
    for row in range(SNIFF_TABLE_ROWS):
        y = 0.91 - row * 0.056
        row_dots.append(table_ax.text(0.0, y, "", fontsize=11, va="top", transform=table_ax.transAxes))
        row_texts.append(table_ax.text(0.03, y, "", family="monospace", fontsize=9, va="top",
                                       color=TEXT, transform=table_ax.transAxes))

    log_ax.axis("off")
    log_ax.set_title("Log (same device + same searched network shown once per 3 s)", loc="left",
                     color=TEXT, fontsize=11)
    log_text = log_ax.text(0.0, 0.98, "", family="monospace", fontsize=9, va="top", color=TEXT,
                           linespacing=1.45, transform=log_ax.transAxes)
    fig.suptitle("Waiting for probe requests…", x=0.01, ha="left", color=TEXT, fontsize=12)

    try:
        while plt.fignum_exists(fig.number):
            # 1. Take everything queued.
            while True:
                try:
                    item = items.get_nowait()
                except queue.Empty:
                    break
                if item[0] == "text":
                    print(item[1], flush=True)
                    continue

                _, t, rssi, frame_hex = item
                if first_time is None:
                    first_time = t
                newest = t
                total += 1
                if rssi < args.min_rssi:
                    below += 1
                    continue
                info = parse_probe(frame_hex)
                if info is None:
                    not_probe += 1
                    continue

                mac = info["mac"]
                if mac not in mac_alias:
                    mac_alias[mac] = info["id"]
                device_id = mac_alias[mac]
                arrivals.append(t)

                if device_id not in devices:
                    color = SNIFF_COLORS[len(devices)] if len(devices) < len(SNIFF_COLORS) else SNIFF_OTHER
                    devices[device_id] = {
                        "name": KNOWN_DEVICES.get(device_id, "unknown"),
                        "color": color, "first": t, "last": t, "rssi": rssi, "count": 0,
                        "macs": set(), "ssids": set(), "times": [], "rssis": [],
                    }
                device = devices[device_id]
                device["last"] = t
                device["rssi"] = rssi
                device["count"] += 1
                device["macs"].add(mac)
                if info["ssid"] != "<hidden>":
                    device["ssids"].add(info["ssid"])
                device["times"].append(t)
                device["rssis"].append(rssi)

                key = (device_id, info["ssid"])
                if key not in last_logged or t - last_logged[key] >= PROBE_DEDUP_S:
                    last_logged[key] = t
                    clock = time.strftime("%H:%M:%S") if args.mode == "live" else f"{t - first_time:7.1f} s"
                    log_lines.append(f"[{clock}] {device['name']:<20} | ID {device_id} | "
                                     f"SEQ {info['seq']:4d} | {rssi:4d} dBm | MAC {mac} | "
                                     f"searching for: {info['ssid']}")
                    log_lines = log_lines[-SNIFF_LOG_ROWS:]
                    print(log_lines[-1], flush=True)

            # 2. Draw.
            if newest is not None:
                start = newest - args.sniff_window
                for device_id, device in devices.items():
                    while device["times"] and device["times"][0] < start - 1:
                        device["times"].pop(0)
                        device["rssis"].pop(0)
                    points = np.column_stack([np.array(device["times"]) - newest,
                                              np.array(device["rssis"])]) \
                        if device["times"] else np.empty((0, 2))
                    if device_id not in scatters:
                        scatters[device_id] = rssi_ax.scatter([], [], s=26, color=device["color"],
                                                             edgecolors="white", linewidths=0.6,
                                                             label=f"{device['name']} ({device_id})")
                    scatters[device_id].set_offsets(points)

                # Legend: the 8 most recently seen devices.
                recent = sorted(devices, key=lambda d: devices[d]["last"], reverse=True)[:8]
                handles = [scatters[d] for d in recent]
                rssi_ax.legend(handles=handles, loc="upper left", frameon=False, fontsize=8, ncol=2)

                # Table: newest first.
                order = sorted(devices, key=lambda d: devices[d]["last"], reverse=True)
                for row in range(SNIFF_TABLE_ROWS):
                    if row < len(order):
                        device_id = order[row]
                        device = devices[device_id]
                        ago = newest - device["last"]
                        ssids = ", ".join(sorted(device["ssids"])) or "-"
                        if len(ssids) > 28:
                            ssids = ssids[:27] + "…"
                        row_dots[row].set_text("●")
                        row_dots[row].set_color(device["color"])
                        row_texts[row].set_text(f"{device['name'][:19]:<20}{device_id:<12}"
                                                f"{device['rssi']:>5}{ago:>6.0f}s{device['count']:>8}"
                                                f"{len(device['macs']):>6}  {ssids}")
                        known = device_id in KNOWN_DEVICES
                        row_texts[row].set_color(TEXT if known or ago < 30 else TEXT2)
                        row_texts[row].set_fontweight("bold" if known else "normal")
                    else:
                        row_dots[row].set_text("")
                        row_texts[row].set_text("")
                if len(order) > SNIFF_TABLE_ROWS:
                    row_texts[-1].set_text(f"… and {len(order) - SNIFF_TABLE_ROWS + 1} more")
                    row_dots[-1].set_text("")

                log_text.set_text("\n".join(log_lines))

                while arrivals and arrivals[0] < newest - 10:
                    arrivals.pop(0)
                fig.suptitle(f"Sniffer   ·   {len(arrivals) / 10:.1f} probes/s   ·   "
                             f"{len(devices)} devices   ·   {total} frames, {below} below "
                             f"{args.min_rssi} dBm, {not_probe} not usable", x=0.01, ha="left",
                             color=TEXT, fontsize=12)

            plt.pause(REFRESH_S)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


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
    keep_s = args.reference + REFERENCE_GAP_S + SCORE_WINDOW_S + 1
    packet_times = {link: [] for link in links}
    packet_shapes = {link: [] for link in links}

    # Data for the plots (seconds, HOST clock).
    change_times = {link: [] for link in links}
    change_values = {link: [] for link in links}
    combined_times = [[] for _ in SIDES]
    combined_values = [[] for _ in SIDES]
    # Heatmap data of every direction, so it can switch when one is lost.
    heat_times = {link: [] for link in links}
    heat_rows = {link: [] for link in links}
    shown_heat_link = heat_link
    filters = [SideFilter(seed=i) for i in range(len(SIDES))]
    last_prob = [np.nan] * len(SIDES)

    # Lost ESPs: a direction without packets for LOST_AFTER_S is lost.
    last_packet = {link: None for link in links}
    lost_links = set()
    lost_sides = [False] * len(SIDES)
    lost_nodes = []

    # Directions that had no data while the thresholds were learned (an ESP
    # that was off then): learned later from their first --baseline seconds.
    late_rows = []
    late_start = None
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

    # Line crossings (one person).
    no_go = set()
    for part in args.no_go.split(","):
        part = part.strip()
        if part == "inside":
            no_go.add("inside")
        elif part in ("0", "1", "2"):
            no_go.add(int(part))
        elif part:
            sys.exit("--no-go: use inside and/or side numbers 0,1,2, e.g. --no-go inside,1")
    detector = CrossingDetector()
    tripwire = Tripwire(no_go, start_inside=args.start_inside)
    cross_times = [[] for _ in SIDES]       # Smoothed ratios for the crossings panel
    cross_values = [[] for _ in SIDES]
    cross_marks = []                        # (time, side, direction) for the panel
    region_key = [None]     # Set by keys 'i' / 'o' (a list, so the key handler can change it)

    next_step = None        # End time of the next 200 ms step to score
    first_time = None
    newest = None
    dropped = 0
    probes = 0

    plt.ion()
    combined = args.directions == "combined"
    fig, axes, direction_lines, combined_lines, side_lines, cross_lines, heat, (map_ax, info_ax) = \
        setup_figure(heat_name, title, combined, with_map=not args.no_map)
    zone_map = ZoneMap(map_ax, info_ax) if map_ax is not None else None
    shades = []
    cross_artists = []      # Crossing markers in the crossings panel

    # Keys in the plot window: 'i' = the person is inside the triangle now,
    # 'o' = outside now (to correct a missed or extra crossing).
    def on_key(event):
        if event.key == "i":
            region_key[0] = "inside"
        elif event.key == "o":
            region_key[0] = "outside"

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
                packet_times[link].append(t)
                packet_shapes[link].append(shape)
                last_packet[link] = t
                if not args.background and t < first_time + args.baseline:
                    baseline_rows.append((t, link, amp))
                elif baseline_done and link not in thresholds:
                    if late_start is None:
                        late_start = t
                    late_rows.append((t, link, amp))
                quality_count[link] += 1
                quality_levels[link].append(float(np.median(amp)))
                quality_peak[link] = max(quality_peak[link], float(amp.max()))
                quality_shapes[link].append(shape)
                heat_times[link].append(t)
                heat_rows[link].append(20 * np.log10(np.maximum(shape, 1e-3)))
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
                report_noise(baseline_rows, f"the first {args.baseline:.0f} s")
                baseline_rows = []
                baseline_done = True
                print(f"Thresholds from the first {args.baseline:.0f} s: {len(thresholds)}/6 directions, "
                      f"{len(side_thresholds)}/3 sides", flush=True)

            # Late thresholds for directions that were missing (an ESP that
            # came later). Keep the room calm for --baseline seconds then too.
            if late_start is not None and newest >= late_start + args.baseline:
                new_thresholds = thresholds_from_rows(late_rows, args.reference, args.margin)
                new_sides = side_thresholds_from_rows(late_rows, args.reference, args.margin)
                for link, value in new_thresholds.items():
                    thresholds.setdefault(link, value)
                for side, value in new_sides.items():
                    side_thresholds.setdefault(side, value)
                print(f"Late thresholds (ESP joined after the start): {len(new_thresholds)} directions, "
                      f"{len(new_sides)} sides. Now {len(thresholds)}/6 directions, "
                      f"{len(side_thresholds)}/3 sides", flush=True)
                late_rows = []
                late_start = None

            # Lost links, sides and ESPs (only once every ESP had a chance).
            if newest is not None and newest - first_time > LOST_AFTER_S:
                lost_links = set()
                for link in links:
                    if last_packet[link] is None or newest - last_packet[link] > LOST_AFTER_S:
                        lost_links.add(link)
                for s, side in enumerate(SIDES):
                    lost_sides[s] = all(PAIRS.index(pair) in lost_links for pair in side)
                now_lost = lost_nodes_from(lost_links)
                for node in now_lost:
                    if node not in lost_nodes:
                        print(f"{ROLES[node]} lost (no packets for {LOST_AFTER_S:.0f} s). "
                              "Its sides are off, the rest keeps working.", flush=True)
                for node in lost_nodes:
                    if node not in now_lost:
                        print(f"{ROLES[node]} is back.", flush=True)
                lost_nodes = now_lost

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
                for s, side in enumerate(SIDES):
                    a = ratios.get(PAIRS.index(side[0]))
                    b = ratios.get(PAIRS.index(side[1]))
                    if combined and s in combined_ratios:
                        # One combined ratio: given to the filter for both inputs.
                        a = combined_ratios[s]
                        b = a
                    elif a is None:
                        # Only one direction left (the other one lost or not
                        # learned yet): use it for both inputs.
                        a = b
                    elif b is None:
                        b = a

                    if lost_sides[s]:
                        # Nothing arrives on this side: no motion, and start
                        # the filter fresh when the side comes back.
                        filters[s] = SideFilter(seed=s)
                        motion[s] = False
                        p = None
                    else:
                        p = filters[s].step(a, b)
                    if p is not None:
                        if not motion[s] and p > SideFilter.THRESHOLD:
                            motion[s] = True
                        elif motion[s] and p < MOTION_OFF:
                            motion[s] = False
                    side_ratios = [r for r in (a, b) if r is not None]
                    last_ratios[s] = float(np.mean(side_ratios)) if side_ratios else np.nan
                    last_prob[s] = np.nan if p is None else p
                    prob_times[s].append(next_step - STEP_S / 2)
                    prob_values[s].append(np.nan if p is None else p)
                    motion_values[s].append(motion[s])

                # Line crossings: one detector for the whole triangle (one person).
                side_values = []
                for s in range(len(SIDES)):
                    side_values.append(np.nan if lost_sides[s] else last_ratios[s])
                crossing = detector.step(next_step, side_values)
                for s in range(len(SIDES)):
                    cross_times[s].append(next_step - STEP_S / 2)
                    cross_values[s].append(detector.smoothed[s])
                if crossing is not None:
                    cross_time, side, peak, second = crossing
                    direction = tripwire.cross(cross_time, side)
                    cross_marks.append((cross_time, side, direction))
                    print(f"{cross_time - first_time:7.1f} s  crossed {side_name(SIDES[side])} "
                          f"({'into' if direction == 'in' else 'out of'} the triangle; "
                          f"peak {peak:.1f}x, next side {second:.1f}x)  ->  "
                          f"{REGION_NAMES[tripwire.region]}", flush=True)
                    if tripwire.alarm():
                        print("          ALARM: no-go area", flush=True)

                # Forget packets no score needs any more.
                for link in links:
                    drop_older(packet_times[link], packet_shapes[link], next_step - keep_s)
                next_step += STEP_S

            # Keys 'i' / 'o': manual correction of where the person is.
            if region_key[0] is not None:
                tripwire.set_region(region_key[0])
                print(f"Set by hand: person {REGION_NAMES[tripwire.region]}", flush=True)
                region_key[0] = None

            # 4. Draw the last `window` seconds.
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

                # Heatmap: the chosen direction, or another one while it is lost.
                wanted = heat_link
                if heat_link in lost_links:
                    alive = [link for link in links if link not in lost_links]
                    if alive:
                        wanted = alive[0]
                if wanted != shown_heat_link:
                    shown_heat_link = wanted
                    tx, rx = PAIRS[wanted]
                    note = "" if wanted == heat_link else "   (chosen one lost)"
                    heat.axes.set_title(f"{ROLES[tx]} → {ROLES[rx]}: amplitude per subcarrier{note}",
                                        loc="left", color=TEXT, fontsize=10)
                if heat_times[shown_heat_link]:
                    h_t = np.array(heat_times[shown_heat_link])
                    keep = h_t >= start
                    if keep.any():
                        matrix, first_edge, last_edge = binned_median_rows(
                            h_t[keep], np.array(heat_rows[shown_heat_link])[keep], start, newest, STEP_S)
                        heat.set_data(matrix.T)
                        heat.set_extent((first_edge - newest, last_edge - newest, -0.5, 50.5))

                # Crossings panel: smoothed ratios, scale at least 0..4, and a
                # marker with the line's name at every counted crossing.
                top = 4.0
                for s, line in enumerate(cross_lines):
                    y = np.array(cross_values[s])
                    line.set_data(np.array(cross_times[s]) - newest, y)
                    if len(y) and np.isfinite(y).any():
                        top = max(top, float(np.nanmax(y)) * 1.1)
                axes[4].set_ylim(0, top)
                for artist in cross_artists:
                    artist.remove()
                cross_artists = []
                for cross_time, side, direction in cross_marks:
                    if cross_time < start:
                        continue
                    x = cross_time - newest
                    cross_artists.append(axes[4].axvline(x, color=SIDE_COLORS[side], linewidth=1.5))
                    label = f"{side_name(SIDES[side])} {'in' if direction == 'in' else 'out'}"
                    cross_artists.append(axes[4].text(x, 0.03, " " + label, rotation=90, va="bottom",
                                                      ha="left", fontsize=8, color=TEXT,
                                                      transform=axes[4].get_xaxis_transform()))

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
                if baseline_done:
                    status += f"   ·   person: {REGION_NAMES[tripwire.region]}"
                    if tripwire.alarm():
                        status = "ALARM (no-go area)   ·   " + status
                if lost_nodes:
                    status += "   ·   LOST: " + ", ".join(ROLES[n] for n in lost_nodes)
                fig.suptitle(f"{status}   ·   newest packet {newest:.1f} s (HOST clock)   ·   "
                             f"dropped on ESP32: {dropped}   ·   probes: {probes}",
                             x=0.01, ha="left", color=TEXT, fontsize=11)

                # Zone map.
                if zone_map is not None:
                    learning_left = None if baseline_done else left
                    zone_map.update(motion, last_prob, lost_sides, lost_nodes, tripwire, newest,
                                    learning_left)

                # 5. Forget plot data older than the window.
                limit = start - 1
                for link in links:
                    drop_older(change_times[link], change_values[link], limit)
                for s in range(len(SIDES)):
                    drop_older(combined_times[s], combined_values[s], limit)
                for link in links:
                    drop_older(heat_times[link], heat_rows[link], limit)
                for s in range(len(SIDES)):
                    while prob_times[s] and prob_times[s][0] < limit:
                        prob_times[s].pop(0)
                        prob_values[s].pop(0)
                        motion_values[s].pop(0)
                    drop_older(cross_times[s], cross_values[s], limit)
                while cross_marks and cross_marks[0][0] < limit:
                    cross_marks.pop(0)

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
    live.add_argument("--sniff", action="store_true",
                      help="Sniffer only: stop the CSI rounds, capture probe requests, show the "
                           "sniffer window. OUTPUT then holds the probe requests")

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
        p.add_argument("--no-go", default="inside",
                       help="Areas that raise the alarm: inside (the triangle) and/or side numbers "
                            "0 (HOST-NODE_1), 1 (NODE_1-NODE_2), 2 (HOST-NODE_2) for the area beyond "
                            "that line, e.g. --no-go inside,1 (default inside)")
        p.add_argument("--start-inside", action="store_true",
                       help="The person starts inside the triangle (default: outside)")
        p.add_argument("--window", type=float, default=30.0, help="Seconds shown (default 30)")
        p.add_argument("--no-map", action="store_true", help="Plots only, without the zone map")
        p.add_argument("--heatmap", default="1,2", help="Direction for the heatmap, tx,rx (default 1,2)")
        p.add_argument("--min-rssi", type=int, default=-65,
                       help="Sniffer: ignore probe requests weaker than this (default -65 dBm)")
        p.add_argument("--sniff-window", type=float, default=120.0,
                       help="Sniffer: seconds shown in the RSSI plot (default 120)")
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
        if args.sniff:
            sniffer = True
            worker = threading.Thread(target=sniff_serial_worker, daemon=True,
                                      args=(port, args.output, items, stop))
            title = f"Wi-Fi sniffer · live · {args.port}"
        else:
            sniffer = False
            worker = threading.Thread(target=serial_worker, daemon=True,
                                      args=(port, args.output, items, stop, args.start, False))
            title = f"Wi-Fi sensing · live · {args.port}"
    elif is_probe_file(args.recording):
        sniffer = True
        rows = read_probe_rows(args.recording)
        worker = threading.Thread(target=probe_replay_worker, daemon=True,
                                  args=(rows, items, stop, args.speed))
        title = f"Wi-Fi sniffer · replay · {args.recording.name}"
    else:
        sniffer = False
        rows = read_csv_rows(args.recording)
        worker = threading.Thread(target=replay_worker, daemon=True,
                                  args=(rows, items, stop, args.speed))
        title = f"Wi-Fi sensing · replay · {args.recording.name}"

    worker.start()
    try:
        if sniffer:
            run_sniffer(args, items, stop, title)
        else:
            run(args, items, stop, title)
    finally:
        stop.set()
        worker.join(timeout=2)
        if args.mode == "live":
            port.close()


if __name__ == "__main__":
    main()
