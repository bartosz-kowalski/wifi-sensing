"""Raport offline z pary plików utworzonych przez bramka.py. Zbiorcza jakość V1/V2 i detekcja zdarzeń."""
import argparse
import csv
from collections import Counter
from html import escape
from io import StringIO
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator
import numpy as np

EVENT_COLORS = {
    "WEJSCIE": "#1e7e34",
    "WYJSCIE": "#b02a37",
    "RUCH_PRZY_PROGU": "#7b2cbf",
    "NIEPELNE": "#9a6700",
    "NIEJEDNOZNACZNE": "#5c636a",
}

EVENT_LABELS = {
    "WEJSCIE": "Wejście (Korytarz → Pokój)",
    "WYJSCIE": "Wyjście (Pokój → Korytarz)",
    "RUCH_PRZY_PROGU": "Ruch przy progu (S1–S2)",
    "NIEPELNE": "Epizod niepełny (Tylko 1 strona)",
    "NIEJEDNOZNACZNE": "Epizod niejednoznaczny",
}

def read(path, columns):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not set(columns.split()).issubset(reader.fieldnames or []):
            raise ValueError(f"{path}: brak wymaganych kolumn")
        return list(reader)

def table(headers, rows):
    def cells(tag, items):
        return "".join(f"<{tag}>{escape(str(item))}</{tag}>" for item in items)
    body = "".join("<tr>" + cells("td", row) + "</tr>" for row in rows)
    return "<table><thead><tr>" + cells("th", headers) + "</tr></thead><tbody>" + body + "</tbody></table>"

def build(prefix):
    win = read(Path(prefix + "_okna.csv"), "koniec_s v1_z1_z2 v2_osoby_pokoj braki_bin spoznione_lacznie")
    try:
        ev = read(Path(prefix + "_zdarzenia.csv"), "potwierdzenie_s zdarzenie osoby_pokoj bilans")
    except FileNotFoundError:
        ev = []
        
    labels = Counter(row["zdarzenie"] for row in ev)
    times = [float(r["koniec_s"]) for r in win]
    states = [r["v1_z1_z2"] for r in win]
    has_v1 = any("," in s or s in ("BRAK_DANYCH", "NIEJEDNOZNACZNE") for s in states)

    summary_line = (
        f"<p><b>{labels['WEJSCIE']}</b> wejść · <b>{labels['WYJSCIE']}</b> wyjść · "
        f"<b>{labels['RUCH_PRZY_PROGU']}</b> ruch przy progu (S1–S2) · "
        f"<b>{labels['NIEPELNE']}</b> niepełnych · <b>{labels['NIEJEDNOZNACZNE']}</b> niejednoznacznych</p>"
    )

    journal = table(
        ["Potwierdzenie [s]", "Zdarzenie", "Interpretacja", "Osoby w pokoju", "Bilans"],
        (
            [
                r["potwierdzenie_s"],
                r["zdarzenie"],
                EVENT_LABELS.get(r["zdarzenie"], "—"),
                r["osoby_pokoj"],
                r["bilans"],
            ]
            for r in ev
        ),
    )

    if not win:
        return f"<html><main><h1>Raport Pusty</h1><p>Brak pełnych okien 4 s w pliku wynikowym.</p></main></html>"

    v2_people = [int(r["v2_osoby_pokoj"]) for r in win]
    v2_balance = [int(r.get("v2_bilans", r["v2_osoby_pokoj"])) for r in win]
    bad_bins = [int(r["braki_bin"]) for r in win]
    total_bad = sum(bad_bins)
    total_bins = 20 * len(win)
    pct_missing = 100.0 * total_bad / total_bins if total_bins else 0.0

    nrows = 3 if has_v1 else 2
    fig, axes = plt.subplots(nrows, 1, sharex=True, figsize=(9, 6.8 if has_v1 else 4.9), constrained_layout=True)

    if has_v1:
        pairs = [list(map(int, s.split(","))) if "," in s else [np.nan, np.nan] for s in states]
        sums = [p[0] + p[1] if np.isfinite(p[0]) else np.nan for p in pairs]
        for i, color in enumerate(["#1b6ca8", "#c85a17"]):
            axes[0].plot(times, [p[i] for p in pairs], ".-", drawstyle="steps-post", color=color, label=f"Z{i+1} (Strefa {i+1})")
        axes[0].plot(times, sums, ".--", drawstyle="steps-post", color="#495057", alpha=0.85, label="Suma Z1+Z2")
        axes[0].legend(loc="upper right", ncol=3)
        axes[0].set_title("V1 · Estymacja Obsady w strefach (Korytarz Z1, Pokój Z2)")
        ax_v2, ax_bad = axes[1], axes[2]
    else:
        ax_v2, ax_bad = axes[0], axes[1]

    ax_v2.plot(times, v2_people, ".-", drawstyle="steps-post", color="#27594b", linewidth=1.8, label="Osoby w pokoju (V2)")
    if v2_balance != v2_people:
        ax_v2.plot(times, v2_balance, ".--", drawstyle="steps-post", color="#6c757d", alpha=0.85, label="Bilans przejść netto")
    
    seen = set()
    for r in ev:
        t, kind = float(r["potwierdzenie_s"]), r["zdarzenie"]
        label = EVENT_LABELS.get(kind, kind) if kind not in seen else None
        seen.add(kind)
        ax_v2.axvline(t, color=EVENT_COLORS.get(kind, "#6e536e"), alpha=0.65, linestyle="--", linewidth=1.2, label=label)
        
    ax_v2.legend(loc="upper right", ncol=3)
    ax_v2.set_title("V2 · Kierunkowy Licznik Zdarzeń")

    bar_centers = [t - 2.0 for t in times]
    ax_bad.bar(bar_centers, bad_bins, width=3.2, color="#9c4938", alpha=0.88, label="Braki w paczce (<3 próbek / 200 ms)")
    ax_bad.axhline(20, color="#6c757d", linestyle=":", linewidth=1.0, label="Maks. 20 przedziałów / okno 4s")
    ax_bad.legend(loc="upper right", ncol=2)
    ax_bad.set_title("V2 · Diagnostyka ciągłości transmisji w oknie bramki")
    ax_bad.set_xlabel("Czas od początku rejestracji [s]")

    for ax in axes:
        ax.grid(axis="y", alpha=0.22)
        ymin, ymax = ax.get_ylim()
        ax.set_ylim(bottom=min(-0.1, ymin - 0.2), top=max(1.1, ymax))
        ax.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=6))
    ax_bad.set_ylim(0, 21)

    svg = StringIO()
    fig.savefig(svg, format="svg")
    plt.close(fig)
    svg_text = svg.getvalue()[svg.getvalue().index("<svg"):]

    diagnostics = []
    if pct_missing >= 15.0:
        diagnostics.append(f"<b>Ostrzeżenie:</b> {total_bad}/{total_bins} ({pct_missing:.1f}%) przedziałów czasowych miało zbyt mało danych z ESP. Znaczna utrata pakietów, ale bufor maskowania przejścia prawdopodobnie ustabilizował zdarzenia.")
    if min(v2_balance) < 0:
        diagnostics.append(f"<b>Błąd Logiki Fizycznej:</b> Bilans osiągnął ujemną wartość ({min(v2_balance)}). Odnotowano więcej wyjść niż wejść po rozpoczęciu sesji lub wygenerowano fałszywe zdarzenia od szumu.")
    diag_html = "".join(f"<p class='note'>{d}</p>" for d in diagnostics)

    detail = table(
        ["Koniec okna [s]", "V1 (Z1,Z2)", "V2 pokój", "Braki V2 (/20)"],
        ([r["koniec_s"], r["v1_z1_z2"] or "wyłączona", r["v2_osoby_pokoj"], f"{r['braki_bin']}/20"] for r in win)
    )

    return f"""<!doctype html><html lang="pl"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Raport CSI · {escape(Path(prefix).name)}</title><style>
*{{box-sizing:border-box}} body{{max-width:980px;margin:36px auto;padding:0 20px;color:#21343a;background:#faf9f5;font:16px/1.5 system-ui}}
h1,h2{{line-height:1.2}} h1{{font-family:Georgia,serif}} section,details{{background:white;border:1px solid #d5dedb;padding:18px;margin:16px 0;border-radius:8px;overflow-x:auto}}
.note{{background:#fff8e6;border-left:4px solid #d39e00;padding:10px 14px;border-radius:4px;margin-bottom:15px;}}
svg{{width:100%;height:auto}} table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}} td,th{{text-align:left;padding:6px;border-bottom:1px solid #ddd}}summary{{cursor:pointer}}
</style><main><h1>Zbiorcza Analiza Bramki · {escape(Path(prefix).name)}</h1>
<section><h2>Diagnostyka i Statystyki</h2>{summary_line}{diag_html}{svg_text}</section>
<section><h2>Zdarzenia rozstrzygnięte w progu (Zalogowane)</h2>{journal if ev else "<p>Brak zarejestrowanych zdarzeń.</p>"}</section>
<details><summary>Szczegóły okien co 4s</summary>{detail}</details></main></html>"""

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("prefiks")
    args = p.parse_args()
    output = Path(args.prefiks + "_raport.html")
    output.write_text(build(args.prefiks), encoding="utf-8")
    print(output.resolve())