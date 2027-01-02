/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * avatar_shm.h — Lock-Free Zero-Copy Shared Memory Ring & Early Slice-Boundary
 * Staging between n3_avatar_daemon and n3_avatar_disp on DJI Goggles N3 (e3t_zv300).
 *
 * Replaces loopback TCP (127.0.0.1:5574) to eliminate ~0.8 ms kernel socket copy
 * jitter and carries exact per-record validity masks (`valid_rec_mask`) so the
 * renderer performs zero-green-flash Temporal NV12 Slice-Healing on any missing strip.
 */
#ifndef AVATAR_SHM_H
#define AVATAR_SHM_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#ifdef __linux__
#include <linux/futex.h>
#include <sys/syscall.h>
#include <unistd.h>
#endif

#define AVATAR_SHM_RING_MAGIC    0x41565331u /* "AVS1" */
#define AVATAR_SHM_RING_VERSION  2u
#define AVATAR_SHM_NSLOTS        4u
#define AVATAR_SHM_MAX_AU_BYTES  8192u       /* 24 x 276 B = 6624 B + VPS/SPS/PPS cache headroom */

/* Slot flags */
#define AVATAR_AU_FLAG_IDR            (1u << 0)
#define AVATAR_AU_FLAG_PREPENDED_HDR  (1u << 1)
#define AVATAR_AU_FLAG_EARLY_STAGED   (1u << 2)
#define AVATAR_AU_FLAG_HAS_MISSING    (1u << 3)

struct avatar_shm_au_slot {
    volatile uint32_t commit_gen;     /* incremented with release semantics when AU is ready */
    uint16_t          au_seq;
    uint16_t          src_w;          /* 1280 (16:9) or 960 (4:3) or 1920 */
    uint16_t          src_h;          /* 720 or 1080 */
    uint8_t           fps_target;     /* 60 (720p60) or 100 (720p100 Brechstange) */
    uint8_t           flags;          /* AVATAR_AU_FLAG_* */
    uint8_t           total_recs;     /* 1..24 records in this AU */
    uint8_t           img_profile;    /* AVATAR_IMG_* */
    uint8_t           aspect_mode;    /* AVATAR_ASPECT_* */
    uint8_t           cas_level;      /* resolved 0..3 NEON Luma-CAS strength */
    uint32_t          valid_rec_mask; /* bit i == 1 => strip/record i intact; 0 => temporal heal! */
    uint32_t          au_len;         /* valid Annex-B bytes in data[] */
    uint64_t          rx_done_us;     /* CLOCK_MONOTONIC timestamp for glass-to-glass tracking */
    uint8_t           pad[24];
    uint8_t           data[AVATAR_SHM_MAX_AU_BYTES];
};

struct avatar_shm_ring {
    uint32_t          magic;
    uint32_t          version;
    volatile uint32_t write_seq;      /* futex wakeup word */
    volatile uint32_t active_slot;
    volatile uint32_t toast_seq;      /* bumped on 5D-Stick in-flight profile/mode change */
    char              toast_msg[64];
    uint8_t           hdr_pad[40];
    struct avatar_shm_au_slot slots[AVATAR_SHM_NSLOTS];
};

static inline void avatar_shm_ring_init(struct avatar_shm_ring *ring)
{
    if (!ring) return;
    memset(ring, 0, sizeof(*ring));
    ring->magic   = AVATAR_SHM_RING_MAGIC;
    ring->version = AVATAR_SHM_RING_VERSION;
}

static inline void avatar_shm_futex_wake(volatile uint32_t *uaddr)
{
#ifdef __linux__
    (void)syscall(SYS_futex, (uint32_t *)uaddr, FUTEX_WAKE, 2, NULL, NULL, 0);
#else
    (void)uaddr;
#endif
}

/* Bonus C: Early Slice-Boundary Pre-Staging — write verified prefix records directly into
 * the next ring slot in place while tail QC-LDPC blocks finish, avoiding an extra 6.6 KB copy! */
static inline struct avatar_shm_au_slot *avatar_shm_begin_slot(
    struct avatar_shm_ring *ring,
    uint16_t au_seq,
    uint16_t src_w,
    uint16_t src_h,
    uint8_t fps_target,
    uint8_t total_recs,
    uint8_t img_profile,
    uint8_t aspect_mode,
    uint8_t cas_level,
    uint32_t *out_slot_idx)
{
    if (!ring || ring->magic != AVATAR_SHM_RING_MAGIC) return NULL;
    uint32_t idx = (ring->write_seq + 1u) % AVATAR_SHM_NSLOTS;
    struct avatar_shm_au_slot *sl = &ring->slots[idx];
    sl->au_seq         = au_seq;
    sl->src_w          = src_w;
    sl->src_h          = src_h;
    sl->fps_target     = fps_target;
    sl->flags          = AVATAR_AU_FLAG_EARLY_STAGED;
    sl->total_recs     = total_recs;
    sl->img_profile    = img_profile;
    sl->aspect_mode    = aspect_mode;
    sl->cas_level      = cas_level;
    sl->valid_rec_mask = 0u;
    sl->au_len         = 0u;
    if (out_slot_idx) *out_slot_idx = idx;
    return sl;
}

static inline int avatar_shm_append_bytes(
    struct avatar_shm_au_slot *sl,
    const uint8_t *bytes,
    size_t len)
{
    if (!sl || !bytes || len == 0u) return 0;
    if ((size_t)sl->au_len + len > AVATAR_SHM_MAX_AU_BYTES) return -1;
    memcpy(&sl->data[sl->au_len], bytes, len);
    sl->au_len += (uint32_t)len;
    return 0;
}

static inline void avatar_shm_commit_slot(
    struct avatar_shm_ring *ring,
    uint32_t slot_idx,
    uint64_t rx_done_us)
{
    if (!ring || slot_idx >= AVATAR_SHM_NSLOTS) return;
    struct avatar_shm_au_slot *sl = &ring->slots[slot_idx];
    sl->rx_done_us = rx_done_us;
    uint32_t next_seq = ring->write_seq + 1u;
    __atomic_store_n(&sl->commit_gen, next_seq, __ATOMIC_RELEASE);
    __atomic_store_n(&ring->active_slot, slot_idx, __ATOMIC_RELEASE);
    __atomic_store_n(&ring->write_seq, next_seq, __ATOMIC_RELEASE);
    avatar_shm_futex_wake(&ring->write_seq);
}

#endif /* AVATAR_SHM_H */
