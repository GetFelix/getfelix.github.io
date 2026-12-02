# Lab for chapter 5.9, Leadership, membership and moves: move a shard's
# leadership to the other member of its group, then drain that broker. Run
# the program below in place of `felix-cluster up`, then point felixctl at it
# as "Running the labs" in the book's introduction shows.

# ANCHOR: host
move-a-shard
# ANCHOR_END: host

# The checker's copy of the setup's context commands, run against the
# cluster the program started.
# ANCHOR: context
S=${TMPDIR:-/tmp}/felix-cluster.json
cat $(jq -r '.nodes[].cert_file' "$S") > brokers.pem
jq -r .client_token "$S" > token.jwt

felixctl context add lab --replace --use \
  --brokers "$(jq -r '[.nodes[].client_addr] | join(",")' "$S")" \
  --tenant "$(jq -r .tenant_id "$S")" \
  --namespace "$(jq -r .namespace "$S")" \
  --token-file token.jwt \
  --ca-file brokers.pem \
  --controlplane-url "$(jq -r .control_plane "$S")" \
  --controlplane-token "$(jq -r .admin_token "$S")"
# ANCHOR_END: context

# ANCHOR: before
felixctl shard ls
# ANCHOR_END: before

# ANCHOR: dry-run
felixctl shard ls --json \
  | jq -r '.shards[] | select(.stream == "orders" and .shard == 0) | .replicas[0]' > to.txt
felixctl shard move orders 0 --to "$(cat to.txt)" --dry-run
# ANCHOR_END: dry-run

# ANCHOR: move
felixctl shard move orders 0 --to "$(cat to.txt)"
sleep 2
felixctl shard moves
felixctl pub orders 'during-the-move'
# ANCHOR_END: move

# ANCHOR: landed
until felixctl shard moves | grep -q 'no moves in progress'; do sleep 1; done
felixctl shard moves
felixctl shard move orders 0 --to "$(cat to.txt)" || true
# ANCHOR_END: landed

# ANCHOR: drain
felixctl node drain "$(cat to.txt)" --yes
felixctl node ls
felixctl placement plan
# ANCHOR_END: drain

# ANCHOR: drained
S=${TMPDIR:-/tmp}/felix-cluster.json
metrics() {
  for a in $(jq -r '.nodes[].metrics_addr' "$S"); do curl -sf "http://$a/metrics"; done
}
quiet=0
until [ "$quiet" -ge 5 ]; do
  sleep 1
  named=$(felixctl shard ls --json | jq --arg n "$(cat to.txt)" \
    '[.shards[] | select(.leader == $n or (.replicas | index($n)))] | length')
  busy=$(metrics | awk '/^felix_broker_raft_membership_converging /{n+=$2} END{print n+0}')
  if [ "$named$busy" = 00 ]; then quiet=$((quiet + 1)); else quiet=0; fi
done
felixctl shard ls
felixctl placement plan
felixctl placement replication
felixctl node ls
# ANCHOR_END: drained

# ANCHOR: group-steps
S=${TMPDIR:-/tmp}/felix-cluster.json
for a in $(jq -r '.nodes[].metrics_addr' "$S"); do curl -sf "http://$a/metrics"; done \
  | awk '/^felix_broker_raft_membership_steps_total/{n[$1]+=$2} END{for (s in n) print s, n[s]}' \
  | sort
# ANCHOR_END: group-steps

# ANCHOR: stop
kill -INT "$(cat host.pid)"
rm to.txt
# ANCHOR_END: stop
