# Lab for chapter 3.4, Retention and trimming: retention hides old records.
# Run after "Running the labs" in the book's introduction, with
# FELIX_DURABLE_RETENTION_INTERVAL_SECONDS=2 also exported before
# felix-cluster up: a one-broker cluster is up and felixctl's current context
# points at it. The steps share state through files in the directory they
# run in.

# ANCHOR: publish-first
felixctl pub orders 'order-1' | tee order-1.published
# ANCHOR_END: publish-first

# ANCHOR: fill
head -c 65536 /dev/zero | tr '\0' x > block
felixctl pub orders --file block --count 48 | tail -n 1
# ANCHOR_END: fill

# ANCHOR: segments-before
BROKER=$(dirname "$(jq -r '.nodes[0].cert_file' "${TMPDIR:-/tmp}/felix-cluster.json")")
(cd "$BROKER"/storage/t1_ns_orders_0-* && wc -c *.log)
# ANCHOR_END: segments-before

# ANCHOR: read-before
felixctl sub orders --from 0 --format offsets --count 2
# ANCHOR_END: read-before

# ANCHOR: set-retention
felixctl stream set orders --retention-bytes 1048576
# ANCHOR_END: set-retention

# ANCHOR: refused
while felixctl sub orders --from 0 --count 1 >/dev/null 2>&1; do sleep 1; done
felixctl sub orders --from 0 --count 1 || echo "exit status $?"
felixctl sub orders --from "$(awk '{print $NF}' order-1.published)" --count 1 || echo "exit status $?"
# ANCHOR_END: refused

# ANCHOR: earliest
felixctl sub orders --from earliest --format offsets --count 1 | cut -c 1-40
# ANCHOR_END: earliest

# ANCHOR: segments-after
BROKER=$(dirname "$(jq -r '.nodes[0].cert_file' "${TMPDIR:-/tmp}/felix-cluster.json")")
sleep 3
(cd "$BROKER"/storage/t1_ns_orders_0-* && wc -c *.log raft-snapshot)
# ANCHOR_END: segments-after
