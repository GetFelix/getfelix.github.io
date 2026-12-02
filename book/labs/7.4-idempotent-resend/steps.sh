# Lab for chapter 7.4, Unknown outcomes and retries: resend a batch under the
# same sequence. Run after "Running the labs" in the book's introduction, with
# a one-broker cluster.

# ANCHOR: resend
S=${TMPDIR:-/tmp}/felix-cluster.json
idempotent-resend t1 ns orders token.jwt brokers.pem \
  "$(jq -r '.nodes[0].client_addr' "$S")"
# ANCHOR_END: resend

# ANCHOR: read
felixctl sub orders --from earliest --format offsets --count 5
# ANCHOR_END: read
