#ifndef NODE_H
#define NODE_H

#include <stdint.h>

#include "esp_err.h"

typedef struct node_config
{
    const char *ssid;            /* Network of the host                     */
    const char *password;
    uint32_t ip;                 /* Fixed address of this node              */
    uint32_t gateway;            /* The host's address                      */
    uint32_t netmask;
} node_config_t;

/*
 * Starts Wi-Fi as a station with a fixed IP address (no DHCP) and keeps
 * trying to connect to the host until it succeeds. If the connection is
 * lost later, it reconnects on its own.
 *
 * Blocks until the first successful connection.
 *
 * All addresses are IPv4 in network byte order, e.g. ESP_IP4TOADDR(192,168,4,2).
 */
esp_err_t node_init(const node_config_t *cfg);

#endif
