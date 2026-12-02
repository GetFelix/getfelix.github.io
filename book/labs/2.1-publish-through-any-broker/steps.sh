# Lab for chapter 2.1, A publish arrives: publish through a broker that does
# not lead the shard. Run after "Running the labs" in the book's introduction,
# with a three-broker cluster whose stream has four shards, three copies each:
#   felix-cluster up --nodes 3 --shards 4 --replication-factor 3

# ANCHOR: topology
felixctl topology orders
# ANCHOR_END: topology

# ANCHOR: publish-each
S=${TMPDIR:-/tmp}/felix-cluster.json
publish-through-any-broker t1 ns orders token.jwt brokers.pem \
  $(jq -r '.nodes[].client_addr' "$S")
# ANCHOR_END: publish-each

# ANCHOR: read
felixctl sub orders --shard 2 --from earliest --format offsets --count 3
# ANCHOR_END: read
