#!/bin/sh
# Shared backup spine: a real spine failure (every link of the last plane's spines cut) with and
# without the backup standing in (injected_churn.plane_failover_test, scenario plane-failover).
# Every host moves once before the cut, once during the outage and once after the spines return.
#
# usage: sh campaign/failover.sh campaign/failover.list
# Each list line: label planes spines leaves hosts backup fail_one gr down seed
#   backup   1: add the shared backup spine (Experiment.backup_spine)
#   fail_one 1: cut only the first spine of the plane (for planes with 2 spines)
#   gr       1: BGP graceful restart on every router before the failure
#   down     seconds the links stay down
# Results: scenarios.json in each run directory under $OUT/runs; summarise with failover_summary.py.
HERE=$(cd "$(dirname "$0")/.." && pwd)            # bgp_evpn_capstone
TOPO=$(cd "$HERE/.." && pwd)                       # tests/topotests
OUT=${OUT:-$HOME/capstone-runs/failover}
RUNS=$OUT/runs; mkdir -p "$RUNS"
RESULTS=$OUT/failover-results.txt

while read label P SP L H BACKUP ONE GR DOWN SEED; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  b=false; [ "$BACKUP" = 1 ] && b=true
  exp=$(printf '{"robots":4,"active":4,"leaves":%s,"spines":%s,"planes":%s,"backup_spine":%s,"cycles":1,"interval":10,"recovery":5,"pattern":"burst","profile":"reference","capture":false,"mobility":"prewired"}' "$L" "$SP" "$P" "$b")
  log=$OUT/$label.log
  t0=$(date +%s); minfree=99999999
  ( cd "$TOPO" && sudo env CAPSTONE_EXPERIMENT="$exp" MOBILITY_HOLD_SECONDS=0 ENABLE_LIVE_ROUTE_GRAPH=false \
      EVPN_MONITOR_OUTPUT="$RUNS" CAPSTONE_INJECT_HOSTS="$H" CAPSTONE_INJECT_WAVES=1 CAPSTONE_INJECT_TIMEOUT=300 \
      CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_INJECT_SEED="${SEED:-1}" CAPSTONE_INJECT_LIGHT=1 \
      CAPSTONE_INJECT_SCENARIOS=plane-failover CAPSTONE_FAIL_ONE="$ONE" CAPSTONE_PLANE_GR="$GR" \
      CAPSTONE_PLANE_DOWN_SECONDS="$DOWN" CAPSTONE_DAD_OFF=1 \
      python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py > "$log" 2>&1 ) & RP=$!
  stopped=""
  while [ -d /proc/$RP ]; do
    a=$(awk '/MemAvailable/{print $2}' /proc/meminfo); [ "$a" -lt "$minfree" ] && minfree=$a
    if [ "$a" -lt 900000 ]; then stopped="LOW-MEMORY"; elif [ $(( $(date +%s) - t0 )) -gt ${MAXSEC:-3600} ]; then stopped="TIME-LIMIT"; fi
    if [ -n "$stopped" ]; then sudo pkill -INT -f "pytest -[s]"; sleep 60; sudo pkill -9 -f "pytest -[s]"; break; fi
    sleep 1
  done
  wait $RP 2>/dev/null
  if pgrep -f "munet/mutini[.]py" >/dev/null && ! pgrep -f "pytest -[s]" >/dev/null; then
    sudo pkill -TERM -f "^/usr/lib/frr/(zebra|bgpd|staticd|mgmtd|watchfrr)"; sleep 3
    sudo pkill -TERM -f "munet/mutini[.]py"; sleep 5; sudo pkill -9 -f "munet/mutini[.]py"; fi
  d=$(ls -td "$RUNS"/*/ 2>/dev/null | head -1)
  echo "### $label planes=$P spines=$SP leaves=$L hosts=$H backup=$BACKUP fail_one=$ONE gr=$GR down=$DOWN seed=${SEED:-1} $(basename "$d") $(grep -oE '[0-9]+ (passed|failed)[^=]*' "$log" | tail -1) min MemAvailable $minfree kB wall $(( $(date +%s) - t0 ))s ${stopped}" >> "$RESULTS"
done < "$1"
echo "LIST DONE $1" >> "$RESULTS"
