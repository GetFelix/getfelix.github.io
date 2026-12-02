# Lab for chapter 5.2, The control plane: read what the control plane holds,
# what it would place, and which commands it answers. Run after "Running the
# labs" in the book's introduction, with a three-broker cluster whose stream
# has three shards of three copies:
#   felix-cluster up --nodes 3 --shards 3 --replication-factor 3

# ANCHOR: brokers
felixctl node ls
# ANCHOR_END: brokers

# ANCHOR: features
felixctl features ls --json |
  jq '{serving_nodes, supported: (.supported | length), enabled: (.enabled | length),
       not_enabled: (.supported - .enabled)}'
# ANCHOR_END: features

# ANCHOR: assignments
felixctl shard ls --name orders
# ANCHOR_END: assignments

# ANCHOR: target
felixctl shard ls --name orders --json |
  jq '.shards[0] | {leader, replicas, target, voters: .raft_voters.members}'
# ANCHOR_END: target

# ANCHOR: owners
felixctl topology orders
# ANCHOR_END: owners

# ANCHOR: create
felixctl stream create audit --shards 3 --replication 3 --consistency quorum
felixctl stream ls
# ANCHOR_END: create

# ANCHOR: plan
felixctl shard ls --name audit
felixctl placement plan
felixctl placement plan --json |
  jq -c '.items[] | {shard, preferred: .assignment.leader, others: .assignment.replicas}'
# ANCHOR_END: plan

# ANCHOR: unplaced
felixctl pub audit 'audit-1' || echo "exit status $?"
# ANCHOR_END: unplaced

# ANCHOR: no-controlplane
NOWHERE=http://127.0.0.1:1
felixctl --controlplane-url $NOWHERE pub orders 'order-1'
felixctl --controlplane-url $NOWHERE node ls || echo "exit status $?"
felixctl --controlplane-url $NOWHERE topology orders || echo "exit status $?"
# ANCHOR_END: no-controlplane

# ANCHOR: no-broker
felixctl --brokers 127.0.0.1:1 node ls
felixctl --brokers 127.0.0.1:1 pub orders 'order-2' || echo "exit status $?"
# ANCHOR_END: no-broker
