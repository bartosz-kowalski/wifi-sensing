/*
 * report: prints CSI paths on the console UART.
 *
 * report_path() is called from the Wi-Fi task, so it only copies the path
 * into a queue. print_task() formats one text line per path and writes it.
 *
 * The UART driver is installed so writes block (the task sleeps) when the
 * TX buffer is full, instead of busy-waiting on the hardware FIFO and
 * starving the idle task (task watchdog).
 */

#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"

#include "esp_err.h"
#include "esp_log.h"
#include "driver/uart.h"
#include "driver/uart_vfs.h"

#include "report.h"

static const char *TAG = "report";

/* Paths waiting to be printed. One round produces 6. */
#define REPORT_QUEUE_LEN    (48)

/* UART driver TX ring buffer. */
#define REPORT_UART_TX_BUF  (8192)

static QueueHandle_t s_queue;
static volatile uint32_t s_dropped;

void report_path(const sense_path_t *path)
{
    if (s_queue == NULL || path == NULL)
    {
        return;
    }

    if (xQueueSend(s_queue, path, 0) != pdTRUE)
    {
        s_dropped++;
    }
}

static void print_task(void *arg)
{
    /* Static: big buffers, kept off the task stack. One print task only. */
    static sense_path_t path;

    /* About 60 characters of header + 104 values of up to 5 characters. */
    static char line[700];

    while (1)
    {
        xQueueReceive(s_queue, &path, portMAX_DELAY);

        int pos = 0;

        pos += snprintf(line + pos, sizeof(line) - pos,
                        "CSI_DATA,%lu,%d,%d,%d,%d,%d,%lu,%d,\"[",
                        (unsigned long)path.round,
                        path.tx_role,
                        path.rx_role,
                        path.rssi,
                        path.noise_floor,
                        path.first_word_invalid,
                        (unsigned long)s_dropped,
                        SENSE_CSI_LEN);

        for (int i = 0; i < SENSE_CSI_LEN; i++)
        {
            if (i > 0)
            {
                line[pos] = ',';
                pos++;
            }
            pos += snprintf(line + pos, sizeof(line) - pos, "%d", path.csi[i]);
        }

        pos += snprintf(line + pos, sizeof(line) - pos, "]\"\n");

        fwrite(line, 1, pos, stdout);
    }
}

esp_err_t report_init(void)
{
    s_queue = xQueueCreate(REPORT_QUEUE_LEN, sizeof(sense_path_t));
    if (s_queue == NULL)
    {
        return ESP_ERR_NO_MEM;
    }

    /* Console output through the interrupt-driven UART driver. */
    ESP_ERROR_CHECK(uart_driver_install(CONFIG_ESP_CONSOLE_UART_NUM, 256, REPORT_UART_TX_BUF, 0, NULL, 0));
    uart_vfs_dev_use_driver(CONFIG_ESP_CONSOLE_UART_NUM);

    xTaskCreate(print_task, "report", 4096, NULL, 4, NULL);

    ESP_LOGI(TAG, "reporting CSI on UART%d", CONFIG_ESP_CONSOLE_UART_NUM);

    return ESP_OK;
}
