# Lab for chapter 9.2, History checking and the cluster harness: run a fault
# campaign and read the checker's verdict. The campaign is a cargo test that
# starts its own three-broker cluster, so these steps do not use the lab's
# `felix-cluster up` cluster or felixctl. They run in a felix checkout at the
# book's tag; CHECKOUT is the path of that checkout.

# ANCHOR: build-broker
cd "$CHECKOUT"
cargo build -p felix-broker-service --bin felix-broker --features fault-injection
# ANCHOR_END: build-broker

# ANCHOR: campaign
cd "$CHECKOUT"
cargo test -p felix-cluster --test history a_fault_campaign_keeps_quorum_histories_valid -- --nocapture
# ANCHOR_END: campaign

# ANCHOR: lost-write
cd "$CHECKOUT"
cargo test -p felix-cluster --lib history::checker::tests::an_acknowledged_append_missing_from_the_final_read_is_lost
# ANCHOR_END: lost-write
