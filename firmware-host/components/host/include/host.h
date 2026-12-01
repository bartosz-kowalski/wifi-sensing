#ifndef HOST_H
#define HOST_H

#include <stdio.h>
#include <stdint.h>

#include "esp_err.h"
#include "esp_wifi_types.h"

/* Upper limit for the client table. The ESP32 soft-AP supports up to 10
 * stations, but every client adds 100 CSI lines/s to the serial output,
 * so keep this small. */
#define HOST_MAX_CLIENTS_LIMIT (4)

typedef struct host_config
{
    const char *ssid;             /* Network name, max 32 characters        */
    const char *password;         /* WPA2 password, 8..63 characters        */
    uint8_t channel;              /* 2.4 GHz channel, 1..13                 */
    wifi_bandwidth_t bandwidth;   /* WIFI_BW_HT20 or WIFI_BW_HT40           */
    uint8_t max_clients;          /* 1..HOST_MAX_CLIENTS_LIMIT              */
    uint32_t ping_interval_ms;    /* Time between pings per client (10 ms = 100 packets/s) */
} host_config_t;

/*
 * Starts the soft-AP, enables CSI capture and starts pinging every client
 * that connects. CSI from client frames is printed to the console (UART0)
 * as one text line per packet:
 *
 * CSI_DATA,slot,mac,rssi,noise_floor,rate,sig_mode,mcs,cwb,channel,
 *          secondary_channel,timestamp_us,first_word_invalid,dropped,len,"[v0,v1,...]"
 *
 *   slot               index of the client in the host's table (0..max_clients-1)
 *   mac                client MAC address
 *   rssi, noise_floor  in dBm
 *   rate               legacy rate code (only meaningful when sig_mode = 0)
 *   sig_mode           0 = legacy (11b/g), 1 = HT (11n)
 *   mcs                HT modulation and coding scheme (when sig_mode = 1)
 *   cwb                0 = 20 MHz, 1 = 40 MHz
 *   timestamp_us       receive time in microseconds from the Wi-Fi hardware clock
 *   first_word_invalid 1 = the first 4 values of the CSI buffer are invalid
 *   dropped            total packets dropped so far because output was too slow
 *   len                number of CSI values (bytes) in the list
 *   [v0,v1,...]        raw CSI as signed bytes, pairs of (imaginary, real)
 *                      per subcarrier, in the order the ESP32 delivers them
 *
 * Other lines (ESP_LOG messages) are also printed, so the PC side should only
 * read lines that start with "CSI_DATA".
 */
esp_err_t host_init(host_config_t *cfg);

#endif
