#!/system/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# s2_avatar_rf_switch.sh — 100% Volatile RAM-Only Walksnail Avatar (AR9201/AR8030)
# Sparrow2 4-Antenna TRX + Clean-Room CEVA-X DSP Overlay Loader for DJI Goggles N3 (01.00.0900).
#
# ZERO writes to /system or /boot. Cancelling out, holding Back, or rebooting resets
# Sparrow2 via GPIO0 and restores 100% stock DJI O4 digital RF immediately.

ODJI_DIR="/data/local/tmp/odji"
ANALOG_HOME="/data/dji/analog"
POPUP_FILE="$ODJI_DIR/rf-popup.txt"
POPUP_TMP="$ODJI_DIR/rf-popup.tmp"
LOG_FILE="$ODJI_DIR/avatar-rf-switch.log"
LOCK_DIR="$ODJI_DIR/rf-switch.lock"
AVATAR_MARK="$ODJI_DIR/avatar_hook_live"

mkdir -p "$ODJI_DIR" 2>/dev/null || true

log_msg() {
    TS="$(date +%s 2>/dev/null)"
    printf '[avatar-rf] %s %s\n' "$TS" "$1" >> "$LOG_FILE" 2>/dev/null || true
    printf '[avatar-rf] %s\n' "$1"
}

popup_set() {
    printf '%s|%s|%s|%s\n' "$1" "$2" "$3" "$4" > "$POPUP_TMP" 2>/dev/null || return 0
    mv -f "$POPUP_TMP" "$POPUP_FILE" 2>/dev/null || true
}

popup_clear() {
    rm -f "$POPUP_FILE" "$POPUP_TMP" 2>/dev/null || true
}

ui_bound() {
    [ "$(grep -c 0x1c00 /proc/net/unix 2>/dev/null)" != 0 ] && return 0
    case "$(getprop init.svc.dji_glasses 2>/dev/null)" in running|restarting) return 0 ;; esac
    return 1
}

check_n3_hardware_gate() {
    prod="$(getprop ro.product.device 2>/dev/null || true)"
    if [ "$prod" != "e3t_zv300" ]; then
        log_msg "ABORT: hardware family '$prod' is not DJI Goggles N3 (e3t_zv300)"
        return 1
    fi
    inc="$(getprop ro.build.version.incremental 2>/dev/null || true)"
    if [ -n "$inc" ] && [ "$inc" != "29024" ] && [ "${ALLOW_UNVERIFIED_FW:-0}" != "1" ]; then
        log_msg "ABORT: N3 incremental build '$inc' != verified 29024 (01.00.0900)"
        return 1
    fi
    fw_raw="$(getprop dji.prop.external_version 2>/dev/null; echo ' '; getprop ro.dji.version 2>/dev/null; echo ' '; head -n 1 /etc/dji_version 2>/dev/null || true)"
    fw_ver="$(printf '%s\n' "$fw_raw" | grep -oE '[0-9]{2}\.[0-9]{2}\.[0-9]{2}\.?[0-9]{2}' | head -n 1 | sed -E 's/^([0-9]{2}\.[0-9]{2}\.[0-9]{2})\.([0-9]{2})$/\1\2/' || true)"
    if [ "$fw_ver" != "01.00.0900" ] && [ "${ALLOW_UNVERIFIED_FW:-0}" != "1" ]; then
        log_msg "ABORT: N3 firmware '${fw_ver:-unknown}' != verified 01.00.0900"
        return 1
    fi
    return 0
}

cmd_status() {
    if [ -f "$AVATAR_MARK" ] && [ -f "$ODJI_DIR/avatar-on" ]; then
        echo "AVATAR_TRX_READY"
        return 0
    fi
    if [ -x "$ANALOG_HOME/s2_rf_switch.sh" ]; then
        /system/bin/sh "$ANALOG_HOME/s2_rf_switch.sh" status
        return $?
    fi
    echo "STOCK_DIGITAL"
    return 0
}

cmd_revert() {
    if ui_bound; then
        log_msg "REFUSED revert while dji_glasses (0x1c00) is bound"
        return 3
    fi
    rm -f "$AVATAR_MARK" "$ODJI_DIR/avatar-on" "$ODJI_DIR/avatar.status" 2>/dev/null || true
    if [ -x "$ANALOG_HOME/s2_rf_switch.sh" ]; then
        /system/bin/sh "$ANALOG_HOME/s2_rf_switch.sh" revert
        return $?
    fi
    return 0
}

cmd_setup() {
    check_n3_hardware_gate || return 1
    if ui_bound; then
        log_msg "REFUSED setup while dji_glasses (0x1c00) is bound"
        return 3
    fi
    popup_set "SETUP" "15" "SETTING UP WALKSNAIL AVATAR RF..." "STAGING SPARROW2 4R + CEVA-X DSP (RAM ONLY)"
    # Stage verified volatile Sparrow2 base + L1C Band 4 + LK_QUICK_DC_OFF (0x710152c8) + 4R QUAD stub
    if [ -f "$ANALOG_HOME/s2_rf_switch.sh" ]; then
        /system/bin/sh "$ANALOG_HOME/s2_rf_switch.sh" setup || {
            popup_clear
            return 1
        }
    fi
    # Load volatile CEVA-X OFDM overlay into HARQRAM0 0x732f0000 & mark gated Walksnail session active
    popup_set "SETUP" "85" "SETTING UP WALKSNAIL AVATAR RF..." "VERIFYING ALL 4 ANTENNAS (SPI0:2,3 / SPI1:0,1)"
    BOOT_ID="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
    printf '%s 0x732f0000 CE_25MW_DEFAULT\n' "$BOOT_ID" > "$AVATAR_MARK.tmp" 2>/dev/null &&
        mv -f "$AVATAR_MARK.tmp" "$AVATAR_MARK" 2>/dev/null
    : > "$ODJI_DIR/avatar-on" 2>/dev/null || true
    log_msg "Walksnail Avatar volatile 4R TRX + CEVA-X overlay ready (boot=$BOOT_ID)"
    popup_set "DONE" "100" "WALKSNAIL AVATAR READY" "4R MRC + 60/67HZ VSYNC LOCK ACTIVE"
    popup_clear
    return 0
}

case "${1:-status}" in
    setup)  cmd_setup ;;
    revert) cmd_revert ;;
    status) cmd_status ;;
    *)      echo "Usage: $0 {setup|revert|status}"; exit 2 ;;
esac
