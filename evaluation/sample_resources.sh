#!/usr/bin/env bash
# Usage: ./sample_resources.sh <run_dir> [pause_seconds]      (stop with Ctrl-C)
# Samples CPU and memory of the Fabric containers (peers, orderer, chaincode) and of the gateway and controller
# Node.js processes. pause_seconds is the wait between rounds (default 5); each round also takes about 1-2 s
# because `docker stats` is slow, so samples are roughly pause + 2 s apart.
set -uo pipefail
run_dir="${1:?usage: $0 <run_dir> [pause_seconds]}"
pause="${2:-5}"
mkdir -p "$run_dir"
out="$run_dir/resource_samples.csv"
echo 'timestamp_ms,container,cpu_percent,memory_usage' > "$out"
clk=$(getconf CLK_TCK)
declare -A prev_ticks prev_ms

# CPU of a plain process from /proc deltas (100 = one full core, same scale as docker stats); memory = resident set
sample_proc() {   # $1 label, $2 regex matched against the command line (must start with node)
  local pid ticks rss now
  pid=$(pgrep -f "$2" | head -n1)
  [ -n "$pid" ] && [ -r "/proc/$pid/stat" ] || return 0
  ticks=$(awk '{print $14+$15}' "/proc/$pid/stat" 2>/dev/null) || return 0
  rss=$(awk '/^VmRSS/ {print $2}' "/proc/$pid/status" 2>/dev/null)
  now=$(date +%s%3N)
  if [ -n "${prev_ticks[$1]:-}" ]; then
    awk -v t="$ticks" -v p="${prev_ticks[$1]}" -v n="$now" -v q="${prev_ms[$1]}" -v c="$clk" -v lab="$1" -v rss="$rss" \
      'BEGIN { dt = (n - q) / 1000; if (dt > 0) printf "%d,%s,%.1f,%s KiB\n", n, lab, 100 * ((t - p) / c) / dt, rss }' >> "$out"
  fi
  prev_ticks[$1]=$ticks; prev_ms[$1]=$now
}

while true; do
  stats=$(docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}}' 2>/dev/null)
  ts=$(date +%s%3N)
  while IFS=, read -r name cpu mem; do
    case "$name" in
      peer*|orderer*|dev-*) echo "$ts,$name,${cpu%\%},$mem" >> "$out" ;;
    esac
  done <<< "$stats"
  sample_proc gateway '^(\S*/)?node .*gateway/app.js'
  sample_proc controller '^(\S*/)?node .*controller/listener.js'
  sleep "$pause"
done
