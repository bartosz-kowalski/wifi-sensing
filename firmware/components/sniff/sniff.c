/*
 * sniff: probe request sniffer (promiscuous mode, management frames)
 *
 * Based on sniffer/esp/wifi_sniffer.c, but without its own Wi-Fi setup:
 * Wi-Fi is already running as access point (host) or station (node), so
 * this only adds the promiscuous receive callback on the current channel.
 */

#include <stdio.h>
#include <string.h>

#include "esp_err.h"
#include "esp_log.h"
#include "esp_wifi.h"

#include "sniff.h"

static const char *TAG = "sniff";

/* 802.11 frame control, first byte: type management (0), subtype 4. */
#define PROBE_REQUEST   (0x40)

/* Shortest probe request: 24-byte header + 4-byte FCS. */
#define MIN_FRAME_LEN   (24 + 4)
#define FCS_LEN         (4)

static sniff_config_t s_cfg;
static bool s_started;
static volatile bool s_running;
static volatile uint32_t s_count;

/* Wi-Fi driver callback for every received management frame.
 * Runs in the Wi-Fi task: keep it short. */
static void promiscuous_rx_cb(void *buf, wifi_promiscuous_pkt_type_t type)
{
    if (type != WIFI_PKT_MGMT || buf == NULL || s_cfg.probe_cb == NULL)
    {
        return;
    }

    const wifi_promiscuous_pkt_t *pkt = (const wifi_promiscuous_pkt_t *)buf;

    if (pkt->rx_ctrl.sig_len < MIN_FRAME_LEN || pkt->payload[0] != PROBE_REQUEST)
    {
        return;
    }
    if (pkt->rx_ctrl.rssi < s_cfg.min_rssi)
    {
        return;
    }

    /* Static: keep it off the Wi-Fi task's stack. Only the Wi-Fi task
     * calls this function. */
    static sniff_probe_t probe;

    uint16_t len = pkt->rx_ctrl.sig_len - FCS_LEN;
    if (len > SNIFF_MAX_LEN)
    {
        len = SNIFF_MAX_LEN;
    }

    probe.rssi = pkt->rx_ctrl.rssi;
    probe.channel = pkt->rx_ctrl.channel;
    probe.len = len;
    memcpy(probe.frame, pkt->payload, len);

    s_count++;
    s_cfg.probe_cb(&probe);
}

esp_err_t sniff_start(const sniff_config_t *cfg)
{
    if (cfg == NULL)
    {
        return ESP_ERR_INVALID_ARG;
    }

    s_cfg = *cfg;
    s_count = 0;

    /* Only management frames reach the callback (no data frames). */
    wifi_promiscuous_filter_t filter = {
        .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT,
    };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filter));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(promiscuous_rx_cb));

    s_started = true;
    s_running = false;

    if (cfg->start_running)
    {
        ESP_ERROR_CHECK(sniff_set_running(true));
    }

    ESP_LOGI(TAG, "ready, min RSSI %d dBm, %s",
             cfg->min_rssi, s_running ? "running" : "stopped (waiting for start_sniff)");
    return ESP_OK;
}

esp_err_t sniff_set_running(bool running)
{
    if (!s_started)
    {
        return ESP_ERR_INVALID_STATE;   /* sniff_start() not called yet */
    }

    esp_err_t err = esp_wifi_set_promiscuous(running);
    if (err == ESP_OK)
    {
        s_running = running;
    }
    return err;
}

bool sniff_is_running(void)
{
    return s_running;
}

uint32_t sniff_get_count(void)
{
    return s_count;
}
