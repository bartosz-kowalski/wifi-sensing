#ifndef SNIFF_H
#define SNIFF_H

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

/*
 * Probe request sniffer.
 *
 * Phones and laptops send probe requests while looking for Wi-Fi networks.
 * This component puts the radio in promiscuous mode (management frames only)
 * and passes every probe request on to a callback. It runs next to the
 * access point / station and the CSI broadcasts, on the same channel
 * (NET_CHANNEL): devices scan all channels, so they are still heard, just
 * less often than on a dedicated sniffer.
 */

/* Longest frame kept; longer probe requests are cut. */
#define SNIFF_MAX_LEN   (384)

/* One received probe request: the raw 802.11 frame without the FCS. */
typedef struct sniff_probe
{
    int8_t rssi;                 /* dBm                                      */
    uint8_t channel;
    uint16_t len;                /* Bytes in frame[]                         */
    uint8_t frame[SNIFF_MAX_LEN];
} sniff_probe_t;

/* Called for every probe request. Runs in the Wi-Fi task: keep it short
 * (e.g. copy into a queue). */
typedef void (*sniff_probe_cb_t)(const sniff_probe_t *probe);

typedef struct sniff_config
{
    int8_t min_rssi;             /* Ignore weaker frames (dBm)               */
    bool start_running;          /* Start sniffing right away, or wait for
                                    sniff_set_running(true)                 */
    sniff_probe_cb_t probe_cb;
} sniff_config_t;

/* Call after Wi-Fi is started. */
esp_err_t sniff_start(const sniff_config_t *cfg);

/* Turns promiscuous mode on or off. */
esp_err_t sniff_set_running(bool running);

bool sniff_is_running(void);

/* Probe requests passed to the callback since start. */
uint32_t sniff_get_count(void);

#endif
