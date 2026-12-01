# Pomiary przy drzwiach

## 1. Uruchomienie sprzętu

HOST umieść w głębi pokoju. Dla sprzętu bez UART ustaw SENSE_AUTOSTART=1 w main_config.h hosta. Ustaw NODE_ID odpowiednio na 1 i 2. Ustaw REPORT_ENABLE=1 na płytce podłączonej po UART, np. NODE_1; na pozostałych może być 0. Wszystkie trzy nadal nadają w rundach ESP-NOW. HOST, NODE_1 i NODE_2 korzystają z tego samego kanału. Zachowaj SENSE_SLOT_MS=15.

NODE_1 to A, NODE_2 to B. Zacznij od ustawienia na dwóch bokach framugi, z hostem w głębi pokoju. Zaznacz pozycje i orientację. Trzymaj skrzydło otwarte w stałej pozycji. Jeśli reakcje są jednoczesne, porównaj wariant z A od strony korytarza i B przesuniętym w głąb pokoju. Dla każdej geometrii nagraj osobne tło.

    py -m pip install -r requirements.txt
    py -m serial.tools.list_ports
    py rejestrator_espnow.py COM3 G1_empty.csv
    py raport_sesji.py G1_empty.csv

Każde nagranie kończ Ctrl+C. Zbierz 1–2 min spokojnego tła i sprawdź, czy obie stacje zapisują około 22 próbek/s. Obejrzyj przerwy w HTML i liczniki brakujących rund. Progi dla wersji sześciokierunkowej opisano w README.md.

## 2. Próby drzwiowe V2

    py rejestrator_espnow.py COM3 G1_drzwi.csv
    py bramka.py G1_empty.csv G1_drzwi.csv --start 0 --wynik G1_V2
    py raport_sesji.py G1_drzwi.csv --bramka G1_V2

Zacznij i skończ od kilku sekund spokoju. Zapisuj czas od startu, fizyczne przekroczenie progu, kierunek i liczbę osób po każdym zdarzeniu. Zrób po 10 wejść i wyjść (przeplataj, ze spokojem pomiędzy), 5 zawróceń przed progiem i 5 przejść obok drzwi. Zrób też wejście, 20 s stania i wyjście. Użyj różnych prędkości. Dwie osoby blisko siebie to oddzielna próba obciążeniowa.

W CSV zdarzeń czasy oznaczają potwierdzenie po uspokojeniu. A→B jest oznaczone jako wejście, B→A jako wyjście. Jeśli rozdzielne próby kalibracyjne dają konsekwentnie odwrotną kolejność, zamień fizyczne role A/B przez konfigurację NODE_ID i od nowa nagraj tło i właściwe próby, zachowując role fizycznych odbiorników. Przy nierozróżnialnej kolejności zmień położenie odbiorników. Jedno niepełne lub niejednoznaczne zdarzenie nie zmienia licznika. Wi-Fi może zareagować na ruch poza progiem, więc zawrócenia są ważnym testem.

## 3. Sesje obsady V1

Ustal fizyczne granice Z1 i Z2. Jeżeli Z2 oznacza cały pokój, porównaj Z2 z licznikiem V2. Jeżeli strefy wspólnie pokrywają cały pokój, porównaj Z1+Z2. Zbierz oznaczone pliki o stałej obsadzie, po 1–2 min, po kilka sesji na stan. Zacznij od (0,0), (1,0) i (0,1). Dla dwóch osób dodaj (2,0), (1,1) i (0,2). Ujmij stanie, siedzenie i ruch w obrębie strefy. W trening.csv wpisuj plik,z1,z2. W test.csv wpisuj niezależne sesje o stałej obsadzie. Zmiennej sesji przejść nie oznaczaj jedną etykietą.

    py bramka.py G1_empty.csv G1_drzwi.csv --start 0 --trening trening.csv --wynik G1_AB
    py raport_sesji.py G1_drzwi.csv --trening trening.csv --test test.csv --bramka G1_AB

Czytaj raport G1_drzwi_analiza.html. Dla V2 porównaj zdarzenia pojedynczo z dziennikiem, policz prawidłowe kierunki, pominięcia, odwrócone kierunki i fałszywe alarmy. Sprawdź również błąd obsady w kolejnych chwilach raportu, bo błędy licznika mogą się kumulować. Dla V1 sprawdź trafną parę stref na wszystkich oknach, w tym udział niejednoznacznych i z brakami. Zestaw obie metody z faktyczną obsadą, także podczas spokojnego stania. Progi i geometrię wybierz na próbach wstępnych. Pomiar końcowy wykonaj na osobnej sesji.
