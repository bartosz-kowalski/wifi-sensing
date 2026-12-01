#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_wifi.h"

#include "main_config.h"
#include "sense.h"

#if HOST_ENABLE
#include "host.h"
#endif

#if NODE_ENABLE
#include "node.h"
#endif

#if REPORT_ENABLE
#include "report.h"
#endif

#if SNIFF_ENABLE
#include "sniff.h"
#endif

static const char *TAG = "main";

#if REPORT_ENABLE
/*
 * Serial commands:
 *   start_sense  start broadcasting (on the HOST: start the rounds)
 *   stop_sense   stop broadcasting  (on the HOST: stops the whole network)
 *   start, stop  same as start_sense / stop_sense (used by rejestrator_espnow.py)
 *   start_sniff  start capturing probe requests (PROBE lines)
 *   stop_sniff   stop capturing probe requests
 *   status       print STATUS,running=<0|1>,round=<n>,time_us=<n>,dropped=<n>,
 *                sniff=<0|1>,probes=<n>,probes_dropped=<n>
 *   help         print the command list
 */
static bool handle_command(const char *command)
{
    if (strcmp(command, "start_sense") == 0 || strcmp(command, "start") == 0)
    {
        return sense_set_running(true) == ESP_OK;
    }

    if (strcmp(command, "stop_sense") == 0 || strcmp(command, "stop") == 0)
    {
        return sense_set_running(false) == ESP_OK;
    }

#if SNIFF_ENABLE
    if (strcmp(command, "start_sniff") == 0)
    {
        return sniff_set_running(true) == ESP_OK;
    }

    if (strcmp(command, "stop_sniff") == 0)
    {
        return sniff_set_running(false) == ESP_OK;
    }
#endif

    if (strcmp(command, "status") == 0)
    {
        printf("STATUS,running=%d,round=%lu,time_us=%" PRId64 ",dropped=%lu",
               sense_is_running() ? 1 : 0,
               (unsigned long)sense_get_round(),
               sense_get_time_us(),
               (unsigned long)report_get_dropped());
#if SNIFF_ENABLE
        printf(",sniff=%d,probes=%lu,probes_dropped=%lu",
               sniff_is_running() ? 1 : 0,
               (unsigned long)sniff_get_count(),
               (unsigned long)report_get_probe_dropped());
#endif
        printf("\n");
        return true;
    }

    if (strcmp(command, "help") == 0)
    {
        printf("HELP,commands: start_sense stop_sense start_sniff stop_sniff status help\n");
        return true;
    }

    return false;   /* Unknown command */
}
#endif

void app_main(void)
{
    sense_config_t sense_cfg = {
        .slot_ms = SENSE_SLOT_MS,
        .path_cb = NULL,
        .start_running = SENSE_AUTOSTART,
    };

#if REPORT_ENABLE
    /* First, so the UART driver is in place before CSI data starts. */
    ESP_ERROR_CHECK(report_init());
    sense_cfg.path_cb = report_path;
#endif

#if HOST_ENABLE
    host_config_t host_cfg = {
        .ssid = NET_SSID,
        .password = NET_PASSWORD,
        .channel = NET_CHANNEL,
        .max_clients = 4,
        .ip = NET_IP_HOST,
        .netmask = NET_NETMASK,
        .dhcp_first = NET_DHCP_FIRST,
        .dhcp_last = NET_DHCP_LAST,
    };
    ESP_ERROR_CHECK(host_init(&host_cfg));

    sense_cfg.role = SENSE_ROLE_HOST;
    sense_cfg.wifi_if = WIFI_IF_AP;
    sense_cfg.ip = NET_IP_HOST;
#endif

#if NODE_ENABLE
    node_config_t node_cfg = {
        .ssid = NET_SSID,
        .password = NET_PASSWORD,
        .ip = (NODE_ID == 1) ? NET_IP_NODE_1 : NET_IP_NODE_2,
        .gateway = NET_IP_HOST,
        .netmask = NET_NETMASK,
    };
    ESP_ERROR_CHECK(node_init(&node_cfg));   /* Blocks until connected */

    sense_cfg.role = (NODE_ID == 1) ? SENSE_ROLE_NODE_1 : SENSE_ROLE_NODE_2;
    sense_cfg.wifi_if = WIFI_IF_STA;
    sense_cfg.ip = node_cfg.ip;

    /* Nodes are always ready: they only send after hearing the HOST, so
     * the HOST's start/stop controls them. */
    sense_cfg.start_running = true;
#endif

    ESP_ERROR_CHECK(sense_start(&sense_cfg));

#if SNIFF_ENABLE
    /* After Wi-Fi is up (host_init / node_init). */
    sniff_config_t sniff_cfg = {
        .min_rssi = SNIFF_MIN_RSSI,
        .start_running = SNIFF_AUTOSTART,
        .probe_cb = report_probe,
    };
    ESP_ERROR_CHECK(sniff_start(&sniff_cfg));
#endif

#if REPORT_ENABLE
    /* After sense_start(): commands need a running sense component. */
    report_set_command_handler(handle_command);
#endif

    ESP_LOGI(TAG, "running");
}
