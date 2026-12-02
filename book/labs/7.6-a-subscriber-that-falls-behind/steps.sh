# Lab for chapter 7.6, Slow consumers: a client with a small queue drops, and
# its subscription ends with SubscriptionLagged. Run after "Running the labs"
# in the book's introduction, with a one-broker cluster.

# ANCHOR: lag
S=${TMPDIR:-/tmp}/felix-cluster.json
a-subscriber-that-falls-behind t1 ns orders token.jwt brokers.pem \
  "$(jq -r '.nodes[0].client_addr' "$S")" 40
# ANCHOR_END: lag
