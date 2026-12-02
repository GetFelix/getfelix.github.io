# Lab for chapter 7.5, Subscribing across brokers: read every shard of a
# stream, save one offset per shard, stop, and resume. Run after "Running the
# labs" in the book's introduction, with a three-broker cluster whose stream
# has four shards, three copies each:
#   felix-cluster up --nodes 3 --shards 4 --replication-factor 3

# ANCHOR: owners
felixctl topology orders
# ANCHOR_END: owners

# ANCHOR: publish
for n in 1 2 3; do
  for d in 1 2 3 4 5 6; do
    felixctl pub orders --key "device-$d" "device-$d $n"
  done
done
# ANCHOR_END: publish

# ANCHOR: first-read
S=${TMPDIR:-/tmp}/felix-cluster.json
sharded-subscription-checkpoint t1 ns orders token.jwt brokers.pem \
  "$(jq -r '.nodes[0].client_addr' "$S")" checkpoint.txt 12 | tee first.txt
# ANCHOR_END: first-read

# ANCHOR: checkpoint
cat checkpoint.txt
# ANCHOR_END: checkpoint

# ANCHOR: publish-away
for n in 4 5; do
  for d in 1 2 3 4 5 6; do
    felixctl pub orders --key "device-$d" "device-$d $n"
  done
done
# ANCHOR_END: publish-away

# ANCHOR: resume
S=${TMPDIR:-/tmp}/felix-cluster.json
sharded-subscription-checkpoint t1 ns orders token.jwt brokers.pem \
  "$(jq -r '.nodes[0].client_addr' "$S")" checkpoint.txt 100 | tee resumed.txt
# ANCHOR_END: resume

# ANCHOR: check
cat first.txt resumed.txt |
  awk '$5 ~ /^device-/ { got[$5] = got[$5] " " $6; on[$5] = $2 }
       END { for (d in got) print d " on shard " on[d] ":" got[d] }' |
  sort
rm checkpoint.txt first.txt resumed.txt
# ANCHOR_END: check
