# Wi-Fi CSI – sześć kierunków z jednego UART

HOST (rola 0) jest podłączony do PC i ma REPORT_ENABLE=1. NODE_1 i NODE_2 pracują po ESP-NOW i mogą mieć REPORT_ENABLE=0. Firmware używa SENSE_SLOT_MS=20 (ta sama wartość jest w lacza.py jako SLOT_US). Punkt 4 z rysunku użytkownika to HOST.

    python -m pip install -r requirements.txt
    python rejestrator_espnow.py COM3 tlo_6.csv --start
    python rejestrator_espnow.py COM3 drzwi_6.csv --start

Zakończ każde nagranie przez Ctrl+C. Zbierz 1–2 min spokojnego tła i oddzielną próbę wejścia, wyjścia i zawrócenia. Sprawdź sześć liczników rejestratora. Użyj nowych nazw plików. 

    python bramka.py tlo_6.csv drzwi_6.csv --start 0 --wynik proba6
    python raport_sesji.py drzwi_6.csv --tlo tlo_6.csv --bramka proba6

Podgląd na żywo (drugi terminal, w trakcie nagrywania; port szeregowy może mieć otwarty tylko rejestrator):

    python podglad.py drzwi_6.csv
    python podglad.py drzwi_6.csv --tlo tlo_6.csv --sciezka 1,2

Bez --tlo pierwsze 4 s nagrania są tłem – wtedy pokój powinien być pusty i spokojny. Tło z --tlo musi pochodzić z tego samego ustawienia płytek.

Format danych CSI: kolumna data ma 102 liczby = 51 podnośnych (-26..-1, +2..+26) jako pary (urojona, rzeczywista). dane.py zamienia je na 51 amplitud i pomija 3 pierwsze rundy po starcie HOST-a (niepewne znaczniki czasu).

W drzwi_6_analiza.html znajdziesz jakość każdego kierunku oraz sześć przebiegów CSI względem tła. Braki są widoczne jako przerwy. Zestaw przebiegi z czasami fizycznych przejść. Zapis RUCH_PRZY_PROGU sygnalizuje epizod widoczny między nodami bez ustalonego kierunku i nie zmienia licznika. V2 kalibruje każdy kierunek osobno. Po stronie 1 i 2 wystarczy aktywność jednego z dwóch kierunków danej pary HOST–node. Kolejność pobudzeń tych dwóch stron decyduje o wejściu lub wyjściu. Para NODE_1–NODE_2 dodaje informację o ruchu przy progu. Bramka wymaga jakości przynajmniej jednego kierunku dla każdej strony, żeby zachować sekwencję.

Dla V1 użyj nowego trening.csv w formacie plik,z1,z2 z nagraniami sześciu kierunków. V1 ma po 7 cech na kierunek i 9 cech wspólnych (51 łącznie). Każdy kierunek potrzebuje co najmniej 28 pomiarów i pokrycia 16 przedziałów po 100 ms w oknie 4 s. To wymagania startowe dla sześciu kierunków. Dołącz opcję --trening trening.csv do bramka.py lub raport_sesji.py. Kalibracja i nagrania z dawnej wersji działają w trybie dwóch kierunków. Tryb wybiera lista kierunków w tle. Dla analizy sześciu kierunków nagraj od nowa tło i próbę.

POMIARY.md opisuje organizację doświadczenia. W poleceniach z tego pliku używaj --start dla rejestratora oraz --tlo dla rozszerzonego raportu.

Raport stawia na pierwszym miejscu amplitudy. Mapa podnośnych wykorzystuje mediany z przedziałów 200 ms. Z opcją --tlo kolory pokazują zmiany ze znakiem znormalizowanej amplitudy względem kalibracji, a wykres porównawczy pokazuje odchylenie względem progu każdego łącza (1 = próg). Pod mapą jest surowa mediana amplitudy. Gdy podasz --bramka, pionowe linie oznaczają chwile potwierdzenia z dziennika. Liczbę pakietów i luki znajdziesz w rozwijanej diagnostyce.

## All in one: wifi_sense.py (English)

Records from the HOST, runs the particle filter (from filtr_czasteczkowy.py) and shows everything live in one window:

    python wifi_sense.py live recording.csv --start                 # port /dev/ttyUSB0
    python wifi_sense.py live COM3 recording.csv --start --sniff    # other port
    python wifi_sense.py replay recording.csv --speed 4

The recording uses the same CSV format as rejestrator_espnow.py; probe requests go to recording_probes.csv.

The reference is rolling: each 200 ms window is compared with the 4 s before it (--reference), so lasting changes fade out and only changes show up. Motion thresholds adapt per direction from calm periods of the last 60 s (--history). Start with the room calm for ~10 s.
