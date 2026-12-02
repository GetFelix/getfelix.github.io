# Lab for chapter 3.2, Recovery: inspect a damaged tail.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it. Everything is
# damaged in copies, in the current directory. The broker's own data
# directory is only read.

# ANCHOR: publish
for n in 1 2 3 4 5; do felixctl pub orders "order-$n"; done
# ANCHOR_END: publish

# ANCHOR: copy
sleep 1
S=${TMPDIR:-/tmp}/felix-cluster.json
LIVE=$(dirname "$(jq -r '.nodes[0].cert_file' "$S")")/storage
cp -R "$LIVE" copy
felixctl data inspect segments copy
felixctl data inspect segments copy --json |
  jq -c 'select(.store == "stream") | {synced: .durable_mark.synced_bytes, size: .segments[0].size_bytes}'
# ANCHOR_END: copy

# ANCHOR: records
felixctl data inspect records copy t1/ns/orders/0 --offset 0
# ANCHOR_END: records

# ANCHOR: tear
cp -R copy torn
LOG=$(ls torn/t1_ns_orders_0-*/*.log | tail -n 1)
truncate -s -3 "$LOG"
felixctl data inspect segments torn || echo "exit status $?"
# ANCHOR_END: tear

# ANCHOR: tear-records
felixctl data inspect records torn t1/ns/orders/0 --damage --around 3 || echo "exit status $?"
# ANCHOR_END: tear-records

# ANCHOR: flip
cp -R copy rotted
LOG=$(ls rotted/t1_ns_orders_0-*/*.log | tail -n 1)
AT=$(grep -abo 'order-2' "$LOG" | cut -d: -f1)
printf 'X' | dd of="$LOG" bs=1 seek="$AT" conv=notrunc 2>/dev/null
felixctl data inspect segments rotted || echo "exit status $?"
# ANCHOR_END: flip

# ANCHOR: flip-records
felixctl data inspect records rotted t1/ns/orders/0 --damage --around 3 || echo "exit status $?"
# ANCHOR_END: flip-records

# ANCHOR: opt-in
felixctl data inspect segments rotted --repair-checksum-tail || echo "exit status $?"
# ANCHOR_END: opt-in

# ANCHOR: remove
rm -r copy torn rotted
# ANCHOR_END: remove
