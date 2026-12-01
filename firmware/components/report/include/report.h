#ifndef REPORT_H
#define REPORT_H

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#include "sense.h"
#include "sniff.h"

/*
 * Reports CSI paths over the console UART (USB) as one text line per path:
 *
 * CSI_DATA,round,time_us,tx,rx,rssi,noise_floor,dropped,len,"[v0,v1,...]"
 *
 *   round              round in which tx broadcast (counted by the HOST)
 *   time_us            when rx received it, on the HOST's clock
 *                      (microseconds since the HOST booted)
 *   tx, rx             0 = HOST, 1 = NODE_1, 2 = NODE_2
 *   rssi, noise_floor  dBm, as measured by rx
 *   dropped            total paths dropped so far because UART was too slow
 *   len                number of values in the list (102)
 *   [v0,v1,...]        51 subcarriers -26..-1, +2..+26 as (imaginary, real) pairs
 *
 * Probe requests (sniff component) are printed as:
 *
 * PROBE,rssi,<802.11 frame as hex, without FCS>
 *
 * ESP_LOG lines are printed on the same port: read only lines that start
 * with "CSI_DATA" or "PROBE".
 */

/*
 * Commands
 *
 * Text typed into the serial port (e.g. in idf.py monitor) is read line by
 * line, converted to lower case and passed to the command handler.
 * Every command gets one answer line:
 *
 *   CMD_OK,<command>         handler returned true
 *   CMD_ERR,<command>        handler returned false (unknown or failed)
 *
 * The handler may print more lines of its own before that.
 */
typedef bool (*report_command_cb_t)(const char *command);

/* Installs the UART driver for the console and starts the print and
 * command tasks. */
esp_err_t report_init(void);

/* Sets the function that handles commands. Until it is set, every command
 * is answered with CMD_ERR. */
void report_set_command_handler(report_command_cb_t handler);

/* Total paths dropped so far because the UART was too slow. */
uint32_t report_get_dropped(void);

/* Queues one probe request for printing. Safe to call from the Wi-Fi task;
 * never blocks. Matches sniff_probe_cb_t, so it can be given to
 * sniff_start() directly. */
void report_probe(const sniff_probe_t *probe);

/* Probe requests dropped so far because the UART was too slow. */
uint32_t report_get_probe_dropped(void);

/* Queues one path for printing. Safe to call from the Wi-Fi task; never
 * blocks (drops and counts the path if the queue is full). Matches
 * sense_path_cb_t, so it can be given to sense_start() directly. */
void report_path(const sense_path_t *path);

#endif
