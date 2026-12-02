# Lab for chapter 5.10, Thousands of groups per broker: 128 shards on three
# brokers, the cost of the idle groups, and the elections after a broker dies.
# Run after "Running the labs" in the book's introduction, with a cluster of
# three brokers and a stream of 128 shards at three copies each:
#   FELIX_TEST_TIMEOUT_SCALE=6 felix-cluster up --nodes 3 --shards 128 --replication-factor 3

# ANCHOR: groups
felixctl topology orders --json | jq -r '
  .shard_owners as $s
  | ($s | map(.leader) | unique[]) as $n
  | "\($n) holds \([$s[] | select(.leader == $n or any(.replicas[]; . == $n))] | length) groups and leads \([$s[] | select(.leader == $n)] | length)"'
# ANCHOR_END: groups

# ANCHOR: idle-cpu
S=${TMPDIR:-/tmp}/felix-cluster.json
cpu() { ps -o cputime= -p "$1" | awk -F: '{s = 0; for (i = 1; i <= NF; i++) s = s * 60 + $i; print s}'; }
sleep 10
for N in broker-0 broker-1 broker-2; do
  ADDR=$(jq -r --arg n "$N" '.nodes[] | select(.node_id == $n).client_addr' "$S")
  PID=$(lsof -nP -t -a -c felix-broker -iUDP@"$ADDR")
  BEFORE=$(cpu "$PID"); sleep 10; AFTER=$(cpu "$PID")
  echo "$BEFORE $AFTER" | awk -v n="$N" '{printf "%s %.1f%% of one core\n", n, ($2 - $1) * 10}'
done
# ANCHOR_END: idle-cpu

# ANCHOR: stop
S=${TMPDIR:-/tmp}/felix-cluster.json
ADDR=$(jq -r '.nodes[] | select(.node_id == "broker-0").client_addr' "$S")
PID=$(lsof -nP -t -a -c felix-broker -iUDP@"$ADDR")
kill -9 "$PID"
echo "killed broker-0, process $PID"
# ANCHOR_END: stop

# ANCHOR: watch
S=${TMPDIR:-/tmp}/felix-cluster.json
SECONDS=0
while [ "$SECONDS" -lt 80 ]; do
  DEAD=$(felixctl topology orders --json | jq '[.shard_owners[] | select(.leader == "broker-0")] | length')
  ELECTIONS=$(for M in $(jq -r '.nodes[1:][].metrics_addr' "$S"); do curl -s "http://$M/metrics"; done |
    awk '/^felix_broker_raft_elections_in_flight /{r += $2} /^felix_broker_raft_elections_waiting /{w += $2} END{print r, w}')
  LINE="$DEAD shards still led by broker-0, elections running/waiting: $ELECTIONS"
  [ "$LINE" != "$LAST" ] && echo "after ${SECONDS}s: $LINE"
  LAST=$LINE
  [ "$DEAD" = 0 ] && break
  sleep 1
done
# ANCHOR_END: watch

# ANCHOR: groups-after
felixctl topology orders --json | jq -r '
  .shard_owners as $s
  | ($s | map(.leader) | unique[]) as $n
  | "\($n) holds \([$s[] | select(.leader == $n or any(.replicas[]; . == $n))] | length) groups and leads \([$s[] | select(.leader == $n)] | length)"'
# ANCHOR_END: groups-after
