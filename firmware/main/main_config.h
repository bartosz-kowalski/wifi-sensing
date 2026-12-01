#ifndef MAIN_CONFIG_H
#define MAIN_CONFIG_H

/* ======================================================================== */
/* Which firmware to build                                                  */
/* ======================================================================== */

/* Enable exactly one of HOST / NODE. */
#define HOST_ENABLE     (1)     /* Access point, starts every round         */
#define NODE_ENABLE     (0)     /* Station, connects to the host            */

/* Which node this is (only used when NODE_ENABLE = 1): 1 or 2. */
#define NODE_ID         (2)

/* Print CSI of all 6 paths on the USB serial port. Usually only the host,
 * but it works on any device (every device hears all three broadcasts). */
#define REPORT_ENABLE   (1)

/* ======================================================================== */
/* Network                                                                  */
/* ======================================================================== */

#define NET_SSID        "trzech_pancernych_i_wilk"
#define NET_PASSWORD    "3tankersandaWolf"  /* 8..63 characters */
#define NET_CHANNEL     (11)                /* 1..13 */

/* Fixed addresses: HOST = .1, NODE_1 = .2, NODE_2 = .3 */
#define NET_IP_HOST     ESP_IP4TOADDR(192, 168, 4, 1)
#define NET_IP_NODE_1   ESP_IP4TOADDR(192, 168, 4, 2)
#define NET_IP_NODE_2   ESP_IP4TOADDR(192, 168, 4, 3)
#define NET_NETMASK     ESP_IP4TOADDR(255, 255, 255, 0)

/* DHCP pool for any other device (phone, laptop). Must not include the
 * node addresses above. */
#define NET_DHCP_FIRST  ESP_IP4TOADDR(192, 168, 4, 100)
#define NET_DHCP_LAST   ESP_IP4TOADDR(192, 168, 4, 150)

/* ======================================================================== */
/* CSI broadcasts                                                           */
/* ======================================================================== */

/* Time between broadcasts in a round: HOST at 0, NODE_1 at 1 x offset,
 * NODE_2 at 2 x offset. One round takes 3 x offset. */
#define SENSE_SLOT_MS   (20)

/* HOST only: 1 = start the rounds right after boot,
 *            0 = wait for the "start" command on the serial port
 *                (needs REPORT_ENABLE).
 * Nodes ignore this: they always answer the host, so the host's
 * start/stop controls the whole network. */
#define SENSE_AUTOSTART (0)

/* ======================================================================== */
/* Probe request sniffer                                                    */
/* ======================================================================== */

/* Capture probe requests from phones/laptops and print them as PROBE lines.
 * Needs REPORT_ENABLE (output and start_sniff/stop_sniff commands). */
#define SNIFF_ENABLE    (1)

/* 1 = sniff right after boot, 0 = wait for the "start_sniff" command. */
#define SNIFF_AUTOSTART (0)

/* Ignore weaker probe requests (dBm). -100 = keep everything; filter in
 * Python instead, or raise this if the serial port gets too busy. */
#define SNIFF_MIN_RSSI  (-100)

/* ======================================================================== */
/* Checks                                                                   */
/* ======================================================================== */

#if (HOST_ENABLE + NODE_ENABLE) != 1
#error "Enable exactly one of HOST_ENABLE / NODE_ENABLE"
#endif

#if SNIFF_ENABLE && !REPORT_ENABLE
#error "SNIFF_ENABLE needs REPORT_ENABLE"
#endif

#if NODE_ENABLE && (NODE_ID != 1) && (NODE_ID != 2)
#error "NODE_ID must be 1 or 2"
#endif

#endif
