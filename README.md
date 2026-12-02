# Wi-Fi Sensing: wykrywanie ruchu i przekroczeń linii na trzech ESP32

System bezpieczeństwa oparty na **Channel State Information (CSI)** z sieci Wi-Fi. Trzy mikrokontrolery ESP32 (HOST, NODE_1, NODE_2) tworzą trójkąt i nawzajem „prześwietlają” przestrzeń między sobą. Człowiek, który porusza się w pobliżu łączy lub przecina linię między dwoma płytkami, zmienia propagację sygnału (odbicia, ugięcia, zacienienie). Zmiana ta jest widoczna w amplitudach poszczególnych podnośnych OFDM. Program na PC:

- wykrywa ruch na każdym z trzech boków trójkąta,
- rozpoznaje przekroczenie linii i śledzi, czy (jedna) osoba jest w środku trójkąta, czy poza nim,
- podnosi alarm, gdy ktoś wejdzie do strefy zakazanej,
- działa dalej, gdy jedna z płytek przestanie nadawać,
- w trybie sniffera zbiera żądania sondujące (*probe requests*) telefonów i laptopów i rozpoznaje urządzenia mimo losowych adresów MAC.

Żadne z urządzeń nie musi być noszone przez obserwowaną osobę (*device-free sensing* [1, 2]).

> Plik programu w repozytorium nazywa się obecnie `wifi_sense_v12.py`. Poniżej używamy nazwy `wifi_sense.py`: zmieńcie nazwę albo podstawcie właściwą.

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

Program wysyła `stop_sense` i `start_sniff`, więc działa wyłącznie sniffer. Probe requesty są parsowane bez zewnętrznych bibliotek (jak w `esp_sniffer_bez_scapy.py`):

- **Odcisk urządzenia:** SHA-256 z elementów 1 (Supported Rates), 45 (HT Capabilities) i 50 (Extended Rates) oraz z obecności elementów 191 / 255 (Wi-Fi 5 / 6). Te pola zależą od układu radiowego, a nie od losowego adresu MAC, dlatego odcisk przetrwa randomizację MAC [12, 13].
- **Przypisanie adresów:** adres MAC zostaje przypisany do pierwszego odcisku, z którym go widziano.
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

- 3 × ESP32 (klasyczny, `target = esp32`; płytki typu DevKitC / WROOM-32) z kablami USB.
- PC z Linuksem (testowane na Linux Mint) lub Windows. Do PC podłączony jest tylko HOST; węzły wystarczy zasilić z ładowarki USB.
- Ustawienie: płytki w trójkącie, najlepiej **3–5 m** od siebie, na wysokości tułowia (~1–1,2 m), z modułami zwróconymi tak samo. HOST trzymajcie z dala od laptopa (przedłużacz USB).

### 3.2 Firmware

**1. Zainstaluj ESP-IDF 5.5.2** (wersja zapisana w `firmware/dependencies.lock`).

Linux (Debian/Ubuntu/Mint):

```bash
sudo apt install git wget flex bison gperf python3 python3-pip python3-venv \
                 cmake ninja-build ccache libffi-dev libssl-dev dfu-util libusb-1.0-0
mkdir -p ~/esp && cd ~/esp
git clone -b v5.5.2 --recursive https://github.com/espressif/esp-idf.git
cd esp-idf && ./install.sh esp32
. ./export.sh            # w każdym nowym terminalu (albo alias get_idf)
sudo usermod -aG dialout $USER   # dostęp do /dev/ttyUSB*, potem wyloguj się
```

Windows: instalator *ESP-IDF Tools Installer* (wersja 5.5.2) ze strony Espressif, potem terminal „ESP-IDF 5.5 CMD/PowerShell”. Alternatywnie rozszerzenie ESP-IDF do VS Code.

Sterownik USB-UART: CP210x lub CH340, zależnie od płytki. Linux ma oba w jądrze.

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

**3. Zbuduj i wgraj**, osobno dla każdej roli (po zmianie `main_config.h`):

```bash
cd firmware
idf.py set-target esp32        # tylko za pierwszym razem
idf.py build
idf.py -p /dev/ttyUSB0 flash   # Windows: -p COM3
idf.py -p /dev/ttyUSB0 monitor # opcjonalnie, podgląd (wyjście: Ctrl+])
```

`sdkconfig.defaults` jest czytany tylko przy tworzeniu `sdkconfig`. Jeśli `sdkconfig` już istnieje, zmiany w defaults wprowadzicie przez `idf.py menuconfig` albo usuwając `sdkconfig` przed budowaniem. Uwaga: port może trzymać tylko jeden program; przed uruchomieniem analizy zamknijcie `idf.py monitor`.

### 3.3 Analiza (Python)

Wymagany **Python ≥ 3.10** (wymóg aktualnego matplotlib).

```bash
cd analysis
python3 -m venv venv
source venv/bin/activate         # Windows: venv\Scripts\activate
pip install -r requirements.txt  # numpy, pyserial, matplotlib (+ ich zależności)
```

Linux: matplotlib potrzebuje okienkowego backendu. Najprościej doinstalować Tk do Pythona systemowego: `sudo apt install python3-tk`. Na Windows Tk jest w instalatorze Pythona.

### 3.4 Uruchomienie

```bash
# 1. Tło: pusty, spokojny pokój, ~1–2 min (Ctrl+C kończy)
python wifi_sense.py live out/tlo_5.csv --start

# 2. Na żywo, z progami z tła (port domyślny /dev/ttyUSB0)
python wifi_sense.py live out/test_11.csv --start --background out/tlo_5.csv
python wifi_sense.py live COM3 out/test_11.csv --start --background out/tlo_5.csv --no-go inside

# 3. Odtwarzanie nagrania (bez ESP32), szybciej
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

**Nagranie CSI** (`*.csv`, jeden wiersz = jeden kierunek w jednej rundzie):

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

**Nagranie sniffera:** kolumny `uart_arrival_us`, `rssi`, `frame_hex` (surowa ramka 802.11, bez FCS).

---

## 5. Co sprawdziliśmy i odrzuciliśmy

Te wyniki warto opisać w pracy, bo uzasadniają wybory projektowe. Liczby pochodzą z nagrań w `analysis/out/`.

- **Filtry dolnoprzepustowe i wygładzanie** (po czasie, po podnośnych, filtr Hampela). Przy tym samym poziomie fałszywych alarmów żaden nie poprawił wykrywania; uśrednianie podnośnych pogorszyło je (84 % → 74 %). Szum to kwantyzacja `int8`, rozłożona na całe pasmo. Ruch człowieka przy 2,4 GHz daje zmiany do ~16 Hz, czyli tyle, ile wynosi częstotliwość Nyquista przy ~20 pakietach/s.
- **Usuwanie „zaszumionych” podnośnych.** Szum był równomierny na wszystkich podnośnych (zysk 1,39 → 1,43, w granicach szumu).
- **Ręczne skalowanie CSI** (`manu_scale`, `shift`). Szum pakietowy wzrósł ok. 4× (z 1,7–3 % do 3,4–14 %), więc zostajemy przy skalowaniu automatycznym.
- **Wykrywanie obecności stojącej osoby** (stała referencja pustego pokoju + suma CUSUM [8]). Działało w kontrolowanych warunkach. Wolny dryf otoczenia i osoby w pobliżu (poza strefą) dawały jednak zmiany tego samego rzędu co człowiek w środku trójkąta (5–13 % amplitudy), więc system nie umiał „wygasić” alarmu. Zastąpiliśmy to zliczaniem przekroczeń linii, które w nagraniu bez wejścia do strefy (`test_10`) nie dało ani jednego fałszywego przekroczenia.
- **Fingerprinting stref** (klasyfikacja położenia uczona na nagraniach [2]) został uznany za zbyt pracochłonny: wymaga kalibracji dla każdej strefy i jest wrażliwy na dryf w kolejnych dniach.

---

## 6. Ograniczenia

- **Jedna osoba.** Śledzenie przekroczeń zakłada jedną osobę w obszarze.
- **Błąd się utrwala.** Pominięte lub dodatkowe przekroczenie zostawia zły stan do czasu ręcznej korekty (`i` / `o`).
- **Strony linii.** Linie oddzielają tylko „w środku trójkąta” od „za daną linią”. Na zewnątrz trójkąta da się obejść płytkę bez przecinania czegokolwiek.
- **Wybór boku.** Przy rozstawie 2 m osoba wpływa na wszystkie trzy łącza naraz, więc wybór przekroczonej linii bywa niepewny. Większy rozstaw pomaga.
- **Utrata HOST-a.** Bez HOST-a (płytki podłączonej do PC) nie przychodzą żadne dane.
- **Dokładność niezweryfikowana.** Skuteczność wykrywania przekroczeń nie była jeszcze mierzona na nagraniu z pełną listą przekroczeń (każda linia ~10 razy, z notowanymi czasami).
- **Prywatność.** Adresy MAC i odciski urządzeń to w UE dane osobowe (RODO). Nagrania sniffera zbierajcie tylko w ramach własnych testów, a przed publikacją usuwajcie adresy MAC.

---

## 7. Licencje wykorzystanych bibliotek i narzędzi

Wszystkie zależności mają licencje liberalne (permisywne), więc kod projektu może mieć dowolną licencję zgodną z nimi, np. MIT. Wybierzcie ją i dodajcie plik `LICENSE`, bo bez niego domyślnie „wszelkie prawa zastrzeżone”.

Usunięcie **scapy** (GPL-2.0) z parsera sniffera sprawia, że w programie nie ma żadnej zależności na licencji GPL.

### 7.1 Firmware (wkompilowane w program ESP32)

| Składnik | Licencja |
|---|---|
| ESP-IDF 5.5.2 (Espressif) | Apache-2.0 |
| Biblioteki binarne Wi-Fi / PHY / coexistence (esp32-wifi-lib, esp-phy-lib, esp-coex-lib) | Apache-2.0 (forma „Object”) |
| FreeRTOS (kernel w ESP-IDF) | MIT |
| lwIP (stos TCP/IP) | BSD-3-Clause |
| wpa_supplicant (WPA2 w trybie AP/STA) | BSD-3-Clause |
| Mbed TLS (kryptografia Wi-Fi) | Apache-2.0 |
| Newlib (biblioteka C) | licencje typu BSD (zbiór, patrz `COPYING.NEWLIB`) |

Pełna lista: [ESP-IDF, *Copyrights and Licenses*](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/COPYRIGHT.html).

### 7.2 Narzędzia do budowania (nie trafiają do programu)

| Narzędzie | Licencja |
|---|---|
| esptool.py (wgrywanie) | GPL-2.0-or-later |
| Toolchain Xtensa (GCC) | GPL-3.0-or-later; `libgcc` z *GCC Runtime Library Exception* (można linkować z kodem na dowolnej licencji) |
| CMake | BSD-3-Clause |
| Ninja | Apache-2.0 |

### 7.3 Python (analiza)

| Pakiet | Do czego | Licencja |
|---|---|---|
| CPython ≥ 3.10 (w tym biblioteka standardowa: `csv`, `hashlib`, `zlib`, `threading`…) | interpreter | PSF-2.0 (moduł `zlib`: licencja zlib; `hashlib`: OpenSSL, Apache-2.0) |
| numpy | obliczenia | BSD-3-Clause |
| matplotlib | wykresy, okno | Matplotlib License (oparta na PSF, zgodna z BSD); dołączone fonty DejaVu: Bitstream Vera License |
| pyserial | port szeregowy | BSD-3-Clause |
| contourpy *(zależność matplotlib)* | | BSD-3-Clause |
| cycler *(zależność matplotlib)* | | BSD-3-Clause |
| fonttools *(zależność matplotlib)* | | MIT |
| kiwisolver *(zależność matplotlib)* | | BSD-3-Clause |
| packaging *(zależność matplotlib)* | | Apache-2.0 OR BSD-2-Clause |
| pillow *(zależność matplotlib)* | | MIT-CMU |
| pyparsing *(zależność matplotlib)* | | MIT |
| python-dateutil *(zależność matplotlib)* | | Apache-2.0 / BSD-3-Clause (podwójna) |
| six *(zależność python-dateutil)* | | MIT |
| Tcl/Tk *(backend okna TkAgg na Linuksie)* | | licencja Tcl/Tk (typu BSD) |

Licencje faktycznie zainstalowanych wersji można sprawdzić tak:

```bash
pip install pip-licenses && pip-licenses --from=mixed
```

---

## 8. Literatura

Prace, na których opiera się podejście (podstawy i prace pokrewne):

**Wi-Fi sensing i CSI**

1. M. Youssef, M. Mah, A. Agrawala, „Challenges: Device-free passive localization for wireless environments”, *ACM MobiCom*, 2007. Koncepcja wykrywania ludzi bez noszonego urządzenia.
2. Y. Ma, G. Zhou, S. Wang, „WiFi Sensing with Channel State Information: A Survey”, *ACM Computing Surveys*, 52(3), 2019. Przegląd metod CSI, w tym fingerprintingu.
3. A. E. Kosba, A. Saeed, M. Youssef, „RASID: A Robust WLAN Device-free Passive Motion Detection System”, *IEEE PerCom*, 2012 (arXiv:1105.6084). Wykrywanie ruchu jako anomalii względem statystyk pustego pomieszczenia, z aktualizacją profilu.
4. J. Wilson, N. Patwari, „Radio Tomographic Imaging with Wireless Networks”, *IEEE Transactions on Mobile Computing*, 9(5), 2010. Wykrywanie ludzi przez zmiany na poszczególnych łączach sieci węzłów.
5. D. Zhang, H. Wang, D. Wu, „Toward Centimeter-Scale Human Activity Sensing with Wi-Fi Signals”, *IEEE Computer*, 50(1), 48–57, 2017. Model stref Fresnela: dlaczego przecięcie linii łącza daje najsilniejszy efekt.
6. H. Wang, D. Zhang, J. Ma, Y. Wang, Y. Wang, D. Wu, T. Gu, B. Xie, „Human Respiration Detection with Commodity WiFi Devices: Do User Location and Body Orientation Matter?”, *ACM UbiComp*, 2016.
7. Y. Wang, J. Liu, Y. Chen, M. Gruteser, J. Yang, H. Liu, „E-eyes: Device-free Location-oriented Activity Identification Using Fine-grained WiFi Signatures”, *ACM MobiCom*, 2014. Profile amplitud CSI do rozpoznawania aktywności i miejsca.
14. W. Wang, A. X. Liu, M. Shahzad, K. Ling, S. Lu, „Understanding and Modeling of WiFi Signal Based Human Activity Recognition” (CARM), *ACM MobiCom*, 2015. Związek prędkości ruchu z częstotliwością zmian CSI (uzasadnienie, dlaczego filtr dolnoprzepustowy usuwa ruch).
15. D. Halperin, W. Hu, A. Sheth, D. Wetherall, „Tool Release: Gathering 802.11n Traces with Channel State Information”, *ACM SIGCOMM Computer Communication Review*, 41(1), 2011. Pierwsze ogólnodostępne narzędzie do CSI (Intel 5300).
16. S. M. Hernandez, E. Bulut, „Lightweight and Standalone IoT Based WiFi Sensing for Active Repositioning and Mobility”, *IEEE WoWMoM*, 2020. ESP32 jako tani odbiornik CSI (ESP32-CSI-Tool).

**Filtracja i statystyka**

8. E. S. Page, „Continuous Inspection Schemes”, *Biometrika*, 41(1/2), 1954. Suma CUSUM (wypróbowana do wykrywania obecności).
9. N. J. Gordon, D. J. Salmond, A. F. M. Smith, „Novel approach to nonlinear/non-Gaussian Bayesian state estimation”, *IEE Proceedings F*, 140(2), 1993. Filtr cząsteczkowy (*bootstrap filter*).
10. M. S. Arulampalam, S. Maskell, N. Gordon, T. Clapp, „A Tutorial on Particle Filters for Online Nonlinear/Non-Gaussian Bayesian Tracking”, *IEEE Transactions on Signal Processing*, 50(2), 2002.
11. P. J. Rousseeuw, C. Croux, „Alternatives to the Median Absolute Deviation”, *Journal of the American Statistical Association*, 88(424), 1993. MAD i stała 1,4826.

**Probe requesty i randomizacja MAC**

12. M. Vanhoef, C. Matte, M. Cunche, L. S. Cardoso, F. Piessens, „Why MAC Address Randomization is not Enough: An Analysis of Wi-Fi Network Discovery Mechanisms”, *ACM AsiaCCS*, 2016. Odciski z elementów informacyjnych probe requestów.
13. J. Martin, T. Mayberry, C. Donahue, L. Foppe, L. Brown, C. Riggins, E. C. Rye, D. Brown, „A Study of MAC Address Randomization in Mobile Devices and When it Fails”, *Proceedings on Privacy Enhancing Technologies (PoPETs)*, 2017(4).
