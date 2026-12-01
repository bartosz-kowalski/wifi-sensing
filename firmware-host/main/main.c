#include <stdio.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"

#include "main_config.h"
#include "host.h"

static const char *TAG = "main";

void app_main(void)
{
    host_config_t cfg = {
        .ssid = HOST_SSID,
        .password = HOST_PASSWORD,
        .channel = HOST_CHANNEL,
        .bandwidth = HOST_BANDWIDTH,
        .max_clients = HOST_MAX_CLIENTS,
        .ping_interval_ms = HOST_PING_INTERVAL_MS,
    };

    esp_err_t err = host_init(&cfg);
    if (err != ESP_OK)
    {
        ESP_LOGE(TAG, "host_init failed: %s", esp_err_to_name(err));
    }

    /* Everything else runs in the Wi-Fi, ping and CSI print tasks. */
}
