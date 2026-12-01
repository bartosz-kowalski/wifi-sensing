"""Filtr jednego boku trójkąta. Jedna aktualizacja odpowiada oknu 200 ms."""
import numpy as np


class FiltrBoku:
    PROG = 0.55
    # Wiersz: poprzedni stan. Kolumna: spokój, zakłócenie, ruch.
    PRZEJSCIA = np.array([[.94, .04, .02], [.72, .24, .04], [.25, .05, .70]])

    def __init__(self, seed=0, liczba=512):
        self.rng = np.random.default_rng(seed)
        self.liczba = liczba
        self.reset()

    def reset(self):
        # Liczebności cząstek w trzech stanach zamiast tablicy ich etykiet.
        self.czastki = np.array([self.liczba, 0, 0])

    def krok(self, a, b):
        """a, b: score / próg danego kierunku. Brak próbki: None lub NaN."""
        prior = (self.czastki / self.liczba) @ self.PRZEJSCIA
        komplet = all(x is not None and np.isfinite(x) for x in (a, b))
        if komplet:
            # Miękka ocena przekroczenia progu. Ograniczenie wpływu
            # amplitudy chroni przed dominacją jednego skrajnego piku.
            x, y = 1 / (1 + np.exp(-np.clip(10 * (np.array([a, b]) - 1), -8, 8)))
            wagi = np.array([(1-x)*(1-y), (x*(1-y)+(1-x)*y)/2, x*y])
            posterior = prior * wagi
            posterior /= posterior.sum()
        else:
            posterior = prior
        self.czastki = self.rng.multinomial(self.liczba, posterior)
        return float(posterior[2]) if komplet else None
