# Lab for chapter 2.4, Fanout: one publish, many subscribers, one of them slow.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.

# ANCHOR: burst
S=${TMPDIR:-/tmp}/felix-cluster.json
one-publish-many-subscribers t1 ns orders token.jwt brokers.pem \
  "$(jq -r '.nodes[0].client_addr' "$S")" 300
# ANCHOR_END: burst

# ANCHOR: drops
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s "http://$M/metrics" | grep -E '^felix_sub_queue_dropped_total'
# ANCHOR_END: drops
