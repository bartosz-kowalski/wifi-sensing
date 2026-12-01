#ifndef MAIN_CONFIG_H
#define MAIN_CONFIG_H

/* Access point */
#define HOST_SSID           "trzech_pancernych_i_wilk"
#define HOST_PASSWORD       "3tankersandaWolf" /* 8..63 characters */
#define HOST_CHANNEL        6                  /* 1..13 */
#define HOST_BANDWIDTH      WIFI_BW_HT20       /* WIFI_BW_HT20 or WIFI_BW_HT40 */

/* Clients */
#define HOST_MAX_CLIENTS    3                 /* 1..HOST_MAX_CLIENTS_LIMIT (host.h) */

/* Sampling: one ping per client every HOST_PING_INTERVAL_MS.
 * 10 ms = 100 CSI packets per second per client. */
#define HOST_PING_INTERVAL_MS   20

#endif
