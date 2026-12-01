/*
 * CSI host (soft-AP)
 *
 * How it works:
 *   1. The ESP32 starts as a Wi-Fi access point.
 *   2. When a client connects and gets an IP address, the host starts
 *      pinging it every ping_interval_ms.
 *   3. Every ping reply is a frame the host receives, so the Wi-Fi driver
 *      measures its CSI and calls csi_rx_cb().
 *   4. csi_rx_cb() runs inside the Wi-Fi driver task, so it only copies the
 *      data into a queue. A separate task (csi_print_task) formats the data
 *      and prints it on the serial port.
 *
 * Output line format is described in host.h.
 */

#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"

#include "esp_err.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "ping/ping_sock.h"
#include "driver/uart.h"
#include "driver/uart_vfs.h"

#include "host.h"

static const char *TAG = "host";

/* Largest CSI buffer on the ESP32: LLTF (128 bytes) + HT-LTF at 40 MHz
 * (256 bytes). STBC frames could be longer; those are cut to this size. */
#define CSI_MAX_LEN (384)

/* How many CSI packets can wait for printing. When the serial port is too
 * slow, the queue fills up and new packets are dropped (and counted). */
#define CSI_QUEUE_LEN (32)

/* One CSI measurement, copied out of the Wi-Fi driver. */
typedef struct csi_packet
{
    int slot;
    uint8_t mac[6];
    wifi_pkt_rx_ctrl_t rx_ctrl;
    bool first_word_invalid;
    uint16_t len;
    int8_t buf[CSI_MAX_LEN];
} csi_packet_t;

/* One connected client. */
typedef struct client
{
    bool used;
    uint8_t mac[6];
    esp_ping_handle_t ping;   /* NULL until the client has an IP address */
} client_t;

static host_config_t s_cfg;
static client_t s_clients[HOST_MAX_CLIENTS_LIMIT];

/* The client table is written by the event handler and read by the CSI
 * callback (different tasks), so access is protected with a spinlock. */
static portMUX_TYPE s_clients_lock = portMUX_INITIALIZER_UNLOCKED;

static QueueHandle_t s_csi_queue;
static volatile uint32_t s_dropped;

/* ------------------------------------------------------------------------ */
/* Client table                                                              */
/* ------------------------------------------------------------------------ */

/* Returns the slot of a client with this MAC, or -1 if not found. */
static int client_find(const uint8_t mac[6])
{
    int slot = -1;

    taskENTER_CRITICAL(&s_clients_lock);
    for (int i = 0; i < s_cfg.max_clients; i++)
    {
        if (s_clients[i].used && memcmp(s_clients[i].mac, mac, 6) == 0)
        {
            slot = i;
            break;
        }
    }
    taskEXIT_CRITICAL(&s_clients_lock);

    return slot;
}

/* Puts the client in the first free slot. Returns the slot or -1 if full. */
static int client_add(const uint8_t mac[6])
{
    int slot = client_find(mac);
    if (slot >= 0)
    {
        return slot;
    }

    taskENTER_CRITICAL(&s_clients_lock);
    for (int i = 0; i < s_cfg.max_clients; i++)
    {
        if (!s_clients[i].used)
        {
            s_clients[i].used = true;
            memcpy(s_clients[i].mac, mac, 6);
            s_clients[i].ping = NULL;
            slot = i;
            break;
        }
    }
    taskEXIT_CRITICAL(&s_clients_lock);

    return slot;
}

/* Stops pinging the client in this slot (if a ping session exists). */
static void client_stop_ping(int slot)
{
    if (s_clients[slot].ping != NULL)
    {
        esp_ping_stop(s_clients[slot].ping);
        esp_ping_delete_session(s_clients[slot].ping);
        s_clients[slot].ping = NULL;
    }
}

static void client_remove(int slot)
{
    client_stop_ping(slot);

    taskENTER_CRITICAL(&s_clients_lock);
    s_clients[slot].used = false;
    memset(s_clients[slot].mac, 0, 6);
    taskEXIT_CRITICAL(&s_clients_lock);
}

/* Starts an endless ping session to the client's IP address. */
static void client_start_ping(int slot, esp_ip4_addr_t ip)
{
    /* If the client got a new IP (DHCP renew), restart the session. */
    client_stop_ping(slot);

    esp_ping_config_t ping_cfg = ESP_PING_DEFAULT_CONFIG();
    ip_addr_set_ip4_u32(&ping_cfg.target_addr, ip.addr);
    ping_cfg.count = ESP_PING_COUNT_INFINITE;
    ping_cfg.interval_ms = s_cfg.ping_interval_ms;
    ping_cfg.timeout_ms = 1000;
    ping_cfg.data_size = 32;

    /* We don't need ping results, only the reply frames, so no callbacks. */
    esp_ping_callbacks_t cbs = {0};

    esp_err_t err = esp_ping_new_session(&ping_cfg, &cbs, &s_clients[slot].ping);
    if (err != ESP_OK)
    {
        ESP_LOGE(TAG, "Slot %d: could not create ping session (%s)", slot, esp_err_to_name(err));
        s_clients[slot].ping = NULL;
        return;
    }

    esp_ping_start(s_clients[slot].ping);
    ESP_LOGI(TAG, "Slot %d: pinging " IPSTR " every %lu ms",
             slot, IP2STR(&ip), (unsigned long)s_cfg.ping_interval_ms);
}

/* ------------------------------------------------------------------------ */
/* Wi-Fi / IP events                                                         */
/* ------------------------------------------------------------------------ */

static void event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STACONNECTED)
    {
        wifi_event_ap_staconnected_t *event = (wifi_event_ap_staconnected_t *)data;
        int slot = client_add(event->mac);

        if (slot < 0)
        {
            ESP_LOGW(TAG, MACSTR " connected, but the client table is full", MAC2STR(event->mac));
        }
        else
        {
            ESP_LOGI(TAG, "Slot %d: " MACSTR " connected", slot, MAC2STR(event->mac));
        }
    }
    else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STADISCONNECTED)
    {
        wifi_event_ap_stadisconnected_t *event = (wifi_event_ap_stadisconnected_t *)data;
        int slot = client_find(event->mac);

        if (slot >= 0)
        {
            client_remove(slot);
            ESP_LOGI(TAG, "Slot %d: " MACSTR " disconnected", slot, MAC2STR(event->mac));
        }
    }
    else if (base == IP_EVENT && id == IP_EVENT_AP_STAIPASSIGNED)
    {
        ip_event_ap_staipassigned_t *event = (ip_event_ap_staipassigned_t *)data;
        int slot = client_add(event->mac);

        if (slot >= 0)
        {
            client_start_ping(slot, event->ip);
        }
    }
}

/* ------------------------------------------------------------------------ */
/* CSI                                                                       */
/* ------------------------------------------------------------------------ */

/* Called by the Wi-Fi driver for every received frame that has CSI.
 * Runs in the Wi-Fi task: keep it short, no printing here. */
static void csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    if (info == NULL || info->buf == NULL)
    {
        return;
    }

    /* Ignore frames from devices that aren't our clients
     * (e.g. beacons from other networks). */
    int slot = client_find(info->mac);
    if (slot < 0)
    {
        return;
    }

    /* Static to keep it off the Wi-Fi task's stack. Safe because the driver
     * calls this function from one task only. */
    static csi_packet_t packet;

    packet.slot = slot;
    memcpy(packet.mac, info->mac, 6);
    packet.rx_ctrl = info->rx_ctrl;
    packet.first_word_invalid = info->first_word_invalid;

    packet.len = info->len;
    if (packet.len > CSI_MAX_LEN)
    {
        packet.len = CSI_MAX_LEN;
    }
    memcpy(packet.buf, info->buf, packet.len);

    /* Don't wait: if the queue is full, drop the packet and count it. */
    if (xQueueSend(s_csi_queue, &packet, 0) != pdTRUE)
    {
        s_dropped++;
    }
}

/* Takes packets from the queue and prints one line per packet. */
static void csi_print_task(void *arg)
{
    static csi_packet_t packet;

    /* Worst case: about 70 characters of header + 384 values of up to
     * 5 characters each ("-128,"). */
    static char line[2200];

    while (1)
    {
        xQueueReceive(s_csi_queue, &packet, portMAX_DELAY);

        wifi_pkt_rx_ctrl_t *rx = &packet.rx_ctrl;
        int pos = 0;

        pos += snprintf(line + pos, sizeof(line) - pos,
                        "CSI_DATA,%d," MACSTR ",%d,%d,%d,%d,%d,%d,%d,%d,%lu,%d,%lu,%d,\"[",
                        packet.slot,
                        MAC2STR(packet.mac),
                        rx->rssi,
                        rx->noise_floor,
                        rx->rate,
                        rx->sig_mode,
                        rx->mcs,
                        rx->cwb,
                        rx->channel,
                        rx->secondary_channel,
                        (unsigned long)rx->timestamp,
                        packet.first_word_invalid ? 1 : 0,
                        (unsigned long)s_dropped,
                        packet.len);

        for (int i = 0; i < packet.len; i++)
        {
            if (i > 0)
            {
                line[pos] = ',';
                pos++;
            }
            pos += snprintf(line + pos, sizeof(line) - pos, "%d", packet.buf[i]);
        }

        pos += snprintf(line + pos, sizeof(line) - pos, "]\"\n");

        fwrite(line, 1, pos, stdout);
    }
}

static esp_err_t csi_init(void)
{
    s_csi_queue = xQueueCreate(CSI_QUEUE_LEN, sizeof(csi_packet_t));
    if (s_csi_queue == NULL)
    {
        return ESP_ERR_NO_MEM;
    }

    /* Which parts of the frame to measure:
     *   LLTF   - legacy training field, present in every OFDM frame,
     *            64 subcarriers = 128 bytes.
     *   HT-LTF - 11n training field, only in HT frames. At HT20 it is another
     *            64 subcarriers (128 bytes). Disabled to halve the output
     *            size; set htltf_en = true if you want it.
     * channel_filter_en is off so we get the raw, unsmoothed channel. */
    wifi_csi_config_t csi_cfg = {
        .lltf_en = true,
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = false,
        .channel_filter_en = false,
        .manu_scale = false,
        .shift = 0,
    };

    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi_cfg));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_rx_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));

    xTaskCreate(csi_print_task, "csi_print", 4096, NULL, 4, NULL);

    return ESP_OK;
}

/* ------------------------------------------------------------------------ */
/* Public                                                                    */
/* ------------------------------------------------------------------------ */

esp_err_t host_init(host_config_t *cfg)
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
    if (cfg->max_clients < 1 || cfg->max_clients > HOST_MAX_CLIENTS_LIMIT)
    {
        ESP_LOGE(TAG, "max_clients must be 1..%d", HOST_MAX_CLIENTS_LIMIT);
        return ESP_ERR_INVALID_ARG;
    }

    s_cfg = *cfg;
    memset(s_clients, 0, sizeof(s_clients));

    /* NVS is required by the Wi-Fi driver to store calibration data. */
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND)
    {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    /* Network interface + default event loop (the AP's DHCP server runs here). */
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_ap();

    /* Wi-Fi driver. CSI must also be enabled in menuconfig
     * (CONFIG_ESP_WIFI_CSI_ENABLED), otherwise esp_wifi_set_csi() fails. */
    wifi_init_config_t wifi_init_cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&wifi_init_cfg));
    
    uart_driver_install(CONFIG_ESP_CONSOLE_UART_NUM, 256, 8192, 0, NULL, 0);
    uart_vfs_dev_use_driver(CONFIG_ESP_CONSOLE_UART_NUM);   

    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_AP_STACONNECTED, event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_AP_STADISCONNECTED, event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_AP_STAIPASSIGNED, event_handler, NULL));

    /* Access point settings. */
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
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_AP, cfg->bandwidth));
    ESP_ERROR_CHECK(esp_wifi_start());

    /* No power saving: we want the radio listening all the time. */
    esp_wifi_set_ps(WIFI_PS_NONE);

    ESP_ERROR_CHECK(csi_init());

    ESP_LOGI(TAG, "AP \"%s\" started on channel %d (%s), up to %d clients",
             cfg->ssid, cfg->channel,
             cfg->bandwidth == WIFI_BW_HT40 ? "HT40" : "HT20",
             cfg->max_clients);

    return ESP_OK;
}
