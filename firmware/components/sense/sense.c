/*
 * sense: ESP-NOW broadcast schedule + CSI capture
 *
 * Data flow on every device:
 *
 *   1. csi_rx_cb()      Wi-Fi driver measured the CSI of a received frame.
 *                       We copy it into a small ring of recent captures.
 *
 *   2. espnow_recv_cb() An ESP-NOW frame with our packet arrived. We look up
 *                       the capture of that exact frame (same MAC, same
 *                       hardware timestamp), store it as "latest CSI from
 *                       this sender" and report it. Then we report the CSI
 *                       carried inside the packet.
 *                       A node that hears the HOST also starts its slot timer.
 *
 *   3. send_broadcast() Our slot came: we broadcast a packet with our MAC, IP
 *                       and the CSI we measured from the previous two
 *                       broadcasts.
 *
 * Timing: the HOST broadcasts every 3 * slot_ms (periodic timer).
 * NODE_n broadcasts n * slot_ms after it hears the HOST (one-shot timer).
 */

#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_err.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_now.h"
#include "esp_timer.h"
#include "esp_wifi.h"

#include "sense.h"

static const char *TAG = "sense";

#define SENSE_MAGIC     (0x5C51)
#define SENSE_VERSION   (1)

/* LLTF on the ESP32: 64 subcarriers x 2 bytes, stored in the order
 * 0, 1, ..., 31, -32, -31, ..., -1. */
#define LLTF_LEN        (128)

/* How many recent CSI captures we remember (any sender, any frame type). */
#define CAPTURE_RING    (8)

static const uint8_t BROADCAST_MAC[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

/* ------------------------------------------------------------------------ */
/* Packet format (sent over the air, so packed)                             */
/* ------------------------------------------------------------------------ */

/* CSI that the sender measured from one earlier broadcast. */
typedef struct __attribute__((packed))
{
    uint8_t valid;               /* 0 = nothing measured yet               */
    uint8_t tx_role;             /* Who sent the measured broadcast        */
    uint32_t round;              /* In which round it was sent             */
    int8_t rssi;
    int8_t noise_floor;
    uint8_t first_word_invalid;
    int8_t csi[SENSE_CSI_LEN];
} csi_record_t;

typedef struct __attribute__((packed))
{
    uint16_t magic;
    uint8_t version;
    uint8_t role;                /* Sender                                 */
    uint32_t round;              /* Round number, set by the HOST          */
    uint8_t mac[6];              /* Sender MAC                             */
    uint32_t ip;                 /* Sender IPv4 address                    */
    csi_record_t records[2];     /* [0] = two broadcasts ago, [1] = previous */
} sense_packet_t;

/* ESP-NOW v1 payload limit is 250 bytes. 52 subcarriers were chosen so that
 * two CSI records fit. */
_Static_assert(sizeof(sense_packet_t) <= ESP_NOW_MAX_DATA_LEN, "sense packet too big for ESP-NOW");

/* ------------------------------------------------------------------------ */
/* State                                                                    */
/* ------------------------------------------------------------------------ */

/* One CSI measurement copied out of the Wi-Fi driver. */
typedef struct
{
    bool used;
    uint8_t mac[6];
    uint32_t timestamp;          /* rx_ctrl.timestamp, identifies the frame */
    int8_t rssi;
    int8_t noise_floor;
    uint8_t first_word_invalid;
    int8_t csi[SENSE_CSI_LEN];
} capture_t;

static sense_config_t s_cfg;
static uint8_t s_mac[6];

static capture_t s_captures[CAPTURE_RING];
static int s_capture_next;

/* Latest CSI we measured from each device's broadcast (index = role). */
static csi_record_t s_latest[SENSE_NUM_DEVICES];

/* Current round. The HOST counts it up, nodes copy it from the HOST. */
static uint32_t s_round;

/* Frames for which no CSI capture was found (for debugging). */
static uint32_t s_csi_missing;

/* Protects s_captures, s_latest and s_round (used by the Wi-Fi task and the
 * esp_timer task). */
static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;

static esp_timer_handle_t s_timer;

/* false = don't broadcast (set by sense_set_running). */
static volatile bool s_running;

/* ------------------------------------------------------------------------ */
/* Helpers                                                                  */
/* ------------------------------------------------------------------------ */

/* Copies the 52 used LLTF subcarriers into out[], in frequency order:
 * -26..-1 (buffer subcarriers 38..63), then +1..+26 (buffer 1..26).
 * DC (0) and the guard subcarriers (27..37) are always empty. */
static void copy_used_subcarriers(const int8_t *lltf, int8_t *out)
{
    memcpy(out, &lltf[38 * 2], 26 * 2);
    memcpy(out + 26 * 2, &lltf[1 * 2], 26 * 2);
}

/* Reports one path to the path callback, if there is one. */
static void report_path(uint32_t round, uint8_t tx_role, uint8_t rx_role,
                        int8_t rssi, int8_t noise_floor, uint8_t first_word_invalid,
                        const int8_t *csi)
{
    if (s_cfg.path_cb == NULL)
    {
        return;
    }

    sense_path_t path;
    path.round = round;
    path.tx_role = tx_role;
    path.rx_role = rx_role;
    path.rssi = rssi;
    path.noise_floor = noise_floor;
    path.first_word_invalid = first_word_invalid;
    memcpy(path.csi, csi, SENSE_CSI_LEN);

    s_cfg.path_cb(&path);
}

/* ------------------------------------------------------------------------ */
/* Sending                                                                  */
/* ------------------------------------------------------------------------ */

static void send_broadcast(void)
{
    if (!s_running)
    {
        return;
    }

    /* Static: 244 bytes, keep it off the esp_timer task's stack.
     * Only the esp_timer task calls this function. */
    static sense_packet_t packet;

    /* The two roles that broadcast before us, oldest first.
     * HOST(0): NODE_1, NODE_2   NODE_1(1): NODE_2, HOST   NODE_2(2): HOST, NODE_1 */
    uint8_t two_before = (s_cfg.role + 1) % SENSE_NUM_DEVICES;
    uint8_t previous = (s_cfg.role + 2) % SENSE_NUM_DEVICES;

    taskENTER_CRITICAL(&s_lock);
    if (s_cfg.role == SENSE_ROLE_HOST)
    {
        s_round++;
    }
    packet.round = s_round;
    packet.records[0] = s_latest[two_before];
    packet.records[1] = s_latest[previous];
    taskEXIT_CRITICAL(&s_lock);

    packet.magic = SENSE_MAGIC;
    packet.version = SENSE_VERSION;
    packet.role = s_cfg.role;
    memcpy(packet.mac, s_mac, 6);
    packet.ip = s_cfg.ip;

    esp_err_t err = esp_now_send(BROADCAST_MAC, (const uint8_t *)&packet, sizeof(packet));
    if (err != ESP_OK)
    {
        ESP_LOGW(TAG, "esp_now_send failed: %s", esp_err_to_name(err));
    }

    /* Status line every 1000 rounds (host) to show the link is alive. */
    if (s_cfg.role == SENSE_ROLE_HOST && (packet.round % 1000) == 0)
    {
        ESP_LOGI(TAG, "round %lu, frames without CSI so far: %lu",
                 (unsigned long)packet.round, (unsigned long)s_csi_missing);
    }
}

/* Time between two HOST broadcasts. */
static uint64_t round_period_us(void)
{
    return (uint64_t)SENSE_NUM_DEVICES * s_cfg.slot_ms * 1000;
}

/* esp_timer callback: our slot has come. */
static void slot_timer_cb(void *arg)
{
    send_broadcast();
}

/* ------------------------------------------------------------------------ */
/* Receiving                                                                */
/* ------------------------------------------------------------------------ */

/* Wi-Fi driver callback: CSI of a received frame. Runs in the Wi-Fi task. */
static void csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    if (info == NULL || info->buf == NULL || info->len < LLTF_LEN)
    {
        return;
    }

    taskENTER_CRITICAL(&s_lock);

    capture_t *cap = &s_captures[s_capture_next];
    s_capture_next = (s_capture_next + 1) % CAPTURE_RING;

    cap->used = true;
    memcpy(cap->mac, info->mac, 6);
    cap->timestamp = info->rx_ctrl.timestamp;
    cap->rssi = info->rx_ctrl.rssi;
    cap->noise_floor = info->rx_ctrl.noise_floor;
    cap->first_word_invalid = info->first_word_invalid ? 1 : 0;
    copy_used_subcarriers(info->buf, cap->csi);

    taskEXIT_CRITICAL(&s_lock);
}

/* ESP-NOW callback: a packet arrived. Runs in the Wi-Fi task. */
static void espnow_recv_cb(const esp_now_recv_info_t *info, const uint8_t *data, int len)
{
    if (info == NULL || data == NULL || len != sizeof(sense_packet_t))
    {
        return;
    }

    /* Copy out: the received data has no alignment guarantee. Static to keep
     * it off the Wi-Fi task's stack; only the Wi-Fi task runs this. */
    static sense_packet_t packet;
    memcpy(&packet, data, sizeof(packet));

    if (packet.magic != SENSE_MAGIC || packet.version != SENSE_VERSION)
    {
        return;
    }
    if (packet.role >= SENSE_NUM_DEVICES || packet.role == s_cfg.role)
    {
        return;
    }

    uint8_t tx = packet.role;
    uint8_t me = s_cfg.role;

    /* 1. A node that hears the HOST: take over the round number and start
     *    the timer for our own slot. Done first to keep the timing tight. */
    if (me != SENSE_ROLE_HOST && tx == SENSE_ROLE_HOST && s_running)
    {
        taskENTER_CRITICAL(&s_lock);
        s_round = packet.round;
        taskEXIT_CRITICAL(&s_lock);

        esp_timer_stop(s_timer);   /* Error if not running: that's fine */
        esp_timer_start_once(s_timer, (uint64_t)me * s_cfg.slot_ms * 1000);
    }

    /* 2. Find the CSI of this exact frame: same sender MAC and same
     *    hardware receive timestamp. */
    bool found = false;
    csi_record_t direct = {0};

    taskENTER_CRITICAL(&s_lock);
    for (int i = 0; i < CAPTURE_RING; i++)
    {
        capture_t *cap = &s_captures[i];
        if (cap->used
            && cap->timestamp == info->rx_ctrl->timestamp
            && memcmp(cap->mac, info->src_addr, 6) == 0)
        {
            direct.valid = 1;
            direct.tx_role = tx;
            direct.round = packet.round;
            direct.rssi = cap->rssi;
            direct.noise_floor = cap->noise_floor;
            direct.first_word_invalid = cap->first_word_invalid;
            memcpy(direct.csi, cap->csi, SENSE_CSI_LEN);

            s_latest[tx] = direct;
            cap->used = false;
            found = true;
            break;
        }
    }
    if (!found)
    {
        s_csi_missing++;
    }
    taskEXIT_CRITICAL(&s_lock);

    /* 3. Report the path we measured ourselves: tx -> me. */
    if (found)
    {
        report_path(direct.round, tx, me, direct.rssi, direct.noise_floor,
                    direct.first_word_invalid, direct.csi);
    }

    /* 4. Report the paths the sender measured: record.tx_role -> tx.
     *    (Paths where we are the receiver never appear here: those we
     *    measured ourselves in step 2.) */
    for (int i = 0; i < 2; i++)
    {
        csi_record_t *rec = &packet.records[i];
        if (rec->valid && rec->tx_role < SENSE_NUM_DEVICES && rec->tx_role != tx)
        {
            report_path(rec->round, rec->tx_role, tx, rec->rssi, rec->noise_floor,
                        rec->first_word_invalid, rec->csi);
        }
    }
}

/* ------------------------------------------------------------------------ */
/* Setup                                                                    */
/* ------------------------------------------------------------------------ */

static esp_err_t csi_init(void)
{
    /* Only LLTF: present in every OFDM frame, 64 subcarriers.
     * channel_filter_en off: raw, unsmoothed channel. */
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

    return ESP_OK;
}

static esp_err_t espnow_init(void)
{
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_recv_cb(espnow_recv_cb));

    /* Broadcast "peer", on the current channel of our interface. */
    esp_now_peer_info_t peer = {0};
    memcpy(peer.peer_addr, BROADCAST_MAC, 6);
    peer.channel = 0;
    peer.ifidx = s_cfg.wifi_if;
    peer.encrypt = false;
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));

    /* ESP-NOW sends at 1 Mbps (802.11b) by default, and 11b frames have no
     * LLTF, so no usable CSI. Send at HT20 MCS0 (OFDM) instead. */
    esp_now_rate_config_t rate = {
        .phymode = WIFI_PHY_MODE_HT20,
        .rate = WIFI_PHY_RATE_MCS0_LGI,
        .ersu = false,
        .dcm = false,
    };
    ESP_ERROR_CHECK(esp_now_set_peer_rate_config(BROADCAST_MAC, &rate));

    return ESP_OK;
}

esp_err_t sense_start(const sense_config_t *cfg)
{
    if (cfg == NULL || cfg->role >= SENSE_NUM_DEVICES || cfg->slot_ms == 0)
    {
        return ESP_ERR_INVALID_ARG;
    }

    s_cfg = *cfg;
    s_running = cfg->start_running;
    s_round = 0;
    s_capture_next = 0;
    memset(s_captures, 0, sizeof(s_captures));
    memset(s_latest, 0, sizeof(s_latest));

    ESP_ERROR_CHECK(esp_wifi_get_mac(s_cfg.wifi_if, s_mac));

    ESP_ERROR_CHECK(csi_init());
    ESP_ERROR_CHECK(espnow_init());

    esp_timer_create_args_t timer_args = {
        .callback = slot_timer_cb,
        .arg = NULL,
        .name = "sense_slot",
    };
    ESP_ERROR_CHECK(esp_timer_create(&timer_args, &s_timer));

    /* The HOST starts every round; nodes wait for the HOST's broadcast. */
    if (s_cfg.role == SENSE_ROLE_HOST && s_running)
    {
        ESP_ERROR_CHECK(esp_timer_start_periodic(s_timer, round_period_us()));
    }

    ESP_LOGI(TAG, "role %d (" MACSTR "), slot %lu ms, round %lu ms, %s",
             s_cfg.role, MAC2STR(s_mac),
             (unsigned long)s_cfg.slot_ms,
             (unsigned long)(SENSE_NUM_DEVICES * s_cfg.slot_ms),
             s_running ? "running" : "stopped (waiting for start)");

    return ESP_OK;
}

esp_err_t sense_set_running(bool running)
{
    if (s_timer == NULL)
    {
        return ESP_ERR_INVALID_STATE;   /* sense_start() not called yet */
    }
    if (running == s_running)
    {
        return ESP_OK;                  /* Already in that state */
    }

    s_running = running;

    if (s_cfg.role == SENSE_ROLE_HOST)
    {
        if (running)
        {
            return esp_timer_start_periodic(s_timer, round_period_us());
        }
        return esp_timer_stop(s_timer);
    }

    /* Node: cancel a slot that is already scheduled. When running again,
     * the next HOST broadcast schedules the slot. */
    if (!running)
    {
        esp_timer_stop(s_timer);        /* Error if not scheduled: fine */
    }
    return ESP_OK;
}

bool sense_is_running(void)
{
    return s_running;
}

uint32_t sense_get_round(void)
{
    taskENTER_CRITICAL(&s_lock);
    uint32_t round = s_round;
    taskEXIT_CRITICAL(&s_lock);
    return round;
}
