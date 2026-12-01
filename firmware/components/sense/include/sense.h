#ifndef SENSE_H
#define SENSE_H

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "esp_wifi_types.h"

/*
 * Broadcast schedule and CSI capture, shared by host and nodes.
 *
 * Every device sends one ESP-NOW broadcast per round, in this order:
 *
 *   slot 0: HOST    (timing master, starts the round)
 *   slot 1: NODE_1  (sends slot_ms after it hears the HOST)
 *   slot 2: NODE_2  (sends 2 * slot_ms after it hears the HOST)
 *
 * The two devices that don't transmit measure the CSI of the broadcast.
 * Each broadcast carries the CSI its sender measured from the previous two
 * broadcasts, so any device that hears all three gets all 6 paths:
 *
 *   measured directly:          other -> me            (2 paths)
 *   carried in the 2 packets:   (2 per packet)         (4 paths)
 *
 * ESP-NOW is used instead of IP broadcasts because a station's broadcast is
 * relayed by the AP: NODE_2 would measure HOST -> NODE_2, not NODE_1 -> NODE_2.
 */

#define SENSE_ROLE_HOST     0
#define SENSE_ROLE_NODE_1   1
#define SENSE_ROLE_NODE_2   2
#define SENSE_NUM_DEVICES   3

/* CSI per path: 51 subcarriers of the LLTF field, 2 bytes each
 * (imaginary, real), in frequency order -26..-1, +2..+26.
 * Subcarrier +1 is left out: the ESP32 marks it invalid on every packet. */
#define SENSE_CSI_SUBCARRIERS  (51)
#define SENSE_CSI_LEN          (SENSE_CSI_SUBCARRIERS * 2)

/* One measured path: what rx_role measured when tx_role broadcast.
 * Each path is reported once (repeats of the same round are dropped). */
typedef struct sense_path
{
    uint32_t round;              /* Round in which tx_role broadcast        */
    int64_t time_us;             /* When rx_role received it, on the HOST's
                                    clock (us since the HOST booted)        */
    uint8_t tx_role;
    uint8_t rx_role;
    int8_t rssi;                 /* dBm                                     */
    int8_t noise_floor;          /* dBm                                     */
    int8_t csi[SENSE_CSI_LEN];
} sense_path_t;

/* Called for every path this device learns about. Runs in the Wi-Fi task:
 * keep it short (e.g. copy into a queue). */
typedef void (*sense_path_cb_t)(const sense_path_t *path);

typedef struct sense_config
{
    uint8_t role;                /* SENSE_ROLE_HOST / _NODE_1 / _NODE_2     */
    uint32_t slot_ms;            /* Time between broadcasts within a round  */
    wifi_interface_t wifi_if;    /* WIFI_IF_AP on the host, WIFI_IF_STA on nodes */
    uint32_t ip;                 /* This device's IPv4 address (sent in packets) */
    sense_path_cb_t path_cb;     /* NULL if this device doesn't report      */
    bool start_running;          /* Start broadcasting right away, or wait
                                    for sense_set_running(true)             */
} sense_config_t;

/* Call after Wi-Fi is started (host) or connected (node). */
esp_err_t sense_start(const sense_config_t *cfg);

/*
 * Starts or stops broadcasting.
 *   HOST:  starts/stops the rounds. Nodes only send after hearing the HOST,
 *          so stopping the HOST stops the whole network.
 *   NODE:  only this node stops sending; it still measures and reports.
 * Receiving and CSI measurement keep running either way.
 */
esp_err_t sense_set_running(bool running);

bool sense_is_running(void);

/* Current round number (counted by the HOST). */
uint32_t sense_get_round(void);

/* Current time on the HOST's clock, in us. On a node this is only valid
 * after it has heard the HOST at least once. */
int64_t sense_get_time_us(void);

#endif
