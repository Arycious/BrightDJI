/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * n3_crt.h — Zero-Flip Single-Surface CRT Front-Buffer Beam-Racing State Machine
 * for DJI Goggles N3 (`LOW_LATENCY_CRT`, v0.6.3-better-n3.6).
 *
 * Pure C header (no OS/HAL dependencies) so host unit tests (`test_n3_beam.c`,
 * `tests/test_analog_crt_mode.py`) can exhaustively verify buffer pinning,
 * NBUFS wraparound safety, UV-neutral fast-mono tracking, and NTSC/PAL CRT phase windows.
 *
 * Physics & Safety:
 * - VIDEO0 scans its active uncached ION NV12 buffer continuously on every refresh
 *   without copying it, and holds that buffer until a newer `disp_push` replaces it.
 * - Pinning ONE active ION front-buffer eliminates:
 *     1. `BEAM_LATCH_US` (1.25 ms VSYNC push-latch deadline),
 *     2. `BEAM_CUT` (waiting for 128 camera lines / 8.1 ms before pushing),
 *     3. Double-buffer queue stalls (`BEAM_QUEUE`).
 * - With the LCD locked to 59.94006 Hz (NTSC, 16683 us) or 50.00000 Hz (PAL, 20000 us)
 *   at ~4.8-5.2 ms behind camera line 0 (`N3_CRT_*_TARGET_US` after prior field end),
 *   newly decoded 7-strip micro-strips (starting with a 24-line Strip 0 = 1.53 ms!)
 *   are scaled directly into the active ION front-buffer ahead of the LCD scan beam.
 * - Any menu open, warning card, HUD overlay, weak-signal fallback, stale signal, clip
 *   playback, or LCD timing quiet window immediately unpins `front_slot` and allocates
 *   a non-colliding `NBUFS` slot (`n3_crt_avoid_pinned_seq`) so VIDEO0 swaps tear-free
 *   on the next VSYNC and recycles the former front buffer cleanly.
 */
#ifndef N3_CRT_H
#define N3_CRT_H

#include <stdint.h>

#define N3_CRT_NTSC_PERIOD_US 16683u
#define N3_CRT_PAL_PERIOD_US  20000u

/* Target `(t_vsync - t_field_end) mod period` in microseconds:
 * - NTSC active field = 240 * 63.556 us = 15253 us, VBI = 1430 us (period 16683 us).
 *   `t_field_end(N-1) + 6200 us` == `t_line0(N) + 4770 us`!
 *   Strip 0 (24 lines) arrives by `t_line0 + 2300 us` and finishes 3-core decode+scale
 *   by `~3250 us`, giving ~1.5 ms margin before VSYNC starts row 0, and +3.6 ms margin
 *   at row 1079 (`t_line0 + 20370 us` vs `t_field_end + 1500 us = 16753 us`).
 * - PAL active field = 288 * 64.000 us = 18432 us, VBI = 1568 us (period 20000 us).
 *   `t_field_end(N-1) + 6800 us` == `t_line0(N) + 5232 us`! */
#define N3_CRT_NTSC_TARGET_US 6200
#define N3_CRT_NTSC_MIN_US    3200
#define N3_CRT_NTSC_MAX_US    10500

#define N3_CRT_PAL_TARGET_US  6800
#define N3_CRT_PAL_MIN_US     3500
#define N3_CRT_PAL_MAX_US     12500

typedef struct {
    int      front_slot;      /* pinned ION slot currently scanning on VIDEO0, or -1 */
    int      last_unpinned;   /* most recently unpinned slot (avoided on first post-CRT alloc) */
    int      uv_neutral;      /* 1 = pinned surface's UV plane is pre-filled with 0x80 (128) */
    int      is_pal;          /* 1 = active CRT stream is 288-line PAL, 0 = 240-line NTSC */
    uint32_t latches;         /* 1-time front-buffer pushes in this report window */
    uint32_t zero_flips;      /* fields streamed directly into front_slot with 0 disp_push calls */
    uint64_t tail_rows_sum;   /* display rows remaining at commit (0 when prestage+tail_follow finished all 1080) */
} n3_crt_state;

static inline void n3_crt_init(n3_crt_state *s)
{
    s->front_slot = -1;
    s->last_unpinned = -1;
    s->uv_neutral = 0;
    s->is_pal = 0;
    s->latches = 0;
    s->zero_flips = 0;
    s->tail_rows_sum = 0;
}

static inline int n3_crt_is_pinned(const n3_crt_state *s)
{
    return s->front_slot >= 0;
}

/* True when the live stream may use or remain in single-surface CRT front-buffer mode. */
static inline int n3_crt_eligible(int crt_want, int menu_open, int picture_only,
                                  int lcd_quiet, int not_playing_or_scanning, int video_locked_yuv_field)
{
    return crt_want && !menu_open && picture_only && !lcd_quiet &&
           not_playing_or_scanning && video_locked_yuv_field;
}

/* Record that `slot` has been pushed once to VIDEO0 as the persistent CRT front buffer. */
static inline void n3_crt_latch(n3_crt_state *s, int slot, int mono_fast, int is_pal)
{
    s->front_slot = slot;
    s->last_unpinned = -1;
    s->uv_neutral = mono_fast ? 1 : 0;
    s->is_pal = is_pal ? 1 : 0;
    s->latches++;
}

/* Returns 1 when `mono_fast` is active and the pinned front-buffer's UV plane must be cleared to 128 once. */
static inline int n3_crt_need_uv_clear(n3_crt_state *s, int mono_fast)
{
    if (!mono_fast) {
        s->uv_neutral = 0;
        return 0;
    }
    return s->front_slot >= 0 && !s->uv_neutral;
}

static inline void n3_crt_mark_uv_cleared(n3_crt_state *s)
{
    s->uv_neutral = 1;
}

static inline void n3_crt_note_field(n3_crt_state *s, uint32_t rem_rows)
{
    s->zero_flips++;
    s->tail_rows_sum += rem_rows;
}

/* Unpin the active CRT front-buffer; remembers `last_unpinned` so the next `next_surface`
 * call never blocks waiting for VIDEO0 to recycle the buffer it is still scanning! */
static inline int n3_crt_unpin(n3_crt_state *s)
{
    const int prev = s->front_slot;
    if (prev >= 0) s->last_unpinned = prev;
    s->front_slot = -1;
    s->uv_neutral = 0;
    return prev;
}

/* Adjust `surf_seq` if `surf_seq % nbufs` would hit a slot still pinned on VIDEO0. */
static inline uint32_t n3_crt_avoid_pinned_seq(uint32_t surf_seq, uint32_t nbufs, int avoid_slot)
{
    if (nbufs > 1u && avoid_slot >= 0 && (int)(surf_seq % nbufs) == avoid_slot)
        return surf_seq + 1u;
    return surf_seq;
}

static inline void n3_crt_report_reset(n3_crt_state *s)
{
    s->latches = 0;
    s->zero_flips = 0;
    s->tail_rows_sum = 0;
}

/* ---- Closed-loop adaptive CRT NTSC VSYNC pacer (Zero-Drift v2) ----
 *
 * At 59.94006 Hz (2145 x 1155 @ 148.5 MHz, 14.444 us/line):
 * - VSYNC (2) + VBP (31) = 33 lines = 477 us before display row 0 starts scanning.
 * - Last CRT strip (24 camera lines = 108 display rows, starting at row 972) starts
 *   scanning at (33 + 972) * 14.444 us = 14516 us after VSYNC.
 * - Measuring real top slack (row 0 scan start - Strip 0 completion) and bottom slack
 *   (row 972 scan start - field commit completion) on every pinned field lets the pacer:
 *     1. Tighten steady cameras smoothly from initial ~4.8 ms down to ~3.2-3.5 ms
 *        (keeping ~950 us safety margin on the slowest field of every second),
 *     2. Continuously compensate +/-0.42 ms/min camera-vs-LCD crystal drift with zero
 *        driver pause and zero relock blackouts over 30+ minute flights,
 *     3. Back off immediately within 1 s on jittery cameras and exponentially increase
 *        the re-tighten cooldown so phase never oscillates. */
#define N3_CRT_VBP_US         477
#define N3_CRT_LAST_STRIP_US  14516
#define N3_CRT_SLACK_LOW_US   350
#define N3_CRT_SLACK_AIM_US   950
#define N3_CRT_SLACK_HIGH_US  1550
#define N3_CRT_PACE_STEP_MAX  1600
enum {
    N3_CRT_PACE_REST_S       = 5,   /* let n3_lcd_step finish & 600 ms VSYNC grid settle */
    N3_CRT_PACE_FIRST_WAIT_S = 6,   /* initial tighten from safe 6200 us lock */
    N3_CRT_PACE_WAIT_S       = 15,  /* steady-state tighten wait */
    N3_CRT_PACE_WAIT_MAX_S   = 300, /* backoff cap for jittery cameras */
    N3_CRT_PACE_TAKEN_BACK_S = 60   /* if backed off within 60 s of tightening, double wait */
};

typedef struct {
    int32_t  least;          /* worst slack in the current 1 s (60-field) window */
    int32_t  quiet_least;    /* worst slack across consecutive high-slack seconds */
    int32_t  report_min;     /* worst slack in the current 2 s log window */
    int      have_report;    /* 1 once at least one field was measured in this log window */
    uint32_t fields;         /* fields counted in current 1 s window (0..59) */
    uint32_t seconds;        /* elapsed pacing seconds */
    uint32_t quiet;          /* consecutive high-slack seconds */
    uint32_t wait;           /* required high-slack seconds before stepping earlier */
    uint32_t rest;           /* cooldown seconds after issuing a step */
    uint32_t earlier_at;     /* second of most recent earlier step (0 = none) */
    uint32_t late_fields;    /* fields with slack < 0 in current 2 s log window */
    uint32_t steps_issued;   /* non-zero phase steps issued in current 2 s log window */
} n3_crt_pacer;

static inline void n3_crt_pacer_init(n3_crt_pacer *p)
{
    p->least = 0;
    p->quiet_least = 0;
    p->report_min = 0;
    p->have_report = 0;
    p->fields = 0;
    p->seconds = 0;
    p->quiet = 0;
    p->wait = N3_CRT_PACE_FIRST_WAIT_S;
    p->rest = 0;
    p->earlier_at = 0;
    p->late_fields = 0;
    p->steps_issued = 0;
}

/* Soft reset on temporary unpin (menu open): preserves adaptive jitter backoff `wait`. */
static inline void n3_crt_pacer_pause(n3_crt_pacer *p)
{
    p->fields = 0;
    p->quiet = 0;
}

/* Compute exact minimum beam-race slack (us, < 0 means LCD beam beat the renderer) for one NTSC field.
 * `vs_us`: last VSYNC <= `finish_us`; `strip0_done_us`: 0 if Strip 0 was not separately timed. */
static inline int32_t n3_crt_field_slack_us(uint64_t vs_us, uint64_t strip0_done_us, uint64_t finish_us)
{
    if (!vs_us || finish_us < vs_us) return 0;
    const uint64_t elapsed = finish_us - vs_us;
    /* If finish_us wrapped past the next VSYNC (elapsed < 4 ms), the bottom strip missed its refresh. */
    int32_t bot_slack = elapsed < 4000u
        ? (int32_t)N3_CRT_LAST_STRIP_US - (int32_t)(elapsed + N3_CRT_NTSC_PERIOD_US)
        : (int32_t)N3_CRT_LAST_STRIP_US - (int32_t)elapsed;
    if (strip0_done_us > 0u && strip0_done_us <= finish_us) {
        const int64_t top_slack64 = (int64_t)(vs_us + (uint64_t)N3_CRT_VBP_US) - (int64_t)strip0_done_us;
        if (top_slack64 > -20000 && top_slack64 < 20000 && (int32_t)top_slack64 < bot_slack)
            return (int32_t)top_slack64;
    }
    return bot_slack;
}

/* Feed one field's measured slack (us). Returns VSYNC micro-step in us (>0 later, <0 earlier), or 0. */
static inline int n3_crt_pace_step(n3_crt_pacer *p, int32_t slack_us)
{
    if (slack_us < 0) p->late_fields++;
    if (!p->have_report || slack_us < p->report_min) {
        p->report_min = slack_us;
        p->have_report = 1;
    }
    if (!p->fields || slack_us < p->least) p->least = slack_us;
    if (++p->fields < 60u) return 0;

    const int32_t least = p->least;
    p->fields = 0;
    p->seconds++;
    if (!p->wait) p->wait = N3_CRT_PACE_FIRST_WAIT_S;
    if (p->rest) {
        p->rest--;
        p->quiet = 0;
        return 0;
    }
    if (least < N3_CRT_SLACK_LOW_US) {
        if (p->earlier_at && p->seconds - p->earlier_at <= N3_CRT_PACE_TAKEN_BACK_S) {
            uint32_t next_wait = p->wait < N3_CRT_PACE_WAIT_S ? N3_CRT_PACE_WAIT_S : p->wait * 2u;
            p->wait = next_wait > N3_CRT_PACE_WAIT_MAX_S ? N3_CRT_PACE_WAIT_MAX_S : next_wait;
        }
        p->earlier_at = 0;
        p->quiet = 0;
        p->rest = N3_CRT_PACE_REST_S;
        int32_t later = N3_CRT_SLACK_AIM_US - least;
        if (later > N3_CRT_PACE_STEP_MAX) later = N3_CRT_PACE_STEP_MAX;
        p->steps_issued++;
        return (int)later;
    }
    if (least < N3_CRT_SLACK_HIGH_US) {
        p->quiet = 0;
        return 0;
    }
    if (!p->quiet || least < p->quiet_least) p->quiet_least = least;
    if (++p->quiet < p->wait) return 0;
    p->quiet = 0;
    if (p->wait < N3_CRT_PACE_WAIT_S) p->wait = N3_CRT_PACE_WAIT_S;
    p->rest = N3_CRT_PACE_REST_S;
    p->earlier_at = p->seconds;
    int32_t earlier = p->quiet_least - N3_CRT_SLACK_AIM_US;
    if (earlier > N3_CRT_PACE_STEP_MAX) earlier = N3_CRT_PACE_STEP_MAX;
    p->steps_issued++;
    return -(int)earlier;
}

static inline void n3_crt_pacer_report(n3_crt_pacer *p, int32_t *min_slack, uint32_t *late_out, uint32_t *steps_out)
{
    if (min_slack) *min_slack = p->have_report ? p->report_min : 0;
    if (late_out) *late_out = p->late_fields;
    if (steps_out) *steps_out = p->steps_issued;
    p->have_report = 0;
    p->report_min = 0;
    p->late_fields = 0;
    p->steps_issued = 0;
}

#endif /* N3_CRT_H */
