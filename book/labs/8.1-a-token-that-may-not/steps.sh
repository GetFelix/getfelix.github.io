# Lab for chapter 8.1, Tokens and RBAC: mint a token that may publish to one
# stream, and see a broker refuse it everything else. Run the program below in
# place of `felix-cluster up`, then point felixctl at it as "Running the labs"
# in the book's introduction shows.

# ANCHOR: host
a-token-that-may-not
# ANCHOR_END: host

# The checker's copy of the setup's context commands, run against the
# cluster the program started.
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

# A stand-in identity provider: an RSA key, and its public half as a JWKS.
# ANCHOR: issuer
S=${TMPDIR:-/tmp}/felix-cluster.json
b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
openssl genrsa -out idp.pem 2048 2>/dev/null
n=$(openssl rsa -in idp.pem -noout -modulus | cut -d= -f2 | xxd -r -p | b64url)

jq -n --arg n "$n" '{
  issuer: "https://idp.lab.example",
  audiences: ["felix-lab"],
  jwks: {keys: [{kty: "RSA", kid: "lab-1", alg: "RS256", use: "sig", n: $n, e: "AQAB"}]},
  claim_mappings: {subject_claim: "sub"}
}' > issuer.json

curl -s -o /dev/null -w 'issuer registered: %{http_code}\n' \
  "$(jq -r .control_plane "$S")/v1/tenants/t1/idp-issuers" \
  -H "Authorization: Bearer $(jq -r .admin_token "$S")" \
  -H 'Content-Type: application/json' -d @issuer.json
# ANCHOR_END: issuer

# ANCHOR: grant
principal=$(printf '%s' 'https://idp.lab.example|alice' | openssl dgst -sha256 -r | cut -d' ' -f1)

felixctl --controlplane-token-file rbac.jwt rbac policy add \
  role:orders-writer stream:t1/ns/orders stream.publish
felixctl --controlplane-token-file rbac.jwt rbac grouping add \
  "$principal" role:orders-writer
# ANCHOR_END: grant

# ANCHOR: exchange
S=${TMPDIR:-/tmp}/felix-cluster.json
b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
now=$(date +%s)
head=$(printf '%s' '{"alg":"RS256","kid":"lab-1","typ":"JWT"}' | b64url)
body=$(jq -cjn --argjson now "$now" '{
  iss: "https://idp.lab.example", aud: "felix-lab", sub: "alice",
  iat: $now, exp: ($now + 600)
}' | b64url)
sig=$(printf '%s' "$head.$body" | openssl dgst -sha256 -sign idp.pem -binary | b64url)

curl -s -X POST "$(jq -r .control_plane "$S")/v1/tenants/t1/token/exchange" \
  -H "Authorization: Bearer $head.$body.$sig" > exchange.json
jq -r .felix_token exchange.json > alice.jwt
jq '{token_type, expires_in}' exchange.json
# ANCHOR_END: exchange

# ANCHOR: claims
jq -R 'split(".")
  | .[0:2]
  | map(gsub("-"; "+") | gsub("_"; "/") | @base64d | fromjson)' alice.jwt
# ANCHOR_END: claims

# ANCHOR: allowed
felixctl --token-file alice.jwt pub orders 'from-alice'
# ANCHOR_END: allowed

# ANCHOR: other-stream
felixctl --token-file alice.jwt pub payments 'from-alice' || echo "exit status $?"
# ANCHOR_END: other-stream

# ANCHOR: other-action
felixctl --token-file alice.jwt sub orders --from earliest --count 1 || echo "exit status $?"
felixctl sub orders --from earliest --count 2
felixctl pub payments 'from-the-lab-token'
felixctl sub payments --from earliest --count 2
# ANCHOR_END: other-action

# ANCHOR: revoke
felixctl --controlplane-token-file rbac.jwt rbac policy rm \
  role:orders-writer stream:t1/ns/orders stream.publish --yes
sleep 5
felixctl --token-file alice.jwt pub orders 'too-late' || echo "exit status $?"
# ANCHOR_END: revoke

# ANCHOR: stop
kill -INT "$(cat host.pid)"
rm idp.pem issuer.json exchange.json alice.jwt
# ANCHOR_END: stop
