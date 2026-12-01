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

static const char *TAG = "main";

#if REPORT_ENABLE
/*
 * Serial commands:
 *   start   start broadcasting (on the HOST: start the rounds)
 *   stop    stop broadcasting  (on the HOST: stops the whole network)
 *   status  print STATUS,running=<0|1>,round=<n>,time_us=<n>,dropped=<n>
 *   help    print the command list
 */
static bool handle_command(const char *command)
{
    if (strcmp(command, "start") == 0)
    {
        return sense_set_running(true) == ESP_OK;
    }

    if (strcmp(command, "stop") == 0)
    {
        return sense_set_running(false) == ESP_OK;
    }

    if (strcmp(command, "status") == 0)
    {
        printf("STATUS,running=%d,round=%lu,time_us=%" PRId64 ",dropped=%lu\n",
               sense_is_running() ? 1 : 0,
               (unsigned long)sense_get_round(),
               sense_get_time_us(),
               (unsigned long)report_get_dropped());
        return true;
    }

    if (strcmp(command, "help") == 0)
    {
        printf("HELP,commands: start stop status help\n");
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

#if REPORT_ENABLE
    /* After sense_start(): commands need a running sense component. */
    report_set_command_handler(handle_command);
#endif

    ESP_LOGI(TAG, "running");
}
