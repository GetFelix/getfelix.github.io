# Lab for chapter 6.6, Atomic commits and keyed state: commit an event with
# state, read both, and make two conditional commits from one read.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.

# ANCHOR: place
BROKER=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
commit-an-event-with-state "$BROKER" place
# ANCHOR_END: place

# ANCHOR: read
BROKER=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
commit-an-event-with-state "$BROKER" read
# ANCHOR_END: read

# ANCHOR: subscribe
felixctl sub orders --from earliest --format offsets --count 2
# ANCHOR_END: subscribe

# ANCHOR: race
BROKER=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
commit-an-event-with-state "$BROKER" race
# ANCHOR_END: race

# ANCHOR: read-after
BROKER=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
commit-an-event-with-state "$BROKER" read
# ANCHOR_END: read-after

# ANCHOR: publish
felixctl pub orders 'order-43 placed'
# ANCHOR_END: publish

# ANCHOR: subscribe-after
felixctl sub orders --from earliest --format offsets --count 4
# ANCHOR_END: subscribe-after

# ANCHOR: retry
BROKER=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
commit-an-event-with-state "$BROKER" retry
# ANCHOR_END: retry
