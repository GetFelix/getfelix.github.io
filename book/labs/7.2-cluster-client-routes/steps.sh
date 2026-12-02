# Lab for chapter 7.2, The cluster client: routes it learns.
# Run after "Running the labs" in the book's introduction, with a
# three-broker cluster whose stream has four shards, three copies each:
#   felix-cluster up --nodes 3 --shards 4 --replication-factor 3

# ANCHOR: owners
felixctl topology orders
# ANCHOR_END: owners

# ANCHOR: route
S=${TMPDIR:-/tmp}/felix-cluster.json
cluster-client-routes t1 ns orders token.jwt brokers.pem \
  $(jq -r '.nodes[:2][].client_addr' "$S")
# ANCHOR_END: route
