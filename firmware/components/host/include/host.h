#ifndef HOST_H
#define HOST_H

#include <stdint.h>

#include "esp_err.h"

typedef struct host_config
{
    const char *ssid;            /* Network name, max 32 characters         */
    const char *password;        /* WPA2 password, 8..63 characters         */
    uint8_t channel;             /* 2.4 GHz channel, 1..13                  */
    uint8_t max_clients;         /* Max stations, 1..10                     */
    uint32_t ip;                 /* AP address, e.g. 192.168.4.1            */
    uint32_t netmask;            /* e.g. 255.255.255.0                      */
    uint32_t dhcp_first;         /* DHCP pool for other devices (phones,    */
    uint32_t dhcp_last;          /* laptops), kept away from the node IPs   */
} host_config_t;

/*
 * Starts the Wi-Fi access point (HT20, WPA2, no power saving).
 *
 * Nodes use fixed addresses that they set themselves from their role
 * (see main_config.h). The host's DHCP server only hands out addresses in
 * dhcp_first..dhcp_last, so other devices never get a node's address.
 *
 * All addresses are IPv4 in network byte order, e.g. ESP_IP4TOADDR(192,168,4,1).
 */
esp_err_t host_init(const host_config_t *cfg);

#endif
