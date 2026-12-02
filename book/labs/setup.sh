# The reader's setup for every lab, quoted by the book's introduction
# ("Running the labs"). book/run_labs.py runs the same build command and the
# `context` step; it starts the cluster itself, in the background.
# Run each step from the root of a felix checkout at the book's tag.

# ANCHOR: build
cargo build --release -p felix-broker-service -p felix-cluster -p felixctl \
  --bin felix-broker --bin felix-cluster --bin felixctl
# ANCHOR_END: build

# ANCHOR: path
export PATH="$(cargo metadata --no-deps --format-version 1 | jq -r .target_directory)/release:$PATH"
# ANCHOR_END: path

# ANCHOR: up
export FELIX_DURABLE_SEGMENT_BYTES=1048576 FELIX_DURABLE_PREALLOCATE=false
felix-cluster up --nodes 1
# ANCHOR_END: up

# ANCHOR: context
S=${TMPDIR:-/tmp}/felix-cluster.json
cat $(jq -r '.nodes[].cert_file' "$S") > brokers.pem
jq -r .client_token "$S" > token.jwt

felixctl context add lab --replace --use \
  --brokers "$(jq -r '[.nodes[].client_addr] | join(",")' "$S")" \
  --tenant "$(jq -r .tenant_id "$S")" \
  --namespace "$(jq -r .namespace "$S")" \
  --token-file token.jwt \
  --ca-file brokers.pem \
  --controlplane-url "$(jq -r .control_plane "$S")" \
  --controlplane-token "$(jq -r .admin_token "$S")"
# ANCHOR_END: context

# ANCHOR: clean
felixctl context rm lab
rm brokers.pem token.jwt
# ANCHOR_END: clean
