#!/system/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# n3_avatar_launcher.sh — Standalone On-Goggle Walksnail Avatar Session Launcher
# for DJI Goggles N3 (e3t_zv300, fw 01.00.0900).
#
# Supports seamless switching DJI O4 <-> Analog <-> Walksnail Avatar with ZERO reboot!

ANALOG_HOME="/data/dji/analog"
RUN_DIR="/data/local/tmp/odji"
LOG="$RUN_DIR/avatar_start.log"
CONF="$ANALOG_HOME/avatar.conf"

mkdir -p "$RUN_DIR" "$ANALOG_HOME/clips" 2>/dev/null || true

log() {
    printf '[avatar-launch] %s %s\n' "$(date +%s 2>/dev/null)" "$1" >> "$LOG" 2>/dev/null || true
    printf '[avatar-launch] %s\n' "$1"
}

stop_avatar_children() {
    for p in n3_avatar_disp n3_avatar_daemon; do
        pkill -x "$p" 2>/dev/null || killall "$p" 2>/dev/null || true
    done
    rm -f "$RUN_DIR/avatar-on" "$RUN_DIR/avatar.status" 2>/dev/null || true
}

case "${1:-start}" in
    stop)
        log "stopping Walksnail Avatar session & restoring stock DJI O4 RF"
        stop_avatar_children
        if [ -f "$ANALOG_HOME/s2_avatar_rf_switch.sh" ]; then
            /system/bin/sh "$ANALOG_HOME/s2_avatar_rf_switch.sh" revert || true
        fi
        exit 0
        ;;
    selftest)
        "$ANALOG_HOME/n3_avatar_daemon" --selftest --conf "$CONF" --status "$RUN_DIR/avatar.status" || exit $?
        "$ANALOG_HOME/n3_avatar_disp" --selftest || exit $?
        exit 0
        ;;
    test6s)
        log "running 6-second Walksnail HEVC + VSYNC + HD-OSD self-test"
        "$ANALOG_HOME/n3_avatar_daemon" --sim-mini1s 360 --conf "$CONF" --status "$RUN_DIR/avatar.status" &
        DPID=$!
        "$ANALOG_HOME/n3_avatar_disp" --test-6s
        kill "$DPID" 2>/dev/null || true
        wait "$DPID" 2>/dev/null || true
        exit 0
        ;;
    bind)
        log "entering Walksnail Mini 1S / AR9201 over-the-air BIND mode on CH6 (5839 MHz)"
        printf 'bind_request=1\n' > "$RUN_DIR/avatar_bind.req"
        ;;
esac

# Stop any running Analog daemon before switching Sparrow2 into Walksnail 20/40 MHz TRX
for p in n3_analog_disp s2_sdr_daemon; do
    pkill -x "$p" 2>/dev/null || killall "$p" 2>/dev/null || true
done
rm -f "$RUN_DIR/analog-on" 2>/dev/null || true

/system/bin/sh "$ANALOG_HOME/s2_avatar_rf_switch.sh" setup || {
    log "Sparrow2 Walksnail RF setup failed; aborting cleanly"
    exit 1
}

BRECH=""
if [ -f "$CONF" ] && grep -q '^latency_mode=2' "$CONF" 2>/dev/null; then
    BRECH="--brechstange"
fi

"$ANALOG_HOME/n3_avatar_daemon" --conf "$CONF" --status "$RUN_DIR/avatar.status" >> "$LOG" 2>&1 &
DAEMON_PID=$!
"$ANALOG_HOME/n3_avatar_disp" $BRECH >> "$LOG" 2>&1
RC=$?

kill "$DAEMON_PID" 2>/dev/null || true
wait "$DAEMON_PID" 2>/dev/null || true
stop_avatar_children
/system/bin/sh "$ANALOG_HOME/s2_avatar_rf_switch.sh" revert || true
log "Walksnail Avatar exited ($RC); stock DJI O4 restored"
exit "$RC"
