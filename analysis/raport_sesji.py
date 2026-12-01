"""Szczegółowy raport badawczy z sesji CSI (wizualizacja amplitudy, diagnoza łączy)."""
import argparse
import csv
from collections import Counter, defaultdict
from html import escape
from io import StringIO
from pathlib import Path

# Używamy ujednoliconych zmiennych i modułów stworzonych wcześniej
from raport import plt, np, EVENT_COLORS, EVENT_LABELS
from dane import Reader, recording
from model import train, windows, sessions
from lacza import NAMES
from przejscia import BIN, background, block, score

def svg_image(fig):
    buf = StringIO()
    fig.savefig(buf, format="svg")
    plt.close(fig)
    return buf.getvalue()[buf.getvalue().index("<svg"):]

def table(headers, rows):
    def cells(tag, items):
        return "".join(f"<{tag}>{escape(str(item))}</{tag}>" for item in items)
    body = "".join("<tr>" + cells("td", row) + "</tr>" for row in rows)
    return "<table><thead><tr>" + cells("th", headers) + "</tr></thead><tbody>" + body + "</tbody></table>"

def chart(series, labels, ylabel, colors=None, hlines=(), markers=()):
    fig, ax = plt.subplots(figsize=(9, 2.8), constrained_layout=True)
    for idx, ((x, y), label) in enumerate(zip(series, labels)):
        kw = {"color": colors[idx]} if colors and idx < len(colors) else {}
        ax.plot(x, y, ".-", ms=3, linewidth=1.3, label=label, **kw)
    for yval, hlabel, hcolor in hlines:
        ax.axhline(yval, color=hcolor, linestyle=":", linewidth=1.1, label=hlabel)
        
    seen = set()
    for t, kind in markers:
        color = EVENT_COLORS.get(kind, "#6e536e")
        label = f"{EVENT_LABELS.get(kind, kind)}" if kind not in seen else None
        seen.add(kind)
        ax.axvline(t, color=color, alpha=0.6, linestyle="--", linewidth=1.1, label=label)
        
    ax.set(xlabel="Czas rejestracji [s]", ylabel=ylabel)
    ax.legend(loc="upper right", ncol=3, fontsize=8.5)
    ax.grid(alpha=0.2)
    return svg_image(fig)

def amplitude_section(rows, params, markers):
    bins = defaultdict(lambda: defaultdict(list))
    for t, link, amp in rows:
        bins[link][t // BIN].append(amp)
    first, last = rows[0][0] // BIN, rows[-1][0] // BIN
    ticks = np.arange(first + 1, last + 2) * BIN / 1e6
    items = []

    for link in range(6):
        groups = bins.get(link, {})
        if not groups: continue

        length = Counter(len(a) for values in groups.values() for a in values).most_common(1)[0][0]
        mask, ref = np.ones(length, dtype=bool), None
        if params and link < len(params):
            mask, ref, _, _ = params[link]
            length = len(mask)

        heat = np.full((len(ticks), int(mask.sum())), np.nan)
        amplitudes = np.full(len(ticks), np.nan)
        for i, values in groups.items():
            matching = [a for a in values if len(a) == length]
            if not matching: continue
            x = np.stack(matching)
            amplitudes[i - first] = np.median(x)
            used = x[:, mask]
            if ref is not None:
                used = used / np.maximum(used.mean(axis=1, keepdims=True), 1e-9) - ref
            heat[i - first] = np.median(used, axis=0)

        fig, ax = plt.subplots(figsize=(9, 3), constrained_layout=True)
        if ref is None:
            vmin, vmax, cmap = 0, float(np.nanpercentile(heat, 98)), "viridis"
            unit = "Amplituda |CSI| [Surowa]"
        else:
            vmax = float(np.nanpercentile(np.abs(heat), 98))
            vmin, cmap = -max(vmax, 1e-6), "RdBu_r"
            unit = "Zmiana CSI od Tła"
            
        cmap = plt.get_cmap(cmap).copy()
        cmap.set_bad("#dadada")
        image = ax.imshow(heat.T, aspect="auto", interpolation="nearest", origin="lower",
                          extent=(first * BIN / 1e6, ticks[-1], 0.5, heat.shape[1] + 0.5),
                          vmin=vmin, vmax=vmax, cmap=cmap)
        fig.colorbar(image, ax=ax, label=unit)
        ax.set_ylabel("Indeks zachowanej podnośnej")
        ax.set_xlabel("Czas rejestracji [s]")
        items.append(f"<h3>Łącze: {NAMES[link]}</h3>" + svg_image(fig) +
                     chart([(ticks, amplitudes)], [f"Mediana Amplitudy"], "|CSI|", markers=markers))

    return f"<p>Poniżej Heatmapy 2D obrazujące odpowiedź częstotliwościową i siłę zaburzenia propagacji na podnośnych kanału 2.4 GHz.</p>" + "".join(items)

def gate_signal_section(rows, params, markers):
    bins = defaultdict(list)
    for row in rows:
        bins[row[0] // BIN].append(row)
    indexes = range(min(bins), max(bins) + 1)
    ticks = np.array([(i + 1) * BIN / 1e6 for i in indexes])
    
    per_link_ratios = {}
    for link, (mask, ref, high, low) in enumerate(params):
        values = []
        for i in indexes:
            a = block(bins.get(i, []), link)
            values.append(score(a, mask, ref) if a is not None and a.shape[1] == len(mask) else np.nan)
        per_link_ratios[link] = np.asarray(values) / high

    # Grupujemy po 3 fizycznych bokach trójkąta by uprościć czytelnosć dla użytkownika
    physical_groups = [
        ("S1: Korytarz (HOST↔NODE_1)", [0, 2], "#1b6ca8"),
        ("S2: Pokój (HOST↔NODE_2)", [1, 3], "#c85a17"),
        ("Próg Drzwiowy (NODE_1↔NODE_2)", [4, 5], "#7b2cbf"),
    ]
    group_series, group_labels, group_colors = [], [], []
    for gname, glinks, gcolor in physical_groups:
        stacked = np.vstack([per_link_ratios[l] for l in glinks if l in per_link_ratios])
        with np.errstate(all="ignore"):
            envelope = np.nanmax(stacked, axis=0)
        group_series.append((ticks, envelope))
        group_labels.append(gname)
        group_colors.append(gcolor)

    return (
        "<p>Wartość <b>1.0 na osi Y oznacza próg decyzyjny (aktywację)</b> strefy na podstawie kalibracji. "
        "Układ trójkątny asymetryczny: sprawdź przesunięcie czasowe piku pomiędzy S1 (Korytarz) a S2 (Pokój).</p>"
        + chart(group_series, group_labels, "Maksimum z pary (odchylenie / próg)", 
                markers=markers, colors=group_colors, hlines=[(1.0, "Próg detekcji zdarzenia", "#dc3545")])
    )

def signal_quality_section(rows, rejected):
    times = np.array([t for t, k, _ in rows]) / 1e6
    gaps = np.diff(times)
    max_gap = max(gaps) * 1000 if len(gaps) else 0
    return (
        f"<p><b>Jakość UART i zrzutu CSI:</b> Odrzucone zniekształcone ciągi tekstowe: <b>{rejected}</b>. "
        f"Zdekodowano poprawnie: <b>{len(rows)} ramek</b>.</p>"
        f"<p><b>Największa utrata ciągłości (luka w transmisji na linii):</b> {max_gap:.1f} ms.</p>"
        f"<p class='ok'>Jeżeli maksymalna luka nie przekracza ~500 ms (Twój wprowadzony bufor w Gate.MAX_LOSS_BINS to z reguły 600ms), "
        f"bramka powinna skutecznie podtrzymać epizody wchodzenia/wychodzenia i zignorować przerwę z transmisji ESP.</p>"
    )

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("sesja", type=Path)
    p.add_argument("--tlo", help="Plik tła z kalibracją")
    p.add_argument("--bramka", help="Prefiks do powiązanych plików .csv utworzonych przez wirtualną bramkę w przejscia.py")
    args = p.parse_args()
    
    reader = Reader(args.sesja)
    try:
        rows = reader.read_new()
    finally:
        reader.file.close()
    if not rows:
        p.error("Brak poprawnych próbek CSI do analizy.")
        
    markers = []
    if args.bramka:
        try:
            with open(args.bramka + "_zdarzenia.csv", encoding="utf-8-sig", newline="") as stream:
                markers = [(float(r["potwierdzenie_s"]), r["zdarzenie"]) for r in csv.DictReader(stream)]
        except FileNotFoundError:
            print(f"Ostrzeżenie: Nie znaleziono pliku zdarzeń dla {args.bramka}. Pomiń rysowanie znaczników.")
            
    params_v2 = background(args.tlo) if args.tlo else None
    rejected = sum(reader.bad.values())

    sections = []
    sections.append(("Diagnoza Transmisji i Rejestratora", signal_quality_section(rows, rejected)))
    if params_v2:
        sections.append(("Znormalizowana Wykrywalność (Koperty Asymetryczne)", gate_signal_section(rows, params_v2, markers)))
    sections.append(("Amplitudy Podnośnych OFDM na Poszczególnych Torach Radia", amplitude_section(rows, params_v2, markers)))

    title = escape(args.sesja.stem)
    out = args.sesja.with_name(args.sesja.stem + "_diagnoza.html")
    css = (
        "body{max-width:1080px;margin:32px auto;padding:0 20px;font:16px/1.5 system-ui;color:#18323a;background:#fdfcfc}"
        "h1,h2,h3{font-family:Georgia,serif} section{background:white;padding:20px;margin:20px 0;border:1px solid #eaeaea;border-radius:12px;box-shadow: 0 4px 6px -1px rgb(0 0 0 / 0.05);}"
        ".ok{background:#edf7ed;border-left:4px solid #2e7d32;padding:10px 14px;border-radius:4px;margin:12px 0}"
        "svg{width:100%;height:auto;margin-top:15px;}"
    )
    out.write_text(
        f'<!doctype html><html lang="pl"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Diagnoza Badawcza · {title}</title><style>{css}</style><main><h1>Diagnoza Wektorów CSI · {title}</h1>"
        + "".join(f"<section><h2>{name}</h2>{body}</section>" for name, body in sections)
        + "</main></html>",
        encoding="utf-8",
    )
    print(out.resolve())

if __name__ == "__main__":
    main()