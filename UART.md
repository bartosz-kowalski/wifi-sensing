# UART ESP-NOW

Jeden port HOST-a, 921600 baud. Firmware wypisuje linie CSI_DATA,round,tx,rx,rssi,noise_floor,first_word_invalid,dropped,104,"[Im,Re,...]". Rejestrator zachowuje wszystkie sześć kombinacji tx != rx. Role 0, 1 i 2 oznaczają HOST, NODE_1 i NODE_2. Duplikaty rozpoznaje oddzielnie dla każdej pary (tx,rx). Pole station to fizyczna rola odbiornika, a pola tx i rx identyfikują łącze. Pole pc_time_us zachowuje zgodność z analizą i zawiera nominalny czas wspólnej rundy (45 ms) z przesunięciem slotu nadajnika (0/15/30 ms). uart_arrival_us to oddzielny czas odczytu na PC. 

Rejestrator pomija podnośną +1 objętą flagą pierwszego słowa surowego LLTF. Zapisuje 51 par (102 wartości) i oryginalną flagę w lltf_first_word_invalid.
