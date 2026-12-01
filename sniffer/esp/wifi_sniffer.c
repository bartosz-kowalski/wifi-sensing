#include <stdio.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "nvs_flash.h"

#define SNIFFER_CHANNEL (6)
#define PROBE_MAX_LEN (384)
#define PROBE_QUEUE_LEN (16)

typedef struct {
    int8_t rssi;
    uint16_t len;
    uint8_t payload[PROBE_MAX_LEN];
} probe_packet_t;

static QueueHandle_t s_probe_queue;

static void sniffer_rx_cb(void *buf, wifi_promiscuous_pkt_type_t type) {
    if (type != WIFI_PKT_MGMT || buf == NULL) {
        return;
    }

    const wifi_promiscuous_pkt_t *pkt = (wifi_promiscuous_pkt_t *)buf;
    const uint8_t *payload = pkt->payload;
    
    if (pkt->rx_ctrl.sig_len < 24 || payload[0] != 0x40) {
        return;
    }

    static probe_packet_t item;
    item.rssi = pkt->rx_ctrl.rssi;

    uint16_t frame_len = (pkt->rx_ctrl.sig_len > 4) ? (pkt->rx_ctrl.sig_len -4) : 0;
    if (frame_len > PROBE_MAX_LEN) {
        frame_len = PROBE_MAX_LEN;
    }
    item.len = frame_len;
    memcpy(item.payload, payload, frame_len);

    xQueueSend(s_probe_queue, &item, 0);
}

static void probe_print_task(void *arg)
{
    static probe_packet_t item;
    static char line[PROBE_MAX_LEN * 2 + 32];

    while (1) {
        xQueueReceive(s_probe_queue, &item, portMAX_DELAY);

        int pos = snprintf(line, sizeof(line), "PROBE,%d,", item.rssi);
        for (int i = 0; i < item.len; i++) {
            pos += snprintf(line + pos, sizeof(line) - pos, "%02x", item.payload[i]);
        }
        line[pos++] = '\n';

        fwrite(line, 1, pos, stdout);
    }
}

/* Samodzielna funkcja inicjalizująca sniffera - gotowa do przyszłego przeniesienia */
static esp_err_t probe_sniffer_init(void)
{
    s_probe_queue = xQueueCreate(PROBE_QUEUE_LEN, sizeof(probe_packet_t));
    if (s_probe_queue == NULL) {
        return ESP_ERR_NO_MEM;
    }

    wifi_promiscuous_filter_t filter = {
        .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT
    };

    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filter));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(sniffer_rx_cb));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));

    xTaskCreate(probe_print_task, "probe_print", 3072, NULL, 3, NULL);
    return ESP_OK;
}

void app_main(void) {
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_NULL));
    ESP_ERROR_CHECK(esp_wifi_start());

    ESP_ERROR_CHECK(esp_wifi_set_channel(SNIFFER_CHANNEL, WIFI_SECOND_CHAN_NONE));

    ESP_ERROR_CHECK(probe_sniffer_init());

    while (1) {
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}