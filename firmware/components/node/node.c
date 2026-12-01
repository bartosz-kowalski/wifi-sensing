/*
 * node: Wi-Fi station with a fixed IP address
 *
 * Connects to the host's network and retries forever: every disconnect
 * (failed attempt or lost link) simply starts a new connection attempt.
 */

#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/event_groups.h"

#include "esp_err.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "nvs_flash.h"

#include "node.h"

static const char *TAG = "node";

#define CONNECTED_BIT   BIT0

static EventGroupHandle_t s_events;
static uint32_t s_attempts;

static void event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START)
    {
        esp_wifi_connect();
    }
    else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED)
    {
        ESP_LOGI(TAG, "connected after %lu attempt(s)", (unsigned long)(s_attempts + 1));
        s_attempts = 0;
        xEventGroupSetBits(s_events, CONNECTED_BIT);
    }
    else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED)
    {
        wifi_event_sta_disconnected_t *event = (wifi_event_sta_disconnected_t *)data;
        xEventGroupClearBits(s_events, CONNECTED_BIT);

        s_attempts++;
        ESP_LOGW(TAG, "not connected (reason %d), attempt %lu, retrying",
                 event->reason, (unsigned long)s_attempts);

        /* Try again, forever. */
        esp_wifi_connect();
    }
}

/* Turns off DHCP and sets the node's fixed address. */
static void set_static_ip(esp_netif_t *netif, const node_config_t *cfg)
{
    esp_netif_dhcpc_stop(netif);   /* Error if already stopped: that's fine */

    esp_netif_ip_info_t ip_info = {0};
    ip_info.ip.addr = cfg->ip;
    ip_info.gw.addr = cfg->gateway;
    ip_info.netmask.addr = cfg->netmask;
    ESP_ERROR_CHECK(esp_netif_set_ip_info(netif, &ip_info));
}

esp_err_t node_init(const node_config_t *cfg)
{
    if (cfg == NULL || cfg->ssid == NULL || cfg->password == NULL)
    {
        return ESP_ERR_INVALID_ARG;
    }

    s_events = xEventGroupCreate();
    s_attempts = 0;

    /* NVS: the Wi-Fi driver stores calibration data there. */
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND)
    {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    /* TCP/IP stack and default event loop. esp_netif_init() must come first,
     * otherwise the first received packet crashes lwIP ("Invalid mbox"). */
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_t *netif = esp_netif_create_default_wifi_sta();
    set_static_ip(netif, cfg);

    /* Wi-Fi driver. */
    wifi_init_config_t wifi_init_cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&wifi_init_cfg));

    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_START, event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_CONNECTED, event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, event_handler, NULL));

    wifi_config_t sta_cfg = {0};
    strncpy((char *)sta_cfg.sta.ssid, cfg->ssid, sizeof(sta_cfg.sta.ssid));
    strncpy((char *)sta_cfg.sta.password, cfg->password, sizeof(sta_cfg.sta.password));
    sta_cfg.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta_cfg));
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));
    ESP_ERROR_CHECK(esp_wifi_start());

    /* No modem sleep: the node must hear every broadcast and send on time. */
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));

    ESP_LOGI(TAG, "connecting to \"%s\"...", cfg->ssid);
    xEventGroupWaitBits(s_events, CONNECTED_BIT, pdFALSE, pdTRUE, portMAX_DELAY);

    esp_ip4_addr_t ip = { .addr = cfg->ip };
    ESP_LOGI(TAG, "on the network, fixed address " IPSTR, IP2STR(&ip));

    return ESP_OK;
}
