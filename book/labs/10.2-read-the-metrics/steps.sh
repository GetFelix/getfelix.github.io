# Lab for chapter 10.2, Observability: probe a broker, publish and subscribe,
# and find the chapter's series on its metrics listener. Run after "Running
# the labs" in the book's introduction, with a one-broker cluster started with
# one more setting:
#   export FELIX_DURABLE_FSYNC_MODE=on_commit

# ANCHOR: probes
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
for probe in live ready; do
  curl -s -w "  <- /$probe %{http_code}\n" "http://$M/$probe"
done
# ANCHOR_END: probes

# ANCHOR: traffic
felixctl pub orders 'order-1'
felixctl pub orders 'order-2'
felixctl pub orders 'order-3'
felixctl sub orders --from earliest --format offsets --count 4
# ANCHOR_END: traffic

# ANCHOR: counters
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s "http://$M/metrics" |
  grep -E '^felix_(publish_requests|tenant_(published|delivered)_messages)_total' |
  sort
# ANCHOR_END: counters

# ANCHOR: load
for writer in 1 2 3 4 5 6 7 8; do
  seq 1 50 | felixctl pub orders > /dev/null &
done
wait
echo "8 writers finished"
# ANCHOR_END: load

# ANCHOR: group-commit
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s "http://$M/metrics" |
  grep -E '^felix_(storage_sync_batch_appends|broker_publish_claim_jobs)' |
  grep -E '_sum|_count|quantile="(0.5|0.99|1)"'
# ANCHOR_END: group-commit

# ANCHOR: raft
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s "http://$M/metrics" |
  grep -E '^felix_broker_(raft_shards_[a-z_]+|lease_held|heartbeat_age_seconds) ' |
  sort
# ANCHOR_END: raft

# ANCHOR: absent
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s "http://$M/metrics" > metrics.txt
for name in felix_storage_sync_total felix_storage_sync_failures_total \
    felix_publish_latency_ms felix_storage_sync_batch_appends_bucket; do
  echo "$name: $(grep -c "^$name" metrics.txt) series"
done
rm metrics.txt
# ANCHOR_END: absent
