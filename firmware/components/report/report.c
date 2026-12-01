/*
 * report: prints CSI paths on the console UART.
 *
 * report_path() is called from the Wi-Fi task, so it only copies the path
 * into a queue. print_task() formats one text line per path and writes it.
 *
 * The UART driver is installed so writes block (the task sleeps) when the
 * TX buffer is full, instead of busy-waiting on the hardware FIFO and
 * starving the idle task (task watchdog).
 *
 * command_task() reads typed characters from the same UART, collects them
 * into a line and passes the finished line to the command handler.
 *
 * report_probe() / probe_print_task() do the same as the CSI pair for
 * probe requests from the sniff component.
 */

#include <ctype.h>
#include <inttypes.h>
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

/* Probe requests waiting to be printed. They come in bursts when a phone
 * scans, and each line is up to ~800 characters. */
#define PROBE_QUEUE_LEN     (16)

/* UART driver buffers. */
#define REPORT_UART_TX_BUF  (8192)
#define REPORT_UART_RX_BUF  (256)

/* Longest command line; longer input is cut. */
#define COMMAND_MAX_LEN     (32)

static QueueHandle_t s_queue;
static volatile uint32_t s_dropped;
static volatile report_command_cb_t s_command_handler;

static QueueHandle_t s_probe_queue;
static volatile uint32_t s_probe_dropped;

void report_set_command_handler(report_command_cb_t handler)
{
    s_command_handler = handler;
}

uint32_t report_get_dropped(void)
{
    return s_dropped;
}

uint32_t report_get_probe_dropped(void)
{
    return s_probe_dropped;
}

void report_probe(const sniff_probe_t *probe)
{
    if (s_probe_queue == NULL || probe == NULL)
    {
        return;
    }

    if (xQueueSend(s_probe_queue, probe, 0) != pdTRUE)
    {
        s_probe_dropped++;
    }
}

/* Prints one line per probe request: PROBE,<rssi>,<frame as hex> */
static void probe_print_task(void *arg)
{
    /* Static: big buffers, kept off the task stack. One task only. */
    static sniff_probe_t probe;
    static char line[SNIFF_MAX_LEN * 2 + 32];

    while (1)
    {
        xQueueReceive(s_probe_queue, &probe, portMAX_DELAY);

        int pos = snprintf(line, sizeof(line), "PROBE,%d,", probe.rssi);
        for (int i = 0; i < probe.len; i++)
        {
            pos += snprintf(line + pos, sizeof(line) - pos, "%02x", probe.frame[i]);
        }
        line[pos] = '\n';
        pos++;

        fwrite(line, 1, pos, stdout);
    }
}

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

    /* About 70 characters of header + 102 values of up to 5 characters. */
    static char line[700];

    while (1)
    {
        xQueueReceive(s_queue, &path, portMAX_DELAY);

        int pos = 0;

        pos += snprintf(line + pos, sizeof(line) - pos,
                        "CSI_DATA,%lu,%" PRId64 ",%d,%d,%d,%d,%lu,%d,\"[",
                        (unsigned long)path.round,
                        path.time_us,
                        path.tx_role,
                        path.rx_role,
                        path.rssi,
                        path.noise_floor,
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

/* Handles one finished command line. */
static void run_command(const char *command)
{
    report_command_cb_t handler = s_command_handler;
    bool ok = false;

    if (handler != NULL)
    {
        ok = handler(command);
    }

    printf("%s,%s\n", ok ? "CMD_OK" : "CMD_ERR", command);
}

/* Reads characters from the UART and collects them into lines.
 * Enter (CR, LF or both) ends a line. Empty lines are ignored. */
static void command_task(void *arg)
{
    static char line[COMMAND_MAX_LEN + 1];
    int len = 0;

    while (1)
    {
        uint8_t c;
        int n = uart_read_bytes(CONFIG_ESP_CONSOLE_UART_NUM, &c, 1, portMAX_DELAY);
        if (n <= 0)
        {
            continue;
        }

        if (c == '\r' || c == '\n')
        {
            /* Remove trailing spaces */
            while (len > 0 && line[len - 1] == ' ')
            {
                len--;
            }

            if (len > 0)
            {
                line[len] = '\0';
                run_command(line);
                len = 0;
            }
        }
        else if (c == ' ' && len == 0)
        {
            /* Skip leading spaces */
        }
        else if (len < COMMAND_MAX_LEN)
        {
            line[len] = (char)tolower(c);
            len++;
        }
        /* else: line too long, extra characters are dropped */
    }
}

esp_err_t report_init(void)
{
    s_queue = xQueueCreate(REPORT_QUEUE_LEN, sizeof(sense_path_t));
    s_probe_queue = xQueueCreate(PROBE_QUEUE_LEN, sizeof(sniff_probe_t));
    if (s_queue == NULL || s_probe_queue == NULL)
    {
        return ESP_ERR_NO_MEM;
    }

    /* Console output through the interrupt-driven UART driver. */
    ESP_ERROR_CHECK(uart_driver_install(CONFIG_ESP_CONSOLE_UART_NUM, REPORT_UART_RX_BUF, REPORT_UART_TX_BUF, 0, NULL, 0));
    uart_vfs_dev_use_driver(CONFIG_ESP_CONSOLE_UART_NUM);

    xTaskCreate(print_task, "report", 4096, NULL, 4, NULL);
    xTaskCreate(probe_print_task, "report_probe", 3072, NULL, 3, NULL);

    /* Higher priority than printing, so commands are handled at once even
     * while the UART is busy with CSI lines. */
    xTaskCreate(command_task, "report_cmd", 3072, NULL, 5, NULL);

    ESP_LOGI(TAG, "reporting CSI on UART%d", CONFIG_ESP_CONSOLE_UART_NUM);

    return ESP_OK;
}
