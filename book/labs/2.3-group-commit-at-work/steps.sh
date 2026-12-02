# Lab for chapter 2.3, Making it durable: one fsync serving many appends.
# Run after "Running the labs" in the book's introduction, with a one-broker
# cluster started with one more setting:
#   export FELIX_DURABLE_FSYNC_MODE=on_commit

# ANCHOR: alone
felixctl bench ingest orders --concurrency 1 --batch 1 --in-flight 1 --total 300
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s "http://$M/metrics" | grep -E '^felix_storage_sync_batch_appends_(sum|count) ' | tee alone.txt
# ANCHOR_END: alone

# ANCHOR: crowd
felixctl bench ingest orders --concurrency 32 --batch 1 --in-flight 1 --total 6000
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s "http://$M/metrics" | grep -E '^felix_storage_sync_batch_appends_(sum|count) ' | tee crowd.txt
# ANCHOR_END: crowd

# ANCHOR: compare
awk 'FILENAME == "alone.txt" { a[$1] = $2; next }
     { c[$1] = $2 - a[$1] }
     END {
       s = "felix_storage_sync_batch_appends_sum"; n = "felix_storage_sync_batch_appends_count"
       printf "one publisher:  %4d appends, %3d flushes, %4.1f appends per flush\n", a[s], a[n], a[s] / a[n]
       printf "32 publishers:  %4d appends, %3d flushes, %4.1f appends per flush\n", c[s], c[n], c[s] / c[n]
     }' alone.txt crowd.txt
# ANCHOR_END: compare
