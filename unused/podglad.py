"""Live view of a recording: how much each link changed, updated twice a second.

Run in a second terminal while rejestrator_espnow.py is recording:

    python podglad.py drzwi_6.csv
    python podglad.py drzwi_6.csv --tlo tlo_6.csv --sciezka 1,2

Top three panels: one per link (both directions). The value is
1 - correlation between the packet's subcarrier shape and the reference
shape of that direction: 0 = same as the reference, higher = the channel
changed (something moved). Bottom panel: amplitude per subcarrier of one
direction, in dB relative to the packet mean.

Reference: the background file (--tlo), or otherwise the first --baseline
seconds of the live data. Close the window or press Ctrl+C to stop.
"""
import argparse
import time

import numpy as np
import matplotlib.pyplot as plt

from dane import Reader, recording
from lacza import PAIRS, ROLES

LINKS = ((0, 1), (1, 2), (0, 2))   # Panels: HOST-NODE_1, NODE_1-NODE_2, HOST-NODE_2
BIN_S = 0.25                       # Line plots: median per 0.25 s
HEAT_BIN_S = 0.2                   # Heatmap: median per 0.2 s
REFRESH_S = 0.5

BLUE = "#257de0"
ORANGE = "#f47230"
TEXT = "#191919"
GRID = "#e6e6e6"


def normalized(amp):
    """Divide by the packet mean so the receiver's gain (AGC) cancels out."""
    return amp / max(amp.mean(), 1e-9)


def change(amp, ref):
    """1 - correlation with the reference shape."""
    a = normalized(amp)
    if a.std() < 1e-9 or ref.std() < 1e-9:
        return np.nan
    return 1.0 - np.corrcoef(a, ref)[0, 1]


def reference_from_rows(rows):
    """Median normalized shape per direction. Returns {link_index: shape}."""
    refs = {}
    for link in range(len(PAIRS)):
        shapes = [normalized(amp) for _, i, amp in rows if i == link]
        if len(shapes) >= 10:
            refs[link] = np.median(np.stack(shapes), axis=0)
    return refs


def binned_median(times, values, start, end, width):
    """Median of values in bins of `width` seconds. Empty bins are NaN (a gap)."""
    edges = np.arange(start, end + width, width)
    centers = edges[:-1] + width / 2
    out = np.full(len(centers), np.nan)
    index = np.floor((times - start) / width).astype(int)
    for b in range(len(centers)):
        in_bin = values[index == b]
        if len(in_bin) > 0:
            out[b] = np.median(in_bin)
    return centers, out


def binned_median_rows(times, matrix, start, end, width):
    """Same as binned_median, but for a 2D array (one row per packet)."""
    edges = np.arange(start, end + width, width)
    out = np.full((len(edges) - 1, matrix.shape[1]), np.nan)
    index = np.floor((times - start) / width).astype(int)
    for b in range(len(edges) - 1):
        in_bin = matrix[index == b]
        if len(in_bin) > 0:
            out[b] = np.median(in_bin, axis=0)
    return out


def setup_figure(heat_name):
    fig, axes = plt.subplots(4, 1, figsize=(10, 9), sharex=True,
                             gridspec_kw={"height_ratios": [1, 1, 1, 1.3]})
    lines = {}
    for ax, (a, b) in zip(axes[:3], LINKS):
        for (tx, rx), color, style in (((a, b), BLUE, "-"), ((b, a), ORANGE, "--")):
            label = f"{ROLES[tx]} → {ROLES[rx]}"
            line, = ax.plot([], [], color=color, linestyle=style, linewidth=2, label=label)
            lines[PAIRS.index((tx, rx))] = line
        ax.set_title(f"Link {ROLES[a]} ↔ {ROLES[b]}", loc="left", color=TEXT, fontsize=11)
        ax.set_ylim(0, 0.5)
        ax.grid(axis="y", color=GRID)
        ax.legend(loc="upper left", frameon=False, fontsize=9, ncol=2)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
    axes[1].set_ylabel("change vs. reference (1 − correlation)")

    heat_ax = axes[3]
    heat = heat_ax.imshow(np.full((51, 2), np.nan), aspect="auto", origin="lower",
                          cmap="Blues", vmin=-8, vmax=4, interpolation="nearest")
    # Colour bar outside the plot area, so the heatmap keeps the same width
    # as the panels above it.
    bar_ax = heat_ax.inset_axes([1.01, 0, 0.015, 1])
    fig.colorbar(heat, cax=bar_ax, label="dB vs. packet mean")
    heat_ax.set_title(f"{heat_name}: amplitude per subcarrier", loc="left", color=TEXT, fontsize=11)
    heat_ax.set_yticks([0, 25, 50])
    heat_ax.set_yticklabels(["-26", "+2", "+26"])
    heat_ax.set_ylabel("subcarrier")
    heat_ax.set_xlabel("seconds before the newest packet")
    fig.suptitle("Waiting for data…", x=0.01, ha="left", color=TEXT, fontsize=12)
    fig.tight_layout(rect=(0, 0, 0.95, 0.96))
    return fig, axes, lines, heat


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("csv", help="CSV written by rejestrator_espnow.py")
    parser.add_argument("--tlo", help="Background recording used as reference")
    parser.add_argument("--baseline", type=float, default=4.0,
                        help="Without --tlo: seconds of live data used as reference (default 4)")
    parser.add_argument("--okno", type=float, default=30.0, help="Seconds shown (default 30)")
    parser.add_argument("--sciezka", default="1,2", help="Direction for the heatmap, tx,rx (default 1,2)")
    parser.add_argument("--od-poczatku", action="store_true",
                        help="Read the file from the beginning instead of only new data")
    args = parser.parse_args()

    heat_pair = tuple(int(x) for x in args.sciezka.split(","))
    if heat_pair not in PAIRS:
        parser.error("--sciezka must be two different roles 0..2, e.g. 1,2")
    heat_link = PAIRS.index(heat_pair)
    heat_name = f"{ROLES[heat_pair[0]]} → {ROLES[heat_pair[1]]}"

    refs = reference_from_rows(recording(args.tlo)) if args.tlo else {}
    baseline_rows = []          # Collects the first seconds when there is no --tlo
    first_time = None
    pending = []                # Rows that arrived before the reference was ready

    # Everything received so far: per direction lists of times (s) and values.
    times = {link: [] for link in range(len(PAIRS))}
    changes = {link: [] for link in range(len(PAIRS))}
    heat_times = []
    heat_rows = []

    reader = Reader(args.csv)
    if not args.od_poczatku:
        reader.skip_existing()

    plt.ion()
    fig, axes, lines, heat = setup_figure(heat_name)

    try:
        while plt.fignum_exists(fig.number):
            rows = reader.read_new()

            # Build the reference from the first seconds of data if needed.
            if not args.tlo and len(refs) < len(PAIRS):
                for row in rows:
                    if first_time is None:
                        first_time = row[0]
                    if row[0] < first_time + args.baseline * 1e6:
                        baseline_rows.append(row)
                if rows and rows[-1][0] >= first_time + args.baseline * 1e6:
                    refs = reference_from_rows(baseline_rows)

            # Line plots need the reference. Keep rows until it is ready, so the
            # first seconds are not lost.
            pending.extend(rows)
            reference_ready = args.tlo or len(refs) == len(PAIRS)
            if reference_ready:
                for t, link, amp in pending:
                    if link in refs:
                        times[link].append(t / 1e6)
                        changes[link].append(change(amp, refs[link]))
                pending = []

            for t, link, amp in rows:
                seconds = t / 1e6
                if link == heat_link:
                    heat_times.append(seconds)
                    heat_rows.append(20 * np.log10(np.maximum(normalized(amp), 1e-3)))

            newest = max((ts[-1] for ts in times.values() if ts), default=None)
            if newest is not None:
                start = newest - args.okno

                for link, line in lines.items():
                    t_arr = np.array(times[link])
                    v_arr = np.array(changes[link])
                    keep = t_arr >= start
                    x, y = binned_median(t_arr[keep], v_arr[keep], start, newest, BIN_S)
                    line.set_data(x - newest, y)

                h_t = np.array(heat_times)
                keep = h_t >= start
                if keep.any():
                    matrix = binned_median_rows(h_t[keep], np.array(heat_rows)[keep],
                                                start, newest, HEAT_BIN_S)
                    heat.set_data(matrix.T)
                    heat.set_extent((-args.okno, 0, -0.5, 50.5))

                axes[0].set_xlim(-args.okno, 0)
                fig.suptitle(f"Live CSI · newest packet at {newest:.1f} s (HOST clock)",
                             x=0.01, ha="left", color=TEXT, fontsize=12)
            else:
                fig.suptitle("Waiting for data…", x=0.01, ha="left", color=TEXT, fontsize=12)

            if not args.tlo and len(refs) < len(PAIRS):
                axes[0].set_title(f"Collecting reference ({args.baseline:.0f} s, keep the room still)…",
                                  loc="right", fontsize=9, color="#666666")
            else:
                axes[0].set_title("", loc="right")

            # Forget data older than the window, so memory stays small.
            for link in times:
                while times[link] and times[link][0] < (newest or 0) - args.okno - 1:
                    times[link].pop(0)
                    changes[link].pop(0)
            while heat_times and heat_times[0] < (newest or 0) - args.okno - 1:
                heat_times.pop(0)
                heat_rows.pop(0)

            plt.pause(REFRESH_S)
    except KeyboardInterrupt:
        pass
    finally:
        reader.file.close()


if __name__ == "__main__":
    main()
