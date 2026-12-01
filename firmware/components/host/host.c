/*
 * host: Wi-Fi access point
 *
 * Sets up the AP with a fixed address and a DHCP pool that doesn't overlap
 * the nodes' fixed addresses. The CSI broadcasts themselves are handled by
 * the sense component.
 */

#include <stdio.h>
#include <string.h>

#include "esp_err.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "dhcpserver/dhcpserver.h"

#include "host.h"

static const char *TAG = "host";

static void event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STACONNECTED)
    {
        wifi_event_ap_staconnected_t *event = (wifi_event_ap_staconnected_t *)data;
        ESP_LOGI(TAG, MACSTR " connected (aid %d)", MAC2STR(event->mac), event->aid);
    }
    else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STADISCONNECTED)
    {
        wifi_event_ap_stadisconnected_t *event = (wifi_event_ap_stadisconnected_t *)data;
        ESP_LOGI(TAG, MACSTR " disconnected", MAC2STR(event->mac));
    }
    else if (base == IP_EVENT && id == IP_EVENT_AP_STAIPASSIGNED)
    {
        ip_event_ap_staipassigned_t *event = (ip_event_ap_staipassigned_t *)data;
        ESP_LOGI(TAG, MACSTR " got DHCP address " IPSTR, MAC2STR(event->mac), IP2STR(&event->ip));
    }
}

/* Gives the AP its fixed address and limits the DHCP pool. */
static void set_addresses(esp_netif_t *netif, const host_config_t *cfg)
{
    /* The DHCP server must be stopped while its settings change. */
    esp_netif_dhcps_stop(netif);

    esp_netif_ip_info_t ip_info = {0};
    ip_info.ip.addr = cfg->ip;
    ip_info.gw.addr = cfg->ip;
    ip_info.netmask.addr = cfg->netmask;
    ESP_ERROR_CHECK(esp_netif_set_ip_info(netif, &ip_info));

    dhcps_lease_t lease = {0};
    lease.enable = true;
    lease.start_ip.addr = cfg->dhcp_first;
    lease.end_ip.addr = cfg->dhcp_last;
    ESP_ERROR_CHECK(esp_netif_dhcps_option(netif, ESP_NETIF_OP_SET,
                                           ESP_NETIF_REQUESTED_IP_ADDRESS,
                                           &lease, sizeof(lease)));

    ESP_ERROR_CHECK(esp_netif_dhcps_start(netif));
}

esp_err_t host_init(const host_config_t *cfg)
{
    if (cfg == NULL || cfg->ssid == NULL || cfg->password == NULL)
    {
        return ESP_ERR_INVALID_ARG;
    }
    if (strlen(cfg->ssid) > 32 || strlen(cfg->password) < 8 || strlen(cfg->password) > 63)
    {
        ESP_LOGE(TAG, "SSID must be max 32 characters, password 8..63 characters");
        return ESP_ERR_INVALID_ARG;
    }

    /* NVS: the Wi-Fi driver stores calibration data there. */
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND)
    {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    /* TCP/IP stack and default event loop. */
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_t *netif = esp_netif_create_default_wifi_ap();
    set_addresses(netif, cfg);

    /* Wi-Fi driver. */
    wifi_init_config_t wifi_init_cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&wifi_init_cfg));

    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_AP_STACONNECTED, event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_AP_STADISCONNECTED, event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_AP_STAIPASSIGNED, event_handler, NULL));

    wifi_config_t ap_cfg = {0};
    strncpy((char *)ap_cfg.ap.ssid, cfg->ssid, sizeof(ap_cfg.ap.ssid));
    strncpy((char *)ap_cfg.ap.password, cfg->password, sizeof(ap_cfg.ap.password));
    ap_cfg.ap.ssid_len = strlen(cfg->ssid);
    ap_cfg.ap.channel = cfg->channel;
    ap_cfg.ap.max_connection = cfg->max_clients;
    ap_cfg.ap.authmode = WIFI_AUTH_WPA2_PSK;

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &ap_cfg));
    ESP_ERROR_CHECK(esp_wifi_set_protocol(WIFI_IF_AP, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N));
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_AP, WIFI_BW_HT20));
    ESP_ERROR_CHECK(esp_wifi_start());

    /* Keep the radio listening all the time. */
    esp_wifi_set_ps(WIFI_PS_NONE);

    esp_ip4_addr_t ip = { .addr = cfg->ip };
    ESP_LOGI(TAG, "AP \"%s\" on channel %d, address " IPSTR, cfg->ssid, cfg->channel, IP2STR(&ip));

    return ESP_OK;
}
