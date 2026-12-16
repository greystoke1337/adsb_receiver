#!/bin/bash
# adsb-watchdog: recover the receiver when it hears absolutely nothing.
#
# Run every 5 minutes by adsb-watchdog.timer. During Sydney flying hours, if
# readsb has decoded zero valid messages for ZERO_MINUTES, restart readsb.
# If it is still zero REBOOT_AFTER_MINUTES after that restart, reboot the Pi,
# subject to a reboot cap. Outside flying hours (curfew) it does nothing.
#
# Settings can be overridden in /etc/default/adsb-watchdog.

set -u

: "${ACTIVE_START:=0630}"          # local HHMM, Australia/Sydney (curfew ends 06:00)
: "${ACTIVE_END:=2230}"            # local HHMM (curfew starts 23:00)
: "${ZERO_MINUTES:=20}"            # sustained zero before restarting readsb
: "${REBOOT_AFTER_MINUTES:=15}"    # still zero this long after the restart -> reboot
: "${MIN_UPTIME_MINUTES:=20}"      # never act this soon after boot
: "${MIN_REBOOT_GAP_MINUTES:=120}" # at most one watchdog reboot per 2 h
: "${MAX_REBOOTS_PER_DAY:=3}"      # and at most 3 per rolling 24 h
: "${STALE_SECONDS:=180}"          # stats.json older than this counts as zero
: "${STATS_FILE:=/run/readsb/stats.json}"
: "${STATE_DIR:=/var/lib/adsb-watchdog}"
: "${DRY_RUN:=0}"                  # 1 = log what would happen, do nothing

[ -r /etc/default/adsb-watchdog ] && . /etc/default/adsb-watchdog

NOW=${NOW:-$(date +%s)}
mkdir -p "$STATE_DIR"
: "${LOG:="$STATE_DIR/watchdog.log"}"
: "${ZERO_SINCE_F:="$STATE_DIR/zero_since"}"
: "${RESTARTED_F:="$STATE_DIR/readsb_restarted_at"}"
: "${REBOOTS_F:="$STATE_DIR/reboots"}"

log() {
    local msg="$*"
    [ "$DRY_RUN" = 1 ] && msg="[dry-run] $msg"
    logger -t adsb-watchdog -- "$msg"
    echo "$(TZ=Australia/Sydney date -d "@$NOW" '+%F %T %Z') $msg" >> "$LOG"
    # Keep the persistent log small.
    if [ "$(wc -l < "$LOG")" -gt 1000 ]; then
        tail -n 500 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
    fi
}

read_num() { [ -s "$1" ] && cat "$1" || echo 0; }
clear_episode() { rm -f "$ZERO_SINCE_F" "$RESTARTED_F"; }

# A zero episode from before the last boot is over: start fresh.
boot_time=$(( NOW - ${UPTIME_SECONDS:-$(cut -d. -f1 /proc/uptime)} ))
uptime_min=$(( (NOW - boot_time) / 60 ))
if [ "$(read_num "$ZERO_SINCE_F")" -ne 0 ] && [ "$(read_num "$ZERO_SINCE_F")" -lt "$boot_time" ]; then
    clear_episode
fi

# Flying hours only.
hhmm=$((10#$(TZ=Australia/Sydney date -d "@$NOW" +%H%M)))
if [ "$hhmm" -lt $((10#$ACTIVE_START)) ] || [ "$hhmm" -ge $((10#$ACTIVE_END)) ]; then
    [ -e "$ZERO_SINCE_F" ] && log "curfew hours: dropping zero-signal episode, no action"
    clear_episode
    exit 0
fi

# How many valid messages in the last 5 minutes? Missing/stale stats = zero.
msgs=0
reason=""
if [ ! -r "$STATS_FILE" ]; then
    reason="stats.json missing (readsb down?)"
else
    age=$(( NOW - $(stat -c %Y "$STATS_FILE") ))
    if [ "$age" -gt "$STALE_SECONDS" ]; then
        reason="stats.json ${age}s old (readsb stuck?)"
    else
        msgs=$(jq -r '(.last5min.messages_valid // .last5min.messages // 0) | floor' "$STATS_FILE" 2>/dev/null || echo 0)
        [[ "$msgs" =~ ^[0-9]+$ ]] || msgs=0
        reason="0 valid messages in last 5 min"
    fi
fi

if [ "$msgs" -gt 0 ]; then
    if [ -e "$ZERO_SINCE_F" ]; then
        log "reception back: $msgs messages in last 5 min, episode cleared"
    fi
    clear_episode
    exit 0
fi

# Zero reception.
zero_since=$(read_num "$ZERO_SINCE_F")
if [ "$zero_since" -eq 0 ]; then
    zero_since=$(( NOW - 300 ))   # last5min window already covers 5 min
    [ "$zero_since" -lt "$boot_time" ] && zero_since=$boot_time
    echo "$zero_since" > "$ZERO_SINCE_F"
fi
zero_min=$(( (NOW - zero_since) / 60 ))
log "zero reception for ${zero_min} min: $reason"

if [ "$uptime_min" -lt "$MIN_UPTIME_MINUTES" ]; then
    log "uptime ${uptime_min} min < ${MIN_UPTIME_MINUTES}, waiting"
    exit 0
fi

restarted_at=$(read_num "$RESTARTED_F")

# Step 1: restart readsb.
if [ "$restarted_at" -eq 0 ]; then
    if [ "$zero_min" -ge "$ZERO_MINUTES" ]; then
        log "ACTION: restarting readsb after ${zero_min} min of zero reception"
        echo "$NOW" > "$RESTARTED_F"
        [ "$DRY_RUN" = 1 ] || systemctl restart readsb.service
    fi
    exit 0
fi

# Step 2: reboot if the restart did not help.
since_restart=$(( (NOW - restarted_at) / 60 ))
if [ "$since_restart" -lt "$REBOOT_AFTER_MINUTES" ]; then
    exit 0
fi

touch "$REBOOTS_F"
recent=$(awk -v t=$(( NOW - 86400 )) '$1 >= t' "$REBOOTS_F" | wc -l)
last=$(tail -n 1 "$REBOOTS_F" 2>/dev/null)
last=${last:-0}
gap_min=$(( (NOW - last) / 60 ))

if [ "$recent" -ge "$MAX_REBOOTS_PER_DAY" ]; then
    log "reboot suppressed: already $recent watchdog reboots in 24 h (max $MAX_REBOOTS_PER_DAY)"
    exit 0
fi
if [ "$last" -ne 0 ] && [ "$gap_min" -lt "$MIN_REBOOT_GAP_MINUTES" ]; then
    log "reboot suppressed: last watchdog reboot ${gap_min} min ago (min gap $MIN_REBOOT_GAP_MINUTES)"
    exit 0
fi

log "ACTION: rebooting, still zero ${since_restart} min after readsb restart (${zero_min} min total)"
echo "$NOW" >> "$REBOOTS_F"
tail -n 50 "$REBOOTS_F" > "$REBOOTS_F.tmp" && mv "$REBOOTS_F.tmp" "$REBOOTS_F"
clear_episode
if [ "$DRY_RUN" != 1 ]; then
    sync
    systemctl reboot
fi
exit 0
