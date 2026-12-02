# Lab for chapter 10.5, Scaling and moving shards: drain a broker, read what
# placement would write for it, check whether the drain has finished, and
# cancel it. Run after "Running the labs" in the book's introduction, with:
#   felix-cluster up --nodes 3 --shards 3 --replication-factor 2

# ANCHOR: before
felixctl node ls
felixctl shard ls
# ANCHOR_END: before

# ANCHOR: refused
felixctl node drain broker-2 --yes || echo "exit code $?"
# ANCHOR_END: refused

# ANCHOR: drain
TOKEN=$(cat "$(ls -t "${TMPDIR:-/tmp}"/.tmp*/broker-2/node.token | head -1)")
FELIX_CONTROLPLANE_TOKEN=$TOKEN felixctl node drain broker-2 --yes
felixctl node ls
# ANCHOR_END: drain

# ANCHOR: plan
felixctl placement plan
# ANCHOR_END: plan

# ANCHOR: serving
for key in a b c d e f; do
  felixctl pub orders --key "$key" "during-$key"
done
felixctl sub orders --from earliest --format offsets --count 7
# ANCHOR_END: serving

# ANCHOR: finished
sleep 10
felixctl shard ls --leader broker-2
felixctl shard ls --json | jq -r '.shards[]
  | select(.leader == "broker-2" or any(.replicas[]; . == "broker-2"))
  | "\(.stream)/\(.shard): leader \(.leader), followers \(.replicas | join(","))"'
felixctl shard moves
S=${TMPDIR:-/tmp}/felix-cluster.json
for addr in $(jq -r '.nodes[].metrics_addr' "$S"); do
  curl -sS "http://$addr/metrics" | grep '^felix_broker_raft_shards_off_placement '
done
# ANCHOR_END: finished

# ANCHOR: undrain
S=${TMPDIR:-/tmp}/felix-cluster.json
TOKEN=$(cat "$(ls -t "${TMPDIR:-/tmp}"/.tmp*/broker-2/node.token | head -1)")
curl -sS --fail-with-body -X PATCH \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"lifecycle":"live"}' "$(jq -r .control_plane "$S")/v1/nodes/broker-2" \
  | jq -r '"\(.node_id): \(.status.lifecycle)"'
felixctl node ls
felixctl placement plan
# ANCHOR_END: undrain
