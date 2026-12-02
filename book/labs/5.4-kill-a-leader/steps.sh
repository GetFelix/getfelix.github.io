# Lab for chapter 5.4, Terms, leases and fences: stop a shard's leader, watch
# another broker take a higher term, and bring the first one back. Run after
# "Running the labs" in the book's introduction, with a three-broker cluster
# whose stream has three copies of its one shard:
#   felix-cluster up --nodes 3 --replication-factor 3

# ANCHOR: leader
felixctl topology orders
# ANCHOR_END: leader

# ANCHOR: publish-before
felixctl pub orders 'before-1'
felixctl pub orders 'before-2'
# ANCHOR_END: publish-before

# ANCHOR: stop
S=${TMPDIR:-/tmp}/felix-cluster.json
LEADER=$(felixctl topology orders --json | jq -r '.shard_owners[0].leader')
ADDR=$(jq -r --arg n "$LEADER" '.nodes[] | select(.node_id == $n).client_addr' "$S")
PID=$(lsof -nP -t -a -c felix-broker -iUDP@"$ADDR")
echo "$LEADER $PID" > stopped.txt
kill -STOP "$PID"
echo "stopped $LEADER, process $PID"
# ANCHOR_END: stop

# ANCHOR: publish-during
until felixctl pub orders 'during-1'; do sleep 1; done
until felixctl pub orders 'during-2'; do sleep 1; done
# ANCHOR_END: publish-during

# ANCHOR: new-leader
felixctl topology orders
# ANCHOR_END: new-leader

# ANCHOR: resume
read -r OLD PID < stopped.txt
kill -CONT "$PID"
echo "resumed $OLD, process $PID"
sleep 2
# ANCHOR_END: resume

# ANCHOR: rejoin
read -r OLD PID < stopped.txt
sed -E 's/\x1b\[[0-9;]*m//g' "${TMPDIR:-/tmp}"/.tmp*/"$OLD"/broker.log \
  | grep -E 'vote is changing from <T[0-9]+-N[^>]*:Q> to <T[0-9]+-N[^>]*:Q>' \
  | sed -E 's/.*from <T([0-9]+)-N(broker-[0-9]+)#[0-9]+:Q> to <T([0-9]+)-N(broker-[0-9]+)#[0-9]+:Q>.*/\2 led term \1 and now follows \4 in term \3/'
rm stopped.txt
# ANCHOR_END: rejoin
