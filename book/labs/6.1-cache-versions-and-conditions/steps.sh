# Lab for chapter 6.1, Caches: versions and conditional writes.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.
# The steps share state through files in the directory they run in.

# ANCHOR: connect
S=${TMPDIR:-/tmp}/felix-cluster.json
jq -r '.tenant_id, .namespace, .nodes[].client_addr' "$S" > lab.conf
# ANCHOR_END: connect

# ANCHOR: put
felixctl cache put users user-1 ada
# ANCHOR_END: put

# ANCHOR: get
cache-versions-and-conditions get users user-1 | tee first
# ANCHOR_END: get

# ANCHOR: overwrite
felixctl cache put users user-1 grace
cache-versions-and-conditions get users user-1
# ANCHOR_END: overwrite

# ANCHOR: stale-put
cache-versions-and-conditions put-if-version users user-1 hopper "$(awk '{print $2+0}' first)"
# ANCHOR_END: stale-put

# ANCHOR: put-if-absent
cache-versions-and-conditions put-if-absent users user-1 hopper
# ANCHOR_END: put-if-absent

# ANCHOR: delete
felixctl cache del users user-1
cache-versions-and-conditions get users user-1
cache-versions-and-conditions put-if-absent users user-1 hopper
# ANCHOR_END: delete

# ANCHOR: ttl
felixctl cache put users session-1 token --ttl-ms 2000
cache-versions-and-conditions get users session-1
sleep 3
cache-versions-and-conditions get users session-1
# ANCHOR_END: ttl
