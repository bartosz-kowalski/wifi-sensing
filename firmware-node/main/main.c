#include "node.h"

#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"


void app_main(void)
{
    ESP_ERROR_CHECK(node_init());
    ESP_LOGI(NODE_TAG,"ESP STA STARTED!!!");
}
