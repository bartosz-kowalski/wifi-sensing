#ifndef REPORT_H
#define REPORT_H

#include "esp_err.h"

#include "sense.h"

/*
 * Reports CSI paths over the console UART (USB) as one text line per path:
 *
 * CSI_DATA,round,tx,rx,rssi,noise_floor,first_word_invalid,dropped,len,"[v0,v1,...]"
 *
 *   round              round in which tx broadcast (counted by the HOST)
 *   tx, rx             0 = HOST, 1 = NODE_1, 2 = NODE_2
 *   rssi, noise_floor  dBm, as measured by rx
 *   first_word_invalid 1 = the first values may be unreliable
 *   dropped            total paths dropped so far because UART was too slow
 *   len                number of values in the list (104)
 *   [v0,v1,...]        52 subcarriers -26..-1, +1..+26 as (imaginary, real) pairs
 *
 * ESP_LOG lines are printed on the same port: read only lines that start
 * with "CSI_DATA".
 */

/* Installs the UART driver for the console and starts the print task. */
esp_err_t report_init(void);

/* Queues one path for printing. Safe to call from the Wi-Fi task; never
 * blocks (drops and counts the path if the queue is full). Matches
 * sense_path_cb_t, so it can be given to sense_start() directly. */
void report_path(const sense_path_t *path);

#endif
