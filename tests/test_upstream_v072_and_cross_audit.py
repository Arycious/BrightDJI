# SPDX-License-Identifier: GPL-3.0-or-later
"""Upstream OpenN3Display v0.7.2 (PR #89 / PR #90) & BrightDJI cross-module audit tests."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from openn3display import analog as analog_mod
from openn3display import app as app_mod
from openn3display import cli
from openn3display import goggles_3
from openn3display.analog import (
    AnalogController,
    _VENDOR_CLOSE,
    _VENDOR_GUARD,
    _clip_name,
    _parse_avc_status,
    _split_status,
)
from openn3display.config import StreamConfig
from openn3display.device import DeviceController
from openn3display.o4_race_boost import format_o4_boost_conf
from openn3display.telemetry import parse_goggles_telemetry, read_live_telemetry, write_stick_invert

ROOT = Path(__file__).resolve().parents[1]
SDR = ROOT / "device" / "analog-sdr"


def _posix_shell() -> str:
    shell = shutil.which("sh")
    if os.name == "nt":
        git_sh = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/sh.exe"
        if git_sh.exists():
            shell = str(git_sh)
    if not shell:
        pytest.skip("No POSIX shell available")
    return shell


def _run_sh(tmp: Path, script: str, timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_posix_shell(), "-c", script], cwd=tmp, capture_output=True, text=True, timeout=timeout
    )


# ------------------------------------------------------------------ 1. Zero multi-`-e` grep (PR #90)


def test_no_multi_e_grep_in_runtime_sources() -> None:
    """Toybox 0.7.6 on N3 returns 0 matches when grep is given multiple -e patterns."""
    offenders: list[str] = []
    for base in ("src", "device", "tools"):
        for path in sorted((ROOT / base).rglob("*")):
            if not path.is_file() or "prebuilt" in path.parts:
                continue
            if path.suffix in (".bin", ".so", ".png", ".jpg", ".wav", ".exe", ".dll", ".o", ".a", ".pyc"):
                continue
            txt = path.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in enumerate(txt.splitlines(), 1):
                if re.search(r"\bgrep\b[^#\n]*\s-e\s[^#\n]*\s-e\s", line):
                    offenders.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")
    assert not offenders, "Found toybox-incompatible multi-`-e` grep:\n" + "\n".join(offenders)


# ------------------------------------------------------------------ 2. C vs Python avc.status parity (PR #89)


HOSTILE_AVC_CASES: list[tuple[str, bytes]] = [
    ("valid_saved", b"recording=0\ndvr_frames=420\ndvr_file=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0007.MP4\nsegment=0\nstate=saved\n"),
    ("valid_recording", b"recording=1\ndvr_frames=12\ndvr_file=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0008.MP4\nsegment=2\nstate=recording\n"),
    ("valid_error", b"recording=0\ndvr_frames=0\ndvr_file=\nsegment=0\nstate=error:storage full\n"),
    ("valid_stopped_empty_file", b"recording=0\ndvr_frames=0\ndvr_file=\nsegment=0\nstate=stopped\n"),
    ("valid_dot_file", b"recording=0\ndvr_frames=5\ndvr_file=/sd/.\nsegment=0\nstate=saved\n"),
    ("valid_dotdot_file", b"recording=0\ndvr_frames=5\ndvr_file=/sd/..\nsegment=0\nstate=saved\n"),
    ("valid_nbsp_only_file", "recording=0\ndvr_frames=5\ndvr_file=/sd/\u00a0 \u3000\nsegment=0\nstate=saved\n".encode("utf-8")),
    ("valid_nbsp_prefix_clip", "recording=0\ndvr_frames=5\ndvr_file=/sd/\u00a0\u2003clip.mp4\nsegment=0\nstate=saved\n".encode("utf-8")),
    ("empty", b""),
    ("no_trailing_lf", b"recording=0\nstate=saved"),
    ("crlf", b"recording=0\r\nstate=saved\r\n"),
    ("bare_cr", b"recording=0\rstate=saved\n"),
    ("nul_byte", b"recording=0\nstate=sav\x00ed\n"),
    ("del_byte", b"recording=0\nstate=sav\x7fed\n"),
    ("tab_byte", b"recording=0\nstate=saved\t\n"),
    ("invalid_utf8_overlong", b"recording=0\ndvr_file=/sd/\xc0\xaf\nstate=saved\n"),
    ("invalid_utf8_surrogate", b"recording=0\ndvr_file=/sd/\xed\xa0\x80\nstate=saved\n"),
    ("invalid_utf8_trunc", b"recording=0\ndvr_file=/sd/\xe2\x82\nstate=saved\n"),
    ("too_long_511", b"recording=0\ndvr_file=/" + b"a" * 485 + b"\nstate=saved\n"),
    ("dup_key", b"recording=0\nstate=recording\nstate=saved\n"),
    ("unknown_key", b"recording=0\nfoo=bar\nstate=saved\n"),
    ("empty_state", b"recording=0\nstate=\n"),
    ("missing_state", b"recording=0\ndvr_frames=1\n"),
    ("missing_recording", b"dvr_frames=1\nstate=saved\n"),
    ("bad_recording_val", b"recording=2\nstate=saved\n"),
    ("bad_frames_alpha", b"recording=0\ndvr_frames=12a\nstate=saved\n"),
    ("bad_segment_neg", b"recording=0\nsegment=-1\nstate=saved\n"),
]


def test_avc_status_c_and_python_parser_exact_parity(tmp_path: Path) -> None:
    """Compile real n3_dvr.h:avc_status_read and compare every verdict against Python _parse_avc_status."""
    compiler = shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        pytest.skip("Host C compiler unavailable")

    harness = tmp_path / "parity.c"
    harness.write_text(
        r"""
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#ifdef _WIN32
#ifndef O_NOFOLLOW
#define O_NOFOLLOW 0
#endif
#ifndef O_CLOEXEC
#define O_CLOEXEC 0
#endif
#ifndef O_NONBLOCK
#define O_NONBLOCK 0
#endif
#ifndef AT_FDCWD
#define AT_FDCWD (-100)
#endif
#ifndef AT_SYMLINK_NOFOLLOW
#define AT_SYMLINK_NOFOLLOW 0x100
#endif
#ifndef SIGKILL
#define SIGKILL 9
#endif
#ifndef WNOHANG
#define WNOHANG 1
#endif
#ifndef WIFEXITED
#define WIFEXITED(s) (((s) & 0x7f) == 0)
#endif
#ifndef WEXITSTATUS
#define WEXITSTATUS(s) (((s) >> 8) & 0xff)
#endif
#ifndef PRIO_PROCESS
#define PRIO_PROCESS 0
#endif
#ifndef SYS_gettid
#define SYS_gettid 0
#endif
#define id_t unsigned
#ifndef CPU_ZERO
typedef struct { unsigned long bits; } cpu_set_t;
#define CPU_ZERO(s) ((s)->bits = 0)
#define CPU_SET(i, s) ((s)->bits |= 1ul << (i))
#endif
#endif
#ifndef SCHED_OTHER
#define SCHED_OTHER 0
#endif
#ifndef SCHED_FIFO
#define SCHED_FIFO 1
#endif

static uint8_t g_blob[1024];
static size_t g_len;
static int fake_open(const char *p, int fl, ...) { (void)p; (void)fl; return 77; }
static ssize_t fake_read(int fd, void *buf, size_t cap) {
    (void)fd;
    size_t n = g_len < cap ? g_len : cap;
    memcpy(buf, g_blob, n);
    return (ssize_t)n;
}
static int fake_close(int fd) { (void)fd; return 0; }
static int g_stop;
static uint64_t now_us(void) { return 0; }
static int sd_card_present(void) { return 1; }
enum { MP_CLOSED = 0 };
typedef struct { int page; } test_menu;
typedef struct { const char *cmd_path; int aspect_16_9; test_menu menu; } input_ctl_t;
static void send_analog_cmd(const char *a, const char *b) { (void)a; (void)b; }
static void stub_replay_close(void *r) { (void)r; }
char **test_environ;

#define open(...) fake_open(__VA_ARGS__)
#define read(fd, buf, n) fake_read(fd, buf, n)
#define close(fd) fake_close(fd)
#define write(fd, buf, n) ((ssize_t)(n))
#define rename(a, b) 0
#define unlink(p) 0
#define access(p, m) (-1)
#define utimensat(d, p, t, f) 0
#define flock(fd, op) 0
#define openat(d, p, ...) (-1)
#define fstatat(d, p, s, f) (-1)
#define dirfd(d) (-1)
#define waitpid(p, s, o) 0
#define kill(p, s) 0
#define posix_spawn(...) (-1)
#define environ test_environ
#define sched_setscheduler(p, pol, sp) 0
#define sched_setaffinity(p, n, s) 0
#define setpriority(w, who, pr) 0
#define syscall(n) 0L
#define replay_close(r) stub_replay_close(r)

#define N3_AVC_TEST
#define N3_REPLAY_TEST
#include "n3_dvr.h"

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    FILE *fp = fopen(argv[1], "rb");
    if (!fp) return 3;
    g_len = fread(g_blob, 1, sizeof g_blob, fp);
    fclose(fp);
    int active = -1;
    char state[128] = "";
    unsigned seg = 0;
    char file[128] = "";
    int ok = avc_status_read(&active, state, sizeof state, &seg, file, sizeof file);
    printf("%d|%d|%u|%s|%s\n", ok, active, seg, state, file);
    return 0;
}
""",
        encoding="utf-8",
    )
    exe = tmp_path / "parity.exe"
    subprocess.run(
        [
            compiler,
            "-O2",
            "-I",
            str(SDR / "test_shim"),
            "-I",
            str(SDR),
            "-I",
            str(ROOT / "device" / "pc-display" / "include"),
            str(harness),
            "-lm",
            "-o",
            str(exe),
        ],
        check=True,
        timeout=120,
    )

    for label, payload in HOSTILE_AVC_CASES:
        blob = tmp_path / f"{label}.bin"
        blob.write_bytes(payload)
        run = subprocess.run([str(exe), str(blob)], capture_output=True, text=True, check=True, timeout=10)
        c_ok_s, c_act_s, c_seg_s, c_state, c_file = run.stdout.rstrip("\r\n").split("|", 4)
        c_ok = c_ok_s == "1"

        py_parsed = _parse_avc_status(payload)
        assert (py_parsed is not None) == c_ok, f"Parser mismatch on {label!r}: C={c_ok}, Py={py_parsed}"
        if py_parsed is not None:
            assert (py_parsed["recording"] == "1") == (c_act_s == "1"), label
            assert py_parsed["state"] == c_state, label
            assert int(py_parsed.get("segment", "0")) == int(c_seg_s), label
            py_has_clip = bool(_clip_name(py_parsed.get("dvr_file", "")))
            c_has_clip = bool(c_file)
            assert py_has_clip == c_has_clip, f"Clip-name mismatch on {label!r}: C={c_file!r}, Py={py_parsed.get('dvr_file')!r}"


def test_set_dvr_strict_saved_unconfirmed_and_hex_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    ctl = AnalogController(StreamConfig())
    monkeypatch.setattr(ctl, "_has_adb", lambda: True)

    def _hex_wrap(raw: bytes, extra: str = "") -> str:
        hx = " ".join(f"{b:02x}" for b in raw)
        return f"{extra}__STATUS_HEX_BEGIN__\n{hx}\n__STATUS_HEX_END__\n"

    # 1. Valid saved clip -> True
    saved = b"recording=0\ndvr_frames=90\ndvr_file=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0010.MP4\nsegment=0\nstate=saved\n"
    monkeypatch.setattr(ctl.dev, "shell", lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=_hex_wrap(saved), stderr=""))
    ok, msg = ctl.set_dvr("stop")
    assert ok and "saved" in msg.lower() and "DJI_0010.MP4" in msg

    # 2. CRLF-damaged status -> NOT falsely called saved!
    crlf = saved.replace(b"\n", b"\r\n")
    monkeypatch.setattr(ctl.dev, "shell", lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=_hex_wrap(crlf), stderr=""))
    ok, msg = ctl.set_dvr("stop")
    assert not ok and "unconfirmed" in msg.lower()

    # 3. Error cause -> False with exact reason
    err_st = b"recording=0\ndvr_frames=10\ndvr_file=/sd/DJI_0010.MP4\nsegment=0\nstate=error:write\n"
    monkeypatch.setattr(ctl.dev, "shell", lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=_hex_wrap(err_st), stderr=""))
    ok, msg = ctl.set_dvr("stop")
    assert not ok and "write" in msg.lower()

    # 4. Already idle on stop -> True ("No recording was running.")
    monkeypatch.setattr(ctl.dev, "shell", lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=_hex_wrap(saved, "IDLE=1\n"), stderr=""))
    ok, msg = ctl.set_dvr("stop")
    assert ok and "no recording was running" in msg.lower()


# ------------------------------------------------------------------ 3. /vendor owner-token isolation (PR #90)


def test_vendor_window_owner_token_isolates_two_callers(tmp_path: Path) -> None:
    fake_mount = r"""
mount() {
    echo "$2" >> mount.log
    echo "x /vendor ext4 ${2#remount,},seclabel 0 0" > mounts
}
"""
    guard_body = (
        _VENDOR_GUARD.replace(analog_mod.VENDOR_TXN_LOCK, "./lock")
        .replace("/proc/sys/kernel/random/boot_id", "./boot_id")
        .replace("/proc/mounts", "./mounts")
        .replace("#!/system/bin/sh\n", "#!/bin/sh\n" + fake_mount, 1)
    )
    close_body = (
        fake_mount
        + _VENDOR_CLOSE.replace(analog_mod.VENDOR_TXN_LOCK, "./lock")
        .replace("/proc/sys/kernel/random/boot_id", "./boot_id")
        .replace("/proc/mounts", "./mounts")
    )
    (tmp_path / "guard.sh").write_bytes(guard_body.encode())
    (tmp_path / "close.sh").write_bytes(close_body.encode())
    (tmp_path / "boot_id").write_text("boot-a\n")
    (tmp_path / "mounts").write_text("x /vendor ext4 ro,seclabel 0 0\n")

    script = r"""
sh guard.sh 15 tokA >gA.log 2>&1 & gA=$!
i=0; while [ "$(cat lock/ready 2>/dev/null)" != tokA ] && [ $i -lt 100 ]; do sleep 0.05; i=$((i+1)); done
[ "$(cat lock/ready 2>/dev/null)" = tokA ] || exit 10
# Competing caller tokB must be refused (BUSY, rc=3)
sh guard.sh 15 tokB >gB.log 2>&1; rcB=$?
echo "RCB=$rcB"
cat gB.log
# Competing caller tokB running _VENDOR_CLOSE must NOT close tokA's rw window!
T=tokB sh close.sh >cB.log 2>&1
grep -q ' rw,' mounts && echo "STILL_RW=1"
# Now tokA closes its own window -> returns to ro cleanly
T=tokA sh close.sh >cA.log 2>&1
wait $gA; echo "RCA=$?"
cat cA.log
grep -q ' ro,' mounts && echo "BACK_RO=1"
[ ! -d lock ] && echo "LOCK_GONE=1"
"""
    r = _run_sh(tmp_path, script)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RCB=3" in r.stdout and "BUSY" in r.stdout
    assert "STILL_RW=1" in r.stdout
    assert "RCA=0" in r.stdout and "CLOSED" in r.stdout and "BACK_RO=1" in r.stdout and "LOCK_GONE=1" in r.stdout


# ------------------------------------------------------------------ 4. Receiver restart & atomic rx_state (PR #89)


def test_receiver_watch_atomic_rx_state_and_consecutive_health(tmp_path: Path) -> None:
    launcher = (SDR / "n3_analog_launcher.sh").read_text(encoding="utf-8")
    assert "rx_state_set()" in launcher
    assert "RX_WATCHED_SET=1" in launcher and "RX_RESTARTING_SET=1" in launcher and "RX_STOPPED_SET=1" in launcher
    # rx_state is written watched BEFORE attach_guard_async in start-menu
    sm = launcher[launcher.index("    start-menu)"):]
    assert sm.index("rx_state_set watched") < sm.index("attach_guard_async")

    # Extract rx_state_set and receiver_health and execute in POSIX sh
    s_idx = launcher.index("rx_state_set() {")
    s_fn = launcher[s_idx : launcher.index("\n}\n", s_idx) + 3]
    h_idx = launcher.index("receiver_health() {")
    h_fn = launcher[h_idx : launcher.index("\n}\n", h_idx) + 3]
    script = (
        "RUN_DIR=.\n"
        "RX_TRIES=1; RX_TICK=4; RX_GOOD=0; RX_LAST=10; RX_WATCHED_SET=0; RX_GOOD_S=3\n"
        'receiver_say() { echo "SAY:$1"; }\n'
        + s_fn
        + h_fn
        + r"""
echo frames=15 > analog.status
receiver_health
echo "AFTER1:state=$(cat rx_state) good=$RX_GOOD watched=$RX_WATCHED_SET tries=$RX_TRIES"
[ ! -e rx_state.tmp ] || exit 2
# Stall on next tick MUST reset RX_GOOD to 0 (consecutive seconds required!)
RX_TICK=4
echo frames=15 > analog.status
receiver_health
echo "AFTER_STALL:good=$RX_GOOD tries=$RX_TRIES"
# Three consecutive advancing ticks clear RX_TRIES
for f in 20 25 30; do
    RX_TICK=4; echo frames=$f > analog.status; receiver_health
done
echo "AFTER_3:good=$RX_GOOD tries=$RX_TRIES"
"""
    )
    r = _run_sh(tmp_path, script)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "AFTER1:state=watched good=1 watched=1 tries=1" in r.stdout
    assert "AFTER_STALL:good=0 tries=1" in r.stdout
    assert "AFTER_3:good=3 tries=0" in r.stdout

    disp = (SDR / "n3_analog_disp.c").read_text(encoding="utf-8")
    assert "DAEMON_READY_PATH" in disp and "settings_lost(&first_rx, &this_rx" in disp


# ------------------------------------------------------------------ 5. Cross-module fixes verified end-to-end


def test_telemetry_works_with_real_device_controller_and_numeric_o4_modes() -> None:
    """Real DeviceController only exposes .shell() (not .run_adb()), and o4_race_boost writes mode=0..4."""
    dev = DeviceController(StreamConfig())
    assert hasattr(dev, "shell") and not hasattr(dev, "run_adb")

    sep = "===BRIGHTDJI_TELEM_SEP==="
    disp_log = "shm3: frames=100 fps=59.9 640x240 freq=5806MHz rssi=-49dB hsync=98% mode=1 blit_us=100 fmt=0x11 scale_us=80 work_us=900 blit_max_us=150 work_max_us=1200 inflight=1.00 recyc_us=16683 recyc_n=0 recyc_min_us=0 lat_us=1500/1900 restage=0\n"
    o4_conf = format_o4_boost_conf(3)  # mode=3 (67 Hz)
    out = sep.join(["e3t_zv300\n", disp_log, "conf_v=3\nlow_latency=3\nstick_invert=1\n", o4_conf, ""])
    dev.shell = MagicMock(return_value=SimpleNamespace(returncode=0, stdout=out, stderr=""))  # type: ignore[method-assign]

    t = read_live_telemetry(dev)
    assert t.connected is True and t.error == ""
    assert t.o4_boost_mode == "67hz"
    assert t.mode_tile[0] == "O4: 67HZ"
    assert t.stick_invert == 1

    # Verify all 5 numeric O4 boost modes map to readable names
    for mode_id, want in ((0, "O4: OFF"), (1, "O4: CLEAN"), (2, "O4: 60HZ"), (3, "O4: 67HZ"), (4, "O4: BRECHSTANGE")):
        parsed = parse_goggles_telemetry("", "", format_o4_boost_conf(mode_id))
        assert parsed.mode_tile[0] == want

    # write_stick_invert against real DeviceController.shell()
    dev.shell = MagicMock(  # type: ignore[method-assign]
        side_effect=[
            SimpleNamespace(returncode=0, stdout="e3t_zv300\n", stderr=""),
            SimpleNamespace(returncode=0, stdout="stick_invert=2\n", stderr=""),
        ]
    )
    ok, msg = write_stick_invert(dev, 2)
    assert ok and "180°" in msg


def test_g2_pc_stream_callback_uses_stream_config_output_idx() -> None:
    """app.py previously accessed nonexistent StreamConfig.monitor_index."""
    fake = object.__new__(app_mod.OpenN3DisplayApp)
    fake.cfg = StreamConfig(output_idx=2)
    fake._g2_bridge = MagicMock()
    fake._g2_bridge.start.return_value = (True, "started")
    fake._integra = MagicMock()
    fake._safe_after = lambda _ms, fn: fn()  # type: ignore[method-assign]

    fake._on_g2_toggle_pc_stream(True, 100)
    assert fake._g2_bridge.start.call_args.kwargs["display_index"] == 2
    assert fake._g2_bridge.start.call_args.kwargs["fps"] == 100


def test_cli_osd_sync_accepts_boost_profile_4_crt_brechstange(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENN3DISPLAY_CONFIG_DIR", str(tmp_path))
    rc = cli.main(["osd-sync", "--boost", "4", "--local-only"])
    assert rc == 0
    saved = (tmp_path / "osd.conf").read_text(encoding="utf-8")
    assert "analog_boost=4" in saved


def test_daemon_preserves_crt_low_latency_level_3_from_analog_conf() -> None:
    daemon = (SDR / "s2_sdr_daemon_n3.c").read_text(encoding="utf-8")
    m = re.search(r'starts_with\(line, "low_latency="\)\s*\)\s*\{([^}]+)\}', daemon)
    assert m, "low_latency= parser not found"
    body = m.group(1)
    assert "!= 0" not in body and "lv > 3 ? 3 : lv" in body


def test_goggles3_session_adb_returns_when_already_connected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openn3display.package_check import REQUIRED

    for rel in REQUIRED:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"# ok")
    monkeypatch.setattr(goggles_3, "find_opendji_root", lambda _p="": tmp_path)
    monkeypatch.setattr(
        goggles_3,
        "detect_goggles_3",
        lambda _cfg=None: goggles_3.Goggles3Info(
            connected=True, serial="G3SER", device_id="e3t_zv902", firmware="01.00.1600", firmware_note="OK"
        ),
    )
    ok, msg = goggles_3.enable_goggles3_session_adb(usb_model_fn=lambda: "n3")
    assert ok and "bereits aktiv" in msg
