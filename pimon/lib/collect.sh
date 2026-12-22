#!/usr/bin/env bash
# Pi metrics collector — read-only, needs no sudo, writes nothing to disk.
#
# Piped over SSH on stdin:  ssh <host> 'bash -s -- [--no-docker] <mount>...'
# The script never exists on the Pi; it lives only in the process's memory.
#
# Output is one `##TAG##value` line per metric. Values are a bare token, a
# comma-separated tuple, or pipe-delimited records. See lib/parse.js.
#
# Performance matters: this runs on every poll. Everything readable from
# /proc and /sys is read with the bash `read` builtin rather than `$(cat ...)`,
# which avoids a fork+exec per file. `df` is called twice for the whole mount
# list instead of once per mount, and the expensive `docker ps` can be skipped
# by the caller when the previous result is still fresh.

emit() { printf '##%s##%s\n' "$1" "$2"; }

# --- flags ------------------------------------------------------------------
SKIP_DOCKER=0
if [ "$1" = "--no-docker" ]; then SKIP_DOCKER=1; shift; fi
MOUNTS=("$@")
[ ${#MOUNTS[@]} -eq 0 ] && MOUNTS=(/ /boot/firmware)

# --- thermal / power (the headline metrics) ---------------------------------
# vcgencmd is available to members of the video group; no sudo needed.
# Sticky "has happened since boot" bits are never cleared — a transient
# brown-out that already recovered still points at a marginal PSU.
emit TEMP     "$(vcgencmd measure_temp 2>/dev/null)"
emit VOLTS    "$(vcgencmd measure_volts core 2>/dev/null)"
emit CLOCK    "$(vcgencmd measure_clock arm 2>/dev/null)"
emit THROTTLE "$(vcgencmd get_throttled 2>/dev/null)"

# --- cpu --------------------------------------------------------------------
read -r l1 l5 l15 _ < /proc/loadavg 2>/dev/null
emit LOAD "${l1:-} ${l5:-} ${l15:-}"

# Pure-glob counts: no ls/grep/nproc fork.
cores=0; for _d in /sys/devices/system/cpu/cpu[0-9]*; do [ -e "$_d" ] && cores=$((cores+1)); done
procs=0; for _d in /proc/[0-9]*;             do [ -e "$_d" ] && procs=$((procs+1)); done
emit CORES "$cores"
emit PROCS "$procs"

gov="";  [ -r /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor ]  && read -r gov  < /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor
khz="";  [ -r /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq  ]  && read -r khz  < /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq
emit GOVERNOR "$gov"
emit CPUFREQ "$khz"

# --- memory (kB -> bytes; used is total-available, the modern reading) ------
mem_total=0; mem_avail=0; swap_total=0; swap_free=0
while read -r k v _; do
  case "$k" in
    MemTotal:)     mem_total=$v ;;
    MemAvailable:) mem_avail=$v ;;
    SwapTotal:)    swap_total=$v ;;
    SwapFree:)     swap_free=$v ;;
  esac
done < /proc/meminfo
emit MEM   "$((mem_total*1024)),$(((mem_total-mem_avail)*1024)),$((mem_avail*1024))"
emit SWAP  "$((swap_total*1024)),$(((swap_total-swap_free)*1024))"

# --- uptime -----------------------------------------------------------------
up=""; read -r up _ < /proc/uptime 2>/dev/null
emit UPTIME "$up"

# --- storage ----------------------------------------------------------------
# The requested mount list is emitted so the caller can tell "absent" from
# "unreported": a `nofail` mount that is not attached yields no df row at all.
emit MOUNTS "$(IFS=,; echo "${MOUNTS[*]}")"
df -P -B1 "${MOUNTS[@]}" 2>/dev/null | while read -r _fs _bs used _avail pct mnt; do
  case "$_fs" in Filesystem|"") continue;; esac   # skip the header row
  emit DF "$mnt|$used|$_bs|${pct%%%}"
done
df -Pi "${MOUNTS[@]}" 2>/dev/null | while read -r _fs _ib _iu _iav _ipct mnt; do
  case "$_fs" in Filesystem|"") continue;; esac
  emit INODE "$mnt|$_iu"
done

# --- containers (~145ms, the most expensive call here) -----------------------
# The caller passes --no-docker to reuse a recent result from its own cache;
# container lists change far more slowly than the rest of this data.
if [ "$SKIP_DOCKER" -eq 0 ]; then
  docker ps --format '{{.Names}}|{{.Status}}' 2>/dev/null | while IFS= read -r line; do
    [ -n "$line" ] && printf '##DOCKER##%s\n' "$line"
  done
  emit DOCKERRUNNING "$(docker ps -q 2>/dev/null | wc -l | tr -d ' ')"
fi

# --- services ---------------------------------------------------------------
emit FAILED "$(systemctl --failed --no-legend --plain 2>/dev/null | grep -c .)"

# --- network ----------------------------------------------------------------
defif=$(ip route show default 2>/dev/null | awk '/^default/{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')
emit DEFIF "$defif"
if [ -n "$defif" ]; then
  rx=""; tx=""; lnk=""; v4=""
  [ -r "/sys/class/net/$defif/statistics/rx_bytes" ] && read -r rx < "/sys/class/net/$defif/statistics/rx_bytes"
  [ -r "/sys/class/net/$defif/statistics/tx_bytes" ] && read -r tx < "/sys/class/net/$defif/statistics/tx_bytes"
  [ -r "/sys/class/net/$defif/operstate" ]           && read -r lnk < "/sys/class/net/$defif/operstate"
  emit NETRX "$rx"; emit NETTX "$tx"; emit NETLINK "$lnk"
  v4=$(ip -4 -br addr show "$defif" 2>/dev/null | awk '{print $3}' | cut -d/ -f1)
  emit IPV4 "$v4"
fi
emit TSIP "$(tailscale status --peers=false 2>/dev/null | head -1 | awk '{print $1}')"

# --- top consumers (one ps fork; awk picks top-3 by cpu and by mem) ---------
ps -eo pcpu,pmem,comm --no-headers 2>/dev/null | awk '
  { c=$1+0; m=$2+0; n=$3; for(i=4;i<=NF;i++) n=n" "$i
    if (nc<3) { tc[nc]=c; tn[nc]=n; nc++ }
    else { k=0; for(i=1;i<3;i++) if (tc[i]<tc[k]) k=i; if (c>tc[k]) { tc[k]=c; tn[k]=n } }
    if (nm<3) { tm[nm]=m; tn2[nm]=n; nm++ }
    else { k=0; for(i=1;i<3;i++) if (tm[i]<tm[k]) k=i; if (m>tm[k]) { tm[k]=m; tn2[k]=n } }
  }
  END {
    s=""; for(i=0;i<nc;i++) s=s tn[i] ":" tc[i] ";"
    print "##TOPCPU##" s
    s=""; for(i=0;i<nm;i++) s=s tn2[i] ":" tm[i] ";"
    print "##TOPMEM##" s
  }'

exit 0
