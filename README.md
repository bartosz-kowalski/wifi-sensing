# Wi-Fi Sensing: wykrywanie ruchu i przekroczeń linii na trzech ESP32

System bezpieczeństwa oparty na **Channel State Information (CSI)** z sieci Wi-Fi. Trzy mikrokontrolery ESP32 (HOST, NODE_1, NODE_2) tworzą trójkąt i nawzajem „prześwietlają” przestrzeń między sobą. Człowiek, który porusza się w pobliżu łączy lub przecina linię między dwoma płytkami, zmienia propagację sygnału (odbicia, ugięcia, zacienienie). Zmiana ta jest widoczna w amplitudach poszczególnych podnośnych OFDM. Program na PC:

- wykrywa ruch na każdym z trzech boków trójkąta,
- rozpoznaje przekroczenie linii i śledzi, czy (jedna) osoba jest w środku trójkąta, czy poza nim,
- podnosi alarm, gdy ktoś wejdzie do strefy zakazanej,
- działa dalej, gdy jedna z płytek przestanie nadawać,
- w trybie sniffera zbiera żądania sondujące (*probe requests*) telefonów i laptopów i rozpoznaje urządzenia mimo losowych adresów MAC.

Żadne z urządzeń nie musi być noszone przez obserwowaną osobę (*device-free sensing* [1, 2]).

---

## Spis treści

1. [Jak to działa](#1-jak-to-działa)
2. [Struktura repozytorium](#2-struktura-repozytorium)
3. [Instalacja i uruchomienie](#3-instalacja-i-uruchomienie)
4. [Format danych](#4-format-danych)
5. [Co sprawdziliśmy i odrzuciliśmy](#5-co-sprawdziliśmy-i-odrzuciliśmy)
6. [Ograniczenia](#6-ograniczenia)
7. [Licencje wykorzystanych bibliotek i narzędzi](#7-licencje-wykorzystanych-bibliotek-i-narzędzi)
8. [Literatura](#8-literatura)

---

## 1. Jak to działa

```
                 NODE_1 ─────────────── NODE_2
                    \                    /
                     \    trójkąt       /        6 kierunków:
                      \  (strefa)      /         HOST→NODE_1, NODE_1→HOST,
                       \              /          HOST→NODE_2, NODE_2→HOST,
                        \            /           NODE_1→NODE_2, NODE_2→NODE_1
                         \          /
                           HOST ──── USB/UART ──► PC: wifi_sense.py
```

### 1.1 Firmware (ESP-IDF, jeden kod dla trzech płytek)

Jeden projekt (`firmware/`) budowany w trzech wariantach. Rolę wybierają makra w `firmware/main/main_config.h`:

| Komponent | Rola |
|---|---|
| `host` | Punkt dostępowy Wi-Fi (kanał `NET_CHANNEL`, stałe adresy IP węzłów, DHCP dla innych urządzeń), zaczyna każdą rundę pomiarową. |
| `node` | Stacja, łączy się z HOST-em do skutku; nadaje w swoim slocie. |
| `sense` | Pomiar CSI i nadawanie ESP-NOW według harmonogramu. |
| `report` | Wypisuje CSI wszystkich 6 kierunków (i probe requesty) na UART; przyjmuje komendy. |
| `sniff` | Tryb *promiscuous*: przechwytuje ramki zarządzające *probe request*. |

**Harmonogram.** HOST co `3 × SENSE_SLOT_MS` rozpoczyna rundę rozgłoszeniem ESP-NOW. NODE_1 nadaje po jednym slocie, NODE_2 po dwóch. Każde rozgłoszenie słyszą obie pozostałe płytki, więc jedna runda daje CSI wszystkich sześciu kierunków. Ramki idą w trybie HT20 MCS0 (`esp_now_set_peer_rate_config`). Każdy pakiet (246 B, poniżej limitu ESP-NOW 250 B) zawiera CSI zmierzone przez nadawcę w dwóch poprzednich rozgłoszeniach. HOST zbiera w ten sposób wszystkie 6 ścieżek i wypisuje je przez USB.

**CSI.** Pole LLTF ma 64 podnośne. Używamy 51 z nich (−26…−1, +2…+26). Podnośna +1 leży w pierwszym, nieważnym słowie bufora ESP32 i zawsze dawała stałą wartość `17,0`. Wartości to pary `int8` (część urojona, część rzeczywista).

**Czas.** Każdy rekord ma znacznik czasu w zegarze HOST-a. Przesunięcie zegarów węzłów jest szacowane filtrem maksimum (okno 32 próbek), a opóźnienie wywołania callbacku filtrem minimum na sprzętowym znaczniku `rx_ctrl.timestamp`.

**Rekordy.** Duplikaty tego samego kierunku z tej samej rundy są odrzucane.

**UART.** Konsola działa z prędkością 921600 bd (`sdkconfig.defaults`; ustawienie dostępne tylko przy *Custom UART*). Komendy:

| Komenda | Działanie |
|---|---|
| `start_sense` / `start` | uruchamia rundy pomiarowe |
| `stop_sense` / `stop` | zatrzymuje rundy pomiarowe |
| `start_sniff` / `stop_sniff` | włącza / wyłącza przechwytywanie probe requestów |
| `status` | stan pracy, numer rundy, czas, liczniki gubionych linii i probe requestów |
| `help` | lista komend |

### 1.2 Analiza: `analysis/wifi_sense.py` (jeden program: zapis + filtr + wizualizacja)

Wątek w tle czyta port szeregowy i zapisuje surowe dane do CSV. Główna pętla co **200 ms**:

1. **Amplituda i kształt.** `|H| = √(re² + im²)` dla 51 podnośnych, podzielona przez średnią pakietu. To normalizuje wzmocnienie AGC odbiornika, więc liczy się kształt widma, a nie poziom.
2. **Wynik zmiany.** Mediana (po pakietach z ostatniej sekundy) średniej różnicy `|kształt − referencja|`. **Referencja jest krocząca**: to mediana z 4 s danych kończących się 0,5 s przed oknem. Trwała zmiana (przesunięte krzesło, laptop) po kilku sekundach przestaje się liczyć, a ruch nie.
3. **Łączenie kierunków.** Oba kierunki jednego boku (A→B i B→A) różnią się sprzętowo, ale zmiana wywołana przez człowieka jest w nich niemal taka sama: korelacja ≈ 0,9 w naszych pomiarach. Zmiany obu kierunków z tej samej rundy (pakiety najwyżej 50 ms od siebie) są uśredniane per podnośna. Niezależny szum kwantyzacji częściowo się znosi, co dało o 5–17 % większy kontrast.
4. **Progi z tła.** Ze spokojnego nagrania (`--background`) albo z pierwszych `--baseline` sekund liczone są wyniki dokładnie tą samą metodą. Próg boku to `margin × max(q99,5 %, mediana + 6·1,4826·MAD)`. MAD przeskalowane przez 1,4826 to odporny estymator odchylenia standardowego [11]. Pomysł progowania anomalii względem statystyk pustego pomieszczenia jest zbliżony do systemu RASID [3].
5. **Filtr cząsteczkowy.** Dla każdego boku działa filtr o trzech stanach (spokój / zakłócenie / ruch), z 512 cząstkami i macierzą przejść [9, 10]. Daje on P(ruch). Histereza: ruch włącza się powyżej 0,55, a wyłącza dopiero poniżej 0,30.
6. **Przekroczenia linii (zakładamy jedną osobę).** Przekroczenie to krótka chwila, w której wygładzony wynik jednego boku jest ≥ 1,5 × jego progu i ≥ 1,5 × drugiego najsilniejszego boku. Gdy żaden bok nie wygrywa wyraźnie, nic nie jest liczone. Martwe czasy wynoszą 2 s dla tej samej linii i 0,6 s dla dowolnej. Każde przekroczenie przełącza stan *w środku ↔ na zewnątrz*. Linie działają jak radiowe „bramki” (*tripwire*): ludzkie ciało w strefie Fresnela łącza zmienia sygnał najsilniej [5, 6], co wykorzystuje też tomografia radiowa oparta na łączach [4].
7. **Strefy zakazane** (`--no-go inside,0,1,2`) uruchamiają alarm, gdy osoba w nie wejdzie. Klawisze `i` / `o` w oknie poprawiają ręcznie stan (*w środku* / *na zewnątrz*).
8. **Utrata płytki.** Kierunek bez pakietów przez 3 s uznawany jest za utracony.
   - Bok bez obu kierunków jest wyłączany, a jego filtr startuje od nowa po powrocie.
   - Bok z jednym kierunkiem działa na nim samym.
   - Mapa ciepła przełącza się na działający kierunek.
   - Płytka, która dołączy później, dostaje progi ze swoich pierwszych `--baseline` sekund.
9. **Diagnostyka jakości.** Co 10 s w konsoli pojawiają się:
   - liczba pakietów/s,
   - poziom sygnału,
   - wartość szczytowa (blisko 127 = nasycenie `int8`),
   - **szum pakietowy**: różnica kolejnych pakietów / √2.

   Dobre dane mają ok. 2–3 %. Powyżej 5 % pojawia się ostrzeżenie.

**Okno programu** ma po lewej stronie wykresy:
- zmiana na każdym boku (oba kierunki i wynik połączony),
- P(ruch),
- wykres przekroczeń,
- mapa ciepła podnośnych.

Po prawej stronie jest **mapa stref**:
- ułożenie: HOST na dole, NODE_1 po lewej, NODE_2 po prawej,
- ruch na linii (kolor boku) i świeże przekroczenia (pogrubienie z poświatą),
- położenie osoby, strefy zakazane i alarm,
- utracone płytki,
- lista ostatnich przekroczeń.

### 1.3 Sniffer (`--sniff`)

Program wysyła `stop_sense` i `start_sniff`, więc działa wyłącznie sniffer. Probe requesty są parsowane bez zewnętrznych bibliotek:

- **Fingerprint urządzenia:** SHA-256 z elementów 1 (Supported Rates), 45 (HT Capabilities) i 50 (Extended Rates) oraz z obecności elementów 191 / 255 (Wi-Fi 5 / 6). Te pola zależą od układu radiowego, a nie od losowego adresu MAC, dlatego odcisk przetrwa randomizację MAC [12, 13].
- **Przypisanie adresów:** adres MAC zostaje przypisany do pierwszego fingerprinta, z którym go widziano.
- **Znane urządzenia:** nazwy podaje słownik `KNOWN_DEVICES`.
- **Log:** to samo urządzenie szukające tej samej sieci pojawia się najwyżej raz na 3 s.

Okno pokazuje RSSI każdego urządzenia w czasie, tabelę urządzeń (ID, RSSI, ostatnio widziane, liczba probe requestów, liczba adresów MAC, szukane sieci) oraz log.

---

## 2. Struktura repozytorium

```
Wifi-sensing/
├── firmware/                 projekt ESP-IDF (jeden kod, 3 role)
│   ├── main/
│   │   ├── main.c            start, komendy UART
│   │   ├── main_config.h     WYBÓR ROLI, sieć, slot, sniffer
│   │   └── idf_component.yml
│   ├── components/
│   │   ├── host/  node/  sense/  report/  sniff/
│   ├── sdkconfig.defaults    CSI włączone, UART 921600, FreeRTOS 1 kHz
│   └── CMakeLists.txt
├── analysis/
│   ├── wifi_sense.py         zapis + analiza + wizualizacja + sniffer
│   ├── requirements.txt
│   └── out/                  nagrania (tlo_*.csv = tło, test_*.csv = próby)
└── unused/                   wcześniejsze skrypty (archiwum, nieużywane)
```

---

## 3. Instalacja i uruchomienie

### 3.1 Sprzęt

- 3 × ESP32 (`target = esp32`; płytki typu DevKitC) z kablami USB.
- PC z Linuksem (testowane na Linux Mint) lub Windows. Do PC podłączony jest tylko HOST; węzły wystarczy zasilić z ładowarki USB.
- Ustawienie: płytki w trójkącie, najlepiej **3–5 m** od siebie, na wysokości tułowia (~1–1,2 m), z modułami zwróconymi ku sobie. HOST należy umieścić z dala od laptopa.

### 3.2 Firmware

**1. Zainstaluj ESP-IDF 6.11**.

Konieczny jest sterownik USB-UART: CP210x lub CH340.

**2. Wybierz rolę płytki** w `firmware/main/main_config.h`:

| Płytka | `HOST_ENABLE` | `NODE_ENABLE` | `NODE_ID` | `REPORT_ENABLE` | `SNIFF_ENABLE` |
|---|---|---|---|---|---|
| HOST (do PC) | 1 | 0 | – | 1 | 1 (jeśli używacie `--sniff`) |
| NODE_1 | 0 | 1 | 1 | 0 | 0 |
| NODE_2 | 0 | 1 | 2 | 0 | 0 |

Pozostałe ustawienia:
- `NET_CHANNEL`: kanał Wi-Fi, ten sam dla wszystkich płytek. Wybierzcie najmniej zatłoczony.
- `SENSE_SLOT_MS`: odstęp między nadawaniem w rundzie; krótszy daje więcej pakietów/s.
- `SENSE_AUTOSTART`: 0 = rundy czekają na komendę `start`.

**3. Zbuduj i wgraj**, osobno dla każdej roli:

### 3.3 Analiza (Python)

Wymagany **Python ≥ 3.10**.

### 3.4 Uruchomienie

```bash
# 1. Tło: pusty, spokojny pokój, ~1–2 min (Ctrl+C konczy jako keyboard interrupt)
python wifi_sense.py live out/tlo_5.csv --start

# 2. Na żywo, z progami z tła (port domyślny /dev/ttyUSB0)
python wifi_sense.py live out/test_11.csv --start --background out/tlo_5.csv
python wifi_sense.py live COM3 out/test_11.csv --start --background out/tlo_5.csv --no-go inside

# 3. Odtwarzanie nagrania (bez ESP32)
python wifi_sense.py replay out/test_11.csv --background out/tlo_5.csv --speed 4

# 4. Tylko sniffer (probe requesty)
python wifi_sense.py live out/sonda_1.csv --sniff
python wifi_sense.py replay out/sonda_1.csv
```

Bez `--background` progi powstają z pierwszych `--baseline` (domyślnie 20) sekund nagrania. Pokój musi być wtedy pusty i spokojny. Tło musi pochodzić z tego samego ustawienia płytek.

| Opcja | Domyślnie | Znaczenie |
|---|---|---|
| `--background PLIK` | – | nagranie spokojnego pokoju: daje progi |
| `--baseline S` | 20 | bez `--background`: tyle sekund danych na progi |
| `--reference S` | 4 | długość kroczącej referencji |
| `--margin X` | 1,5 | próg = poziom szumu tła × margin |
| `--directions` | `combined` | `separate` = każdy kierunek osobno (stara metoda) |
| `--no-go` | `inside` | strefy alarmowe: `inside` i/lub `0`, `1`, `2` (obszar za daną linią) |
| `--start-inside` | – | osoba zaczyna w środku trójkąta |
| `--window S` | 30 | ile sekund widać na wykresach |
| `--no-map` | – | same wykresy, bez mapy stref |
| `--heatmap tx,rx` | `1,2` | kierunek na mapie ciepła |
| `--min-rssi dBm` | −65 | sniffer: słabsze probe requesty są pomijane |
| `--sniff-window S` | 120 | sniffer: zakres wykresu RSSI |
| `--speed X` | 1 | replay: prędkość odtwarzania |
| `--baud` | 921600 | prędkość portu (musi zgadzać się z firmware) |

Klawisze w oknie: `i` = osoba jest teraz w środku, `o` = na zewnątrz.

---

## 4. Format danych

**Nagranie CSI** (`*.csv`):

| Kolumna | Znaczenie |
|---|---|
| `type` | `CSI_DATA` |
| `round` | numer rundy |
| `time_us` | czas zegara HOST-a [µs] |
| `tx`, `rx` | nadawca / odbiorca: 0 = HOST, 1 = NODE_1, 2 = NODE_2 |
| `rssi`, `noise_floor` | [dBm] |
| `dropped` | linie zgubione na ESP32 (licznik narastający) |
| `len` | liczba wartości w `data` (102) |
| `data` | 102 liczby = 51 podnośnych × (urojona, rzeczywista), `int8` |
| `uart_arrival_us` | czas przyjścia na PC [µs od startu nagrania] |

Kolejność podnośnych w `data`: −26…−1, +2…+26.

**Nagranie sniffera:** kolumny `uart_arrival_us`, `rssi`, `frame_hex`.

---

## 5. Licencje wykorzystanych bibliotek i narzędzi

### 5.1 Firmware

| Składnik | Licencja |
|---|---|
| Biblioteki esp32-wifi-lib, esp-phy-lib, esp-coex-lib | Apache-2.0 |
| FreeRTOS | MIT |
| lwIP | BSD-3-Clause |

Pełna lista: [ESP-IDF, *Copyrights and Licenses*](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/COPYRIGHT.html).


### 5.2 Python 

| Pakiet | Do czego | Licencja |
|---|---|---|
| CPython ≥ 3.10 (biblioteki standardowe) | interpreter | PSF-2.0, OpenSSL, Apache-2.0 |
| numpy | obliczenia | BSD-3-Clause |
| matplotlib | wykresy, okno | Matplotlib License (PSF)|
| pyserial | port szeregowy | BSD-3-Clause |

---

## 6. Literatura
Tonini, E. (2024) “Statistical Analysis to Support CSI-Based Sensing Methods,” arXiv [cs.NI] [Preprint]. Available at: http://arxiv.org/abs/2411.03203
Yang, Z. et al. (2022) “Hands-on Wireless Sensing with Wi-Fi: A Tutorial,” arXiv [eess.SP] [Preprint]. Available at: http://arxiv.org/abs/2206.09532
