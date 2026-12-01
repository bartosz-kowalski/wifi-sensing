/*
 * sense: ESP-NOW broadcast schedule + CSI capture
 *
 * Data flow on every device:
 *
 *   1. csi_rx_cb()      Wi-Fi driver measured the CSI of a received frame.
 *                       We copy it, with the local receive time, into a
 *                       small ring of recent captures.
 *
 *   2. espnow_recv_cb() An ESP-NOW frame with our packet arrived. We look up
 *                       the capture of that exact frame (same MAC, same
 *                       hardware timestamp), store it as "latest CSI from
 *                       this sender" and report it. Then we report the CSI
 *                       carried inside the packet.
 *                       A node that hears the HOST also updates its clock
 *                       offset and starts its slot timer.
 *
 *   3. send_broadcast() Our slot came: we broadcast a packet with our MAC, IP,
 *                       send time and the CSI we measured from the previous
 *                       two broadcasts.
 *
 * Timing: the HOST broadcasts every 3 * slot_ms (periodic timer).
 * NODE_n broadcasts n * slot_ms after it hears the HOST (one-shot timer).
 *
 * Time: all timestamps are on the HOST's clock (microseconds since the HOST
 * booted). Every HOST packet carries its send time; a node keeps
 *     offset = host send time - local receive time
 * and converts its own times with host_time = local_time + offset.
 * The error is the HOST's transmit delay (typically well under 1 ms).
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
#define SENSE_VERSION   (2)

/* LLTF on the ESP32: 64 subcarriers x 2 bytes, stored in the order
 * 0, 1, ..., 31, -32, -31, ..., -1. */
#define LLTF_LEN        (128)

/* How many recent CSI captures we remember (any sender, any frame type). */
#define CAPTURE_RING    (8)

/* tx_role value of an empty record. */
#define NO_ROLE         (0xFF)

static const uint8_t BROADCAST_MAC[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

/* ------------------------------------------------------------------------ */
/* Packet format (sent over the air, so packed)                             */
/* ------------------------------------------------------------------------ */

/* CSI that the sender measured from one earlier broadcast. */
typedef struct __attribute__((packed))
{
    uint8_t tx_role;             /* Who sent the measured broadcast, NO_ROLE = empty */
    uint8_t rounds_ago;          /* Its round = packet.round - rounds_ago  */
    int8_t rssi;
    int8_t noise_floor;
    uint32_t age_us;             /* Measured at packet.time_us - age_us    */
    int8_t csi[SENSE_CSI_LEN];
} csi_record_t;

typedef struct __attribute__((packed))
{
    uint16_t magic;
    uint8_t version;
    uint8_t role;                /* Sender                                 */
    uint32_t round;              /* Round number, set by the HOST          */
    uint64_t time_us;            /* Send time, HOST clock                  */
    uint8_t mac[6];              /* Sender MAC                             */
    uint32_t ip;                 /* Sender IPv4 address                    */
    csi_record_t records[2];     /* [0] = two broadcasts ago, [1] = previous */
} sense_packet_t;

/* ESP-NOW v1 payload limit is 250 bytes. */
_Static_assert(sizeof(sense_packet_t) <= ESP_NOW_MAX_DATA_LEN, "sense packet too big for ESP-NOW");

/* ------------------------------------------------------------------------ */
/* State                                                                    */
/* ------------------------------------------------------------------------ */

/* One CSI measurement copied out of the Wi-Fi driver. */
typedef struct
{
    bool used;
    uint8_t mac[6];
    uint32_t hw_timestamp;       /* rx_ctrl.timestamp, identifies the frame */
    int64_t local_us;            /* esp_timer time when it was captured    */
    int8_t rssi;
    int8_t noise_floor;
    int8_t csi[SENSE_CSI_LEN];
} capture_t;

/* Latest CSI we measured from one device's broadcast. */
typedef struct
{
    bool valid;
    uint32_t round;
    int64_t time_us;             /* HOST clock                             */
    int8_t rssi;
    int8_t noise_floor;
    int8_t csi[SENSE_CSI_LEN];
} measurement_t;

static sense_config_t s_cfg;
static uint8_t s_mac[6];

static capture_t s_captures[CAPTURE_RING];
static int s_capture_next;

/* Latest measurement of each device's broadcast (index = role). */
static measurement_t s_latest[SENSE_NUM_DEVICES];

/* Current round. The HOST counts it up, nodes copy it from the HOST. */
static uint32_t s_round;

/* host_time = local_time + s_clock_offset (0 on the HOST). */
static int64_t s_clock_offset;

/* Clock offset filter: the largest of the last OFFSET_WINDOW samples.
 * Delays only ever make a sample too small, so the largest is the best. */
#define OFFSET_WINDOW    (32)          /* ~2 s of HOST broadcasts            */
#define OFFSET_RESET_US  (100000)      /* Jump > 100 ms: HOST restarted      */

static int64_t s_offset_samples[OFFSET_WINDOW];
static int s_offset_count;             /* How many entries are filled        */
static int s_offset_next;              /* Where the next sample goes         */

/* Callback delay filter: smallest (callback time - hardware time) of the
 * last CB_WINDOW frames. The difference is a constant plus the callback
 * delay; the smallest one has (almost) no delay. */
#define CB_WINDOW  (64)

static uint32_t s_cb_samples[CB_WINDOW];
static int s_cb_count;
static int s_cb_next;

/* Frames for which no CSI capture was found (for debugging). */
static uint32_t s_csi_missing;

/* Protects s_captures, s_latest, s_round and s_clock_offset (used by the
 * Wi-Fi task and the esp_timer task). */
static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;

static esp_timer_handle_t s_timer;

/* false = don't broadcast (set by sense_set_running). */
static volatile bool s_running;

/* Last round reported per path [tx][rx], to skip repeats. A device that
 * misses a broadcast sends its old measurement again in the next packet. */
static bool s_reported_any[SENSE_NUM_DEVICES][SENSE_NUM_DEVICES];
static uint32_t s_reported_round[SENSE_NUM_DEVICES][SENSE_NUM_DEVICES];

/* ------------------------------------------------------------------------ */
/* Helpers                                                                  */
/* ------------------------------------------------------------------------ */

/* Copies the 51 usable LLTF subcarriers into out[], in frequency order:
 *   -26..-1  = buffer subcarriers 38..63
 *   +2..+26  = buffer subcarriers 2..26
 * Left out: DC (0), the guard band (27..37) and +1, which sits in the
 * buffer's first 4 bytes that the ESP32 marks as invalid
 * (first_word_invalid; it always reads 17,0). */
static void copy_used_subcarriers(const int8_t *lltf, int8_t *out)
{
    memcpy(out, &lltf[38 * 2], 26 * 2);
    memcpy(out + 26 * 2, &lltf[2 * 2], 25 * 2);
}

/* Adds one offset sample and returns the largest sample in the window.
 * Called only from the Wi-Fi task. */
static int64_t offset_filter_add(int64_t sample)
{
    /* A big jump means the HOST restarted: forget the old samples. */
    int64_t jump = sample - s_clock_offset;
    if (jump < 0)
    {
        jump = -jump;
    }
    if (s_offset_count > 0 && jump > OFFSET_RESET_US)
    {
        s_offset_count = 0;
        s_offset_next = 0;
    }

    s_offset_samples[s_offset_next] = sample;
    s_offset_next = (s_offset_next + 1) % OFFSET_WINDOW;
    if (s_offset_count < OFFSET_WINDOW)
    {
        s_offset_count++;
    }

    int64_t best = s_offset_samples[0];
    for (int i = 1; i < s_offset_count; i++)
    {
        if (s_offset_samples[i] > best)
        {
            best = s_offset_samples[i];
        }
    }
    return best;
}

/* Adds one sample and returns the smallest in the window.
 * Called only from the Wi-Fi task. */
static uint32_t cb_delay_filter_add(uint32_t sample)
{
    s_cb_samples[s_cb_next] = sample;
    s_cb_next = (s_cb_next + 1) % CB_WINDOW;
    if (s_cb_count < CB_WINDOW)
    {
        s_cb_count++;
    }

    uint32_t smallest = s_cb_samples[0];
    for (int i = 1; i < s_cb_count; i++)
    {
        if (s_cb_samples[i] < smallest)
        {
            smallest = s_cb_samples[i];
        }
    }
    return smallest;
}

/* Current time on the HOST clock. */
static int64_t host_time_now(void)
{
    taskENTER_CRITICAL(&s_lock);
    int64_t offset = s_clock_offset;
    taskEXIT_CRITICAL(&s_lock);

    return esp_timer_get_time() + offset;
}

/* Reports one path to the path callback, unless this exact path and round
 * was already reported. Called only from the Wi-Fi task. */
static void report_path(uint32_t round, int64_t time_us, uint8_t tx_role, uint8_t rx_role,
                        int8_t rssi, int8_t noise_floor, const int8_t *csi)
{
    if (s_cfg.path_cb == NULL)
    {
        return;
    }
    if (tx_role >= SENSE_NUM_DEVICES || rx_role >= SENSE_NUM_DEVICES)
    {
        return;
    }

    /* Repeat of the last reported round on this path: skip. */
    if (s_reported_any[tx_role][rx_role] && s_reported_round[tx_role][rx_role] == round)
    {
        return;
    }
    s_reported_any[tx_role][rx_role] = true;
    s_reported_round[tx_role][rx_role] = round;

    /* Static: keep it off the Wi-Fi task's stack. Only the Wi-Fi task
     * calls this function. */
    static sense_path_t path;
    path.round = round;
    path.time_us = time_us;
    path.tx_role = tx_role;
    path.rx_role = rx_role;
    path.rssi = rssi;
    path.noise_floor = noise_floor;
    memcpy(path.csi, csi, SENSE_CSI_LEN);

    s_cfg.path_cb(&path);
}

/* Fills one packet record from our latest measurement of `role`. */
static void fill_record(csi_record_t *rec, uint8_t role, uint32_t packet_round, int64_t packet_time)
{
    const measurement_t *m = &s_latest[role];

    memset(rec, 0, sizeof(*rec));
    rec->tx_role = NO_ROLE;

    if (!m->valid)
    {
        return;
    }

    uint32_t rounds_ago = packet_round - m->round;
    int64_t age = packet_time - m->time_us;

    /* Too old to describe in the record fields: leave it empty. */
    if (rounds_ago > 255 || age < 0 || age > UINT32_MAX)
    {
        return;
    }

    rec->tx_role = role;
    rec->rounds_ago = (uint8_t)rounds_ago;
    rec->rssi = m->rssi;
    rec->noise_floor = m->noise_floor;
    rec->age_us = (uint32_t)age;
    memcpy(rec->csi, m->csi, SENSE_CSI_LEN);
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

    /* Static: 246 bytes, keep it off the esp_timer task's stack.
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
    int64_t now = esp_timer_get_time() + s_clock_offset;
    packet.time_us = (uint64_t)now;
    fill_record(&packet.records[0], two_before, packet.round, now);
    fill_record(&packet.records[1], previous, packet.round, now);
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

    int64_t now = esp_timer_get_time();

    taskENTER_CRITICAL(&s_lock);

    capture_t *cap = &s_captures[s_capture_next];
    s_capture_next = (s_capture_next + 1) % CAPTURE_RING;

    cap->used = true;
    memcpy(cap->mac, info->mac, 6);
    cap->hw_timestamp = info->rx_ctrl.timestamp;
    /* Callback time minus hardware receive time. 32-bit unsigned maths
     * keeps this correct when the hardware counter wraps (every ~71 min). */
    uint32_t raw = (uint32_t)now - info->rx_ctrl.timestamp;
    uint32_t base = cb_delay_filter_add(raw);

    /* Remove the extra delay this callback had compared to the fastest one. */
    cap->local_us = now - (int64_t)(raw - base);
    cap->rssi = info->rx_ctrl.rssi;
    cap->noise_floor = info->rx_ctrl.noise_floor;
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

    int64_t local_now = esp_timer_get_time();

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

        /* 1. Find the CSI of this exact frame: same sender MAC and same
     *    hardware receive timestamp. Its local_us is the earliest time we
     *    know of that this frame arrived. */
    static measurement_t direct;
    bool found = false;
    int64_t rx_local_us = local_now;   /* Fallback if there is no capture */

    taskENTER_CRITICAL(&s_lock);
    for (int i = 0; i < CAPTURE_RING; i++)
    {
        capture_t *cap = &s_captures[i];
        if (cap->used
            && cap->hw_timestamp == info->rx_ctrl->timestamp
            && memcmp(cap->mac, info->src_addr, 6) == 0)
        {
            rx_local_us = cap->local_us;

            direct.valid = true;
            direct.round = packet.round;
            direct.rssi = cap->rssi;
            direct.noise_floor = cap->noise_floor;
            memcpy(direct.csi, cap->csi, SENSE_CSI_LEN);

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

    /* 2. A node that hears the HOST: update the clock offset, take over
     *    the round number and start the timer for our own slot. */
    if (me != SENSE_ROLE_HOST && tx == SENSE_ROLE_HOST)
    {
        int64_t offset = offset_filter_add((int64_t)packet.time_us - rx_local_us);

        taskENTER_CRITICAL(&s_lock);
        s_round = packet.round;
        s_clock_offset = offset;
        taskEXIT_CRITICAL(&s_lock);

        if (s_running)
        {
            esp_timer_stop(s_timer);   /* Error if not running: that's fine */
            esp_timer_start_once(s_timer, (uint64_t)me * s_cfg.slot_ms * 1000);
        }
    }

    /* 3. Our own measurement of this frame (tx -> me), with the updated
     *    clock, and report it. */
    if (found)
    {
        taskENTER_CRITICAL(&s_lock);
        direct.time_us = rx_local_us + s_clock_offset;
        s_latest[tx] = direct;
        taskEXIT_CRITICAL(&s_lock);

        report_path(direct.round, direct.time_us, tx, me,
                    direct.rssi, direct.noise_floor, direct.csi);
    }

    /* 4. Report the paths the sender measured: record.tx_role -> tx.
     *    (Paths where we are the receiver never appear here: those we
     *    measured ourselves in step 2.) */
    for (int i = 0; i < 2; i++)
    {
        csi_record_t *rec = &packet.records[i];
        if (rec->tx_role < SENSE_NUM_DEVICES && rec->tx_role != tx)
        {
            uint32_t round = packet.round - rec->rounds_ago;
            int64_t time_us = (int64_t)packet.time_us - rec->age_us;

            report_path(round, time_us, rec->tx_role, tx,
                        rec->rssi, rec->noise_floor, rec->csi);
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
    s_clock_offset = 0;
    s_offset_count = 0;
    s_offset_next = 0;
    s_capture_next = 0;
    memset(s_captures, 0, sizeof(s_captures));
    memset(s_latest, 0, sizeof(s_latest));
    memset(s_reported_any, 0, sizeof(s_reported_any));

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

int64_t sense_get_time_us(void)
{
    return host_time_now();
}
