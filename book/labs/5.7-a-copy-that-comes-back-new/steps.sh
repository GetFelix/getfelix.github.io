# Lab for chapter 5.7, Storage and copy identity: stop a broker the way a
# crash would, give its data directory a new storage id, start it again, and
# watch its group seat a new copy. Run after "Running the labs" in the book's
# introduction, with a three-broker cluster whose stream has three copies of
# its one shard, and brokers that fsync on a timer:
#   export FELIX_DURABLE_FSYNC_MODE=periodic
#   felix-cluster up --nodes 3 --replication-factor 3

# ANCHOR: before
for N in broker-0 broker-1 broker-2; do
  DIR=$(echo "${TMPDIR:-/tmp}"/.tmp*/$N/storage)
  SID=$(tail -c +7 "$DIR/storage-id" | head -c 16 | xxd -p)
  COPY=$(felixctl shard ls --name orders --json | jq -r --arg n $N '.shards[0].raft_voters.members[$n]')
  echo "$N storage ${SID:0:8} copy $COPY"
done
# ANCHOR_END: before

# ANCHOR: publish
felixctl pub orders 'order-1'
felixctl pub orders 'order-2'
felixctl pub orders 'order-3'
# ANCHOR_END: publish

# ANCHOR: crash
S=${TMPDIR:-/tmp}/felix-cluster.json
VICTIM=$(felixctl topology orders --json | jq -r '.shard_owners[0].replicas[0]')
ADDR=$(jq -r --arg n "$VICTIM" '.nodes[] | select(.node_id == $n).client_addr' "$S")
PID=$(lsof -nP -t -a -c felix-broker -iUDP@"$ADDR")
ps eww -p "$PID" -o command= | tr ' ' '\n' | grep -E '^(FELIX_|RUST_LOG=|TMPDIR=)' > broker.env
kill -9 "$PID"
echo "$VICTIM" > victim.txt
echo "killed $VICTIM, process $PID"
# ANCHOR_END: crash

# ANCHOR: rotate
VICTIM=$(cat victim.txt)
felix-broker rotate-storage-id --dir "$(echo "${TMPDIR:-/tmp}"/.tmp*/$VICTIM/storage)"
# ANCHOR_END: rotate

# ANCHOR: restart
VICTIM=$(cat victim.txt)
LOG=$(echo "${TMPDIR:-/tmp}"/.tmp*/$VICTIM)/broker.log
env $(cat broker.env) nohup felix-broker >> "$LOG" 2>&1 &
echo $! > restarted.pid
until grep -q 'rotated the shard' "$LOG" 2>/dev/null && felixctl pub orders 'order-4' > /dev/null; do sleep 1; done
echo "$VICTIM is back"
# ANCHOR_END: restart

# ANCHOR: after
until [ "$(felixctl shard ls --name orders --json | jq -r --arg n "$(cat victim.txt)" '.shards[0] | .raft_voters.members[$n] != .raft_seed.members[$n]')" = true ]; do sleep 1; done
for N in broker-0 broker-1 broker-2; do
  DIR=$(echo "${TMPDIR:-/tmp}"/.tmp*/$N/storage)
  SID=$(tail -c +7 "$DIR/storage-id" | head -c 16 | xxd -p)
  COPY=$(felixctl shard ls --name orders --json | jq -r --arg n $N '.shards[0].raft_voters.members[$n]')
  echo "$N storage ${SID:0:8} copy $COPY"
done
# ANCHOR_END: after

# ANCHOR: log
VICTIM=$(cat victim.txt)
sed -E 's/\x1b\[[0-9;]*m//g' "$(echo "${TMPDIR:-/tmp}"/.tmp*/$VICTIM)/broker.log" \
  | grep -E 'gave it a new storage id|rotated the shard.*orders' \
  | sed -E 's/^[^ ]+ +//; s/ (path|dir|previous|root|shard)=[^ ]+//g'
# ANCHOR_END: log

# ANCHOR: stop
kill "$(cat restarted.pid)"
rm -f broker.env victim.txt restarted.pid
# ANCHOR_END: stop
