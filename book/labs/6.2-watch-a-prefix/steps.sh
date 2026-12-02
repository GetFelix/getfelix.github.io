# Lab for chapter 6.2, Cache watches: watch a prefix, then resume it.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.
# The steps share state through files in the directory they run in.

# ANCHOR: seed
felixctl cache put users user/1 ada
felixctl cache put users user/2 grace
# ANCHOR_END: seed

# ANCHOR: watch
felixctl cache watch users --prefix user/ --retained --count 5 --json | tee watch.jsonl
# ANCHOR_END: watch

# ANCHOR: change
felixctl cache put users user/1 lovelace
felixctl cache put users order/1 widget
felixctl cache del users user/9
felixctl cache del users user/2
felixctl cache put users user/3 hopper
# ANCHOR_END: change

# ANCHOR: miss
felixctl cache put users user/1 countess
felixctl cache del users user/3
felixctl cache put users order/2 gadget
felixctl cache put users user/4 turing
# ANCHOR_END: miss

# ANCHOR: connect
S=${TMPDIR:-/tmp}/felix-cluster.json
jq -r '.tenant_id, .namespace, .nodes[].client_addr' "$S" > lab.conf
# ANCHOR_END: connect

# ANCHOR: resume
NEXT=$(( $(tail -n 1 watch.jsonl | jq .offset) + 1 ))
watch-a-prefix users user/ "$NEXT" 3
# ANCHOR_END: resume

# ANCHOR: resume-key
NEXT=$(( $(tail -n 1 watch.jsonl | jq .offset) + 1 ))
felixctl cache watch users --key user/1 --from "$NEXT" --count 1 --json
# ANCHOR_END: resume-key
