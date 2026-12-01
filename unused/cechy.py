"""Kalibracja na pustym pokoju i statystyki procesów CSI w oknie 4 s."""
import numpy as np
from dane import OKNO
from lacza import NAMES


class BrakDanych(ValueError):
    pass


def calibrate(rows):
    params = []
    links = sorted({i for _, i, _ in rows})
    if links not in ([0, 1], list(range(6))):
        raise ValueError("Tło musi obejmować dwa dawne łącza lub sześć nowych kierunków.")
    for link in links:
        values = [amp for _, i, amp in rows if i == link]
        if len(values) < 80:
            raise ValueError(f"Za mało danych kalibracyjnych z łącza {NAMES[link]}")
        a = np.stack(values)
        mask = a.any(axis=0)
        if not mask.any():
            raise ValueError("Zerowe CSI w kalibracji")
        a = a[:, mask]
        a /= np.maximum(a.mean(axis=1, keepdims=True), 1e-12)
        lo, hi = np.percentile(a, [0.1, 99.9])
        if hi <= lo:
            raise ValueError("Stały profil kalibracji")
        norm = np.clip((a-lo)/(hi-lo), 0, 1)
        tail = np.quantile(np.abs(np.diff(norm, axis=0)), 0.997)
        params.append((mask, lo, hi, np.median(np.rint(norm*511), axis=0), tail))
    return params


def features(rows, start, params):
    out, energies, distances = [], [], []
    min_samples, min_bins = (28, 16) if len(params) == 6 else (60, 30)
    for link, (mask, lo, hi, ref, tail) in enumerate(params):
        samples = [(t, a) for t, i, a in rows if i == link and start <= t < start+OKNO
                   and len(a) == len(mask)]
        if len(samples) < min_samples:
            raise BrakDanych(f"{NAMES[link]}: {len(samples)}/{min_samples} próbek")
        times, amp = zip(*samples)
        bins = (np.array(times)-start)//100_000
        if len(np.unique(bins)) < min_bins:
            raise BrakDanych(f"{NAMES[link]}: pokrycie poniżej {min_bins} z 40 przedziałów")
        a = np.stack(amp)[:, mask]
        a /= np.maximum(a.mean(axis=1, keepdims=True), 1e-12)
        a = np.clip((a-lo)/(hi-lo), 0, 1)
        whd = np.abs(np.rint(a*511)-ref).mean(axis=1)/511
        # Pomijamy przyrosty rozdzielone długą luką.
        near = np.diff(times) <= 135_000
        if not near.any():
            raise BrakDanych(f"{NAMES[link]}: brak bliskich próbek")
        delta = np.diff(a, axis=0)[near]
        mad = np.median(np.abs(delta-np.median(delta)))
        sd = delta.std()
        kurt = np.mean(((delta-delta.mean())/sd)**4)-3 if sd > 1e-9 else 0
        left, right = a[:-1, a.shape[1]//2][near], a[1:, a.shape[1]//2][near]
        rho = np.corrcoef(left, right)[0,1] if min(left.std(), right.std()) > 1e-9 else 0
        out.extend([np.median(whd), np.subtract(*np.percentile(whd, [75, 25])), np.percentile(whd,90), mad,
                    np.mean(np.abs(delta)>tail), np.clip(kurt,-3,50), rho])
        distances.append(np.median(whd))
        ids = bins[1:][near]
        counts = np.bincount(ids, minlength=40)
        energy = np.bincount(ids, weights=(delta**2).mean(axis=1), minlength=40)
        energies.append(np.divide(energy, counts, out=np.full(40,np.nan), where=counts>0))
    for i, j in ((0, 1), (2, 3), (4, 5))[:len(params)//2]:
        x, y = energies[i], energies[j]
        valid = np.isfinite(x) & np.isfinite(y)
        corr = 0
        if valid.sum() >= 3 and min(x[valid].std(), y[valid].std()) > 1e-12:
            corr = np.corrcoef(x[valid], y[valid])[0, 1]
        out.extend([distances[i]+distances[j], abs(distances[i]-distances[j]), corr])
    return np.array(out)
