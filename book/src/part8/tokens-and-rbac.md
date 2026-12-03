# Tokens and RBAC

> How does a broker decide what a client may do?

*Terms used here:* [token](../appendices/glossary.md#token), [tenant](../appendices/glossary.md#tenant), [control plane](../appendices/glossary.md#control-plane), [broker](../appendices/glossary.md#broker), [control stream](../appendices/glossary.md#control-stream), [leeway](../appendices/glossary.md#leeway), [revocation](../appendices/glossary.md#revocation), [refresh token](../appendices/glossary.md#refresh-token), [lease token](../appendices/glossary.md#lease-token), [consumer group](../appendices/glossary.md#consumer-group), [leader](../appendices/glossary.md#leader), [error code](../appendices/glossary.md#error-code).

## The short answer

A broker decides from the token alone.
The control plane works out what a principal, one identity in a tenant, may do, writes the answer into a short-lived token as a list of grants, and signs it with the tenant's key.
A broker holds the tenant's public keys, so when a stream authenticates it can check the signature and the claims and turn the grants into a matcher.
After that, every request on the stream is one question to the matcher: does any grant allow this action on this resource?

The broker keeps no policy and does not call the control plane on a request.
That is why it keeps authorizing while the control plane is away, and also why a revocation takes effect only once it reaches every broker.

## How it works

### Who decides, and who enforces

Something has to turn an administrator's policy into a yes or a no on every request, and we don't want a broker calling the control plane to get it.
The policy follows **RBAC**, role-based access control, in which an administrator grants actions on resources to roles and assigns principals to roles.
A **principal**'s id is the hex SHA-256 of the identity provider's issuer and subject, joined by `|`.

So we split the work in two.

| | The control plane | A broker |
| --- | --- | --- |
| Holds | Policies, role assignments, the tenant's signing keys | The tenant's public keys, and a list of revocations |
| Does | Evaluates policy with Casbin, a policy library, and mints a token | Verifies the token and matches its grants |
| When | At token exchange and at refresh | When a stream authenticates, and on every request |

A broker only matches strings, so the control plane flattens a principal's rules into plain strings and spells out what the hierarchy implies.
A holder of `tenant.manage` on a tenant, for instance, gets `stream.publish:stream:{tenant}/*/*`, among others.

```mermaid
sequenceDiagram
    participant C as Client
    participant CP as Control plane
    participant B as Broker
    C->>CP: exchange an identity provider's token
    CP->>CP: evaluate policy, sign with the tenant's key
    CP-->>C: a Felix token, and a refresh token
    B->>CP: fetch the tenant's public keys (cached afterwards)
    C->>B: Auth: tenant, token
    B->>B: signature, issuer, audience, expiry, tenant, revocations
    B-->>C: auth_ok
    C->>B: a request
    B->>B: tenant matches? a grant matches?
    B-->>C: the answer, or forbidden
```

<p class="figure-caption">The control plane decides once, when it mints. The broker enforces on every request, from the token alone.</p>

### What a token holds

A Felix token is a JWT, a JSON Web Token: a header, a set of claims and a signature.

| Claim | Holds |
| --- | --- |
| `iss` | Always `felix-auth` |
| `aud` | `felix-broker` for a token shown to brokers, `felix-controlplane` for the control plane's own API |
| `tid` | The tenant |
| `sub` | The principal's id |
| `iat`, `exp` | When it was issued and when it expires, in whole seconds |
| `perms` | The grants, as `action:resource` strings |
| `act` | Only on a delegated token: the gateway that may present it for `sub` |

The client supplies the token, so a verifier that took two algorithms would be only as strong as the weaker one.
We accept one signature algorithm, Ed25519, which a JWT names `EdDSA`, and nothing else.
Because a tenant can have more than one key, the header carries a `kid`, a key id, which says which of them signed the token.

An access token lives 900 seconds by default.
[Staying authenticated](../part7/staying-authenticated.md) covered how a client replaces it in time.

<div class="in-production">

**In production:** keep `FELIX_EXCHANGE_TOKEN_TTL_SECONDS` short, and ask token exchange for only the actions and resources a client needs. See [Hardening, "Tokens"](https://docs.getfelix.dev/security/hardening/#tokens).

**Why:** The lifetime bounds both how long a stolen token works and how long a revoked one survives on a broker cut off from the control plane. A narrowed token can only hold less than RBAC grants.

</div>

A broker sees every client token it is shown, an administrator's included, and keeps it to forward requests.
We have the control plane's API refuse a `felix-broker` token, so that a compromised broker cannot replay an administrator's token against that API.

### Getting and keeping the keys

A broker has to check the signature on every client's token, so it needs each tenant's keys close at hand without ever holding the half that signs.
Each tenant has its own signing keys, held in the control plane's store.
Only the public halves leave it, as a **JWKS**, a JSON Web Key Set, served at `/v1/tenants/{tenant_id}/.well-known/jwks.json`.
That request needs no credential, because public keys are not secret.
A broker caches one key set per tenant, and verification reads that cache.

```mermaid
flowchart TD
    A["Auth, or a forwarded request"] --> B{"keys cached, fetched<br/>less than 24 hours ago?"}
    B -->|"no"| C["fetch inline: one request<br/>per tenant, 5 second limit"]
    C --> D
    B -->|"yes"| D{"signature verifies?"}
    D -->|"yes"| OK["claims checked next"]
    D -->|"no, kid not in the set"| E{"a fetch for this tenant tried<br/>in the last 10 seconds?"}
    E -->|"no"| F["fetch once, verify again"]
    E -->|"yes"| NO["refused"]
    D -->|"no, kid known"| NO
    R["renewer"] -.->|"refetches each tenant<br/>every 10 minutes"| B
```

<p class="figure-caption">A request fetches keys only for a tenant the broker holds none for, or for a key id it has not seen.</p>

Cached keys go out of date, so a background task fetches each cached tenant's keys again 10 minutes after the last successful fetch.
A failed renewal is retried after 15 seconds, doubling up to 5 minutes, and the cached keys stay in use meanwhile.
That cannot go on forever.
Keys with no successful fetch for 24 hours are no longer used.
From then on the tenant's tokens are refused until the control plane answers.

We also want a broker to be able to verify a tenant's tokens before it has served a single client of that tenant.
Once its first catalog sync lands, it warms up by fetching the keys of every tenant in its catalog, spending at most 5 seconds.

The tenant id in an `Auth` comes from a client that has proved nothing yet, so we limit what an unknown one can cost.
Once the catalog is synced, a tenant the broker does not know is refused with no request made.
Otherwise concurrent misses share one fetch, a failed fetch is remembered for 5 seconds, and at most 8 fetches run at once.

Key ids can be made up too.
A token whose `kid` is not in the cached set causes one fetch, at most once every 10 seconds for a tenant, which means made-up key ids cannot make a broker flood the control plane.

### Rotating a tenant's key

A broker verifies from its cache, so a key that started signing the moment it was created would put tokens in front of brokers that don't yet hold it.
So rotation takes three calls and not one.

<div class="in-production">

**In production:** rotate a tenant's signing key in three steps through `/v1/tenants/{tenant_id}/signing-keys`: stage, activate, retire. See [Hardening, "Rotating credentials"](https://docs.getfelix.dev/security/hardening/#rotating-credentials).

**Why:** Staging publishes the key before any token carries it, so brokers learn a key before they are asked to verify with it.

</div>

1. **Stage.** The control plane generates a key and publishes it in the JWKS, where for now it verifies and signs nothing.
2. **Activate.** The key signs from now on, while the key it replaced still verifies.
3. **Retire.** Once every token the old key signed has expired, the old key leaves the JWKS, and each broker drops it at its next renewal.

Tokens signed on either side of an activation are in use at the same time, so a broker tries the key the token's `kid` names first, then every other key of the tenant.
That way a token signed just before an activation still verifies just after it.

### Verifying on Auth

A good signature is not enough to let a stream in, because the token may be meant for someone else, out of date or revoked.
[Negotiation, not versions](../part4/negotiation-not-versions.md) showed that `Auth` is the first message on every stream, and that the baseline is checked before the token.
After the baseline, the broker verifies:

1. The signature, against the tenant's cached keys.
2. `iss` is `felix-auth` and `aud` is `felix-broker`.
3. `exp` has not passed, with 60 seconds of leeway for clock difference.
4. `tid` equals the tenant the `Auth` named.
5. Every string in `perms` parses, with an action the broker knows.
6. No revocation covers the token.

Step 4 can look redundant after step 1.
It isn't.
The signature proves which key signed the token, and it is the `tid` check that stops a valid token of one tenant from being presented as another's.
Step 5 is strict, and one unknown action fails the whole token.

The broker keeps the result on the stream: the tenant, the matcher, the token itself, and the moment the token ends, `exp` plus the same 60 seconds.
A token is bound to a stream, not a connection, and a stream cannot authenticate twice.
A lease token, which [Caches](../part6/caches.md) introduced, is verified against a separate key held by brokers, with 2 seconds of leeway.

### Resources, actions and wildcards

A grant has to say what may be done and to what, and one careless wildcard can make it say far more than its author meant.
Each is written `action:resource`, split at the first colon.

| Resource | Names |
| --- | --- |
| `stream:{tenant}/{namespace}/{stream}` | One stream |
| `cache:{tenant}/{namespace}/{cache}` | One cache |
| `cache:{tenant}/{namespace}/{cache}/{key}` | One key, or every key with a prefix when it ends in `*` |
| `group:{tenant}/{namespace}/{stream}/{group}` | One consumer group of a stream |
| `cluster:*` | The cluster itself, outside every tenant |

The actions a broker enforces are `stream.publish`, `stream.subscribe`, `stream.trim`, `cache.read`, `cache.write`, `group.consume`, `group.manage` and `node.view`.
The rest, such as `stream.manage` and `rbac.view`, guard the control plane's API, but a broker still parses them so that a token carrying them is accepted.

When matching, a `*` stands for any run of bytes.
It is not confined to one path segment, so `stream:t1/*` covers every stream of tenant `t1` in every namespace.
Matching is by byte and is case-sensitive.
So that nobody can name a stream to look like a wildcard, we don't allow `*`, `/` or `:` in a new name.

There are no deny rules either.
A request is allowed when some grant has an action that grants the request's action and a resource pattern that matches its resource.
For three actions, that granting action can be a broader one.
`stream.subscribe` grants `group.consume`.
`stream.manage` grants `group.manage` and `stream.trim`, and every other action must match exactly.

A plain wildcard would reach too far on three kinds of resource, so we match those more strictly.

With cache keys, the trouble is that, matched as one string, `cache:t1/*/c` would also reach the key `c` of every cache.
A key grant is therefore split into tenant, namespace, cache and key and compared part by part, and the key part is an exact key or a literal prefix followed by one `*`.

For consumer groups, a principal scoped to particular groups must not be widened by the `stream.subscribe` it holds anyway.
A grant on the group allows the request, and so does a grant on the stream, unless the token holds a group grant for that action somewhere on the same stream.

The cluster is the strictest case.
`node.view:*` matches the string `cluster:*`, and a tenant administrator could write it for themselves, so it must not reach the cluster.
Only a grant spelled exactly `cluster:*` counts.

### Where the check sits

Every handler asks the same three things, in order: is the stream authenticated, does the request name the token's tenant, and does a grant match.
Failing the first answers `unauthenticated`, and failing either of the others answers `forbidden`.

| Request | Action | Matched against |
| --- | --- | --- |
| Publish, conditional publish, atomic commit | `stream.publish` | The stream |
| `trim_before` | `stream.trim` | The stream |
| Subscribe, a history read, an offset lookup by time, a keyed-state read | `stream.subscribe` | The stream |
| Cache put, delete, conditional write, counter add | `cache.write` | The cache, or the key |
| Cache get, counter get, watch | `cache.read` | The cache, the key, or the watched prefix |
| Group poll, acknowledge, extend, list dead letters, describe | `group.consume` | The group, then the stream |
| Group redrive, discard, seek, delete | `group.manage` | The group, then the stream |
| Inspect a shard, list subscriptions | `node.view` | Exactly `cluster:*` |

[A publish arrives](../part2/a-publish-arrives.md#3-authorization) showed the check on the publish path.
A one-way publish stream has nowhere to send a refusal, so the broker closes it.
The Kafka and MQTT listeners authenticate through the same call and hand the matcher to their own protocol code.

Creating a stream, editing a policy and the other administrative calls are missing from that table because they go to the control plane's API and not to a broker.
The API takes a `felix-controlplane` token and evaluates the policy itself.

Publishing is the hot path, so we give each authenticated stream a memo of the last 4 streams its matcher allowed publishing to.
A later publish to one of them is answered without building a resource string.

### A forwarded request is verified again

A leader cannot tell an honest forwarder from anything else that can reach its port, so it does not trust the entry broker's answer.
[Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed that a forwarded publish or cache request carries the client's own token, and the leader runs the whole of this chapter on it: keys, signature, claims, revocations, then the grant.
A forward with no token, or with one that does not allow the request, is refused as `Unauthorized` before anything is written.
[Trust inside the cluster](trust-inside-the-cluster.md) covers how the leader knows who is on the other end.

### Revocation

A token that has been issued cannot be taken back.
What Felix records instead is a **cutoff**, which is a time, for one principal of one tenant.
A token of that principal issued at or before the cutoff is revoked.
The principal `*` stands for every principal of the tenant.

Brokers poll the control plane's revocation feed on the catalog sync interval, 2 seconds by default.
The feed holds each principal once, at its latest cutoff, which means a broker that starts from zero receives the whole set.
A cutoff only ever moves forward.

Refusing a new `Auth` would still leave open whatever a revoked token had already opened, so when a cutoff moves, the broker wakes everything that waits on a token, and each waiter checks its own:

- A new `Auth` with a revoked token is refused with `revoked`. A forwarded request that carries one is refused by the leader as `Unauthorized`.
- An open control stream gets the error `revoked` and is closed. A one-way publish stream is closed.
- A subscription or a cache watch gets `revoked` as its last frame.

We chose to have revocation end sessions and not narrow them.
A client that still has some rights refreshes, gets a token minted under the current rules, and opens its streams again, as [Staying authenticated](../part7/staying-authenticated.md#a-broker-ends-what-a-token-opened) showed.

### While the control plane is away

A control plane outage leaves a broker working from what it already has, and unable to learn anything new.
[The control plane](../part5/the-control-plane.md#while-the-control-plane-is-away) listed what brokers keep doing during an outage, and for authorization it comes to this:

| Still works | Stops |
| --- | --- |
| Verifying tokens of every tenant whose keys are cached, for up to 24 hours after the last fetch | Minting or refreshing a token |
| Matching grants, on entry brokers and on leaders | Learning of a revocation, or of a retired key |
| Streams already open, until their token ends | Verifying for a tenant the broker never fetched |

This means revocation fails open: a broker that cannot reach the feed accepts a token revoked meanwhile, until that token's own end.
We accept that, because refusing would turn every control-plane outage into an outage of the data path, to guard against a revocation that may not have happened.

### The broker's own token

A broker is also a client of the control plane, so it needs a token of its own, the **node token**, given in `FELIX_NODE_TOKEN` or `FELIX_NODE_TOKEN_FILE`.
Its audience is `felix-controlplane`.
It must grant `node.view:cluster:*`, which the catalog and revocation feeds require, and `node.manage` on the broker's own `node:{node_id}`.
With a refresh token in `FELIX_NODE_REFRESH_TOKEN_FILE`, the broker renews it two thirds of the way through its remaining life.
The token file is also read again every 30 seconds, so an outside agent can rewrite it.
[Trust inside the cluster](trust-inside-the-cluster.md#a-brokers-token-for-the-control-plane) covers what the token lets a broker do.

## Try it

This lab uses the build, `PATH` and `felixctl` context of [Running the labs](../introduction.md#running-the-labs), plus `curl`, `openssl` and `xxd`.
It starts its cluster with its own program, though, because `felix-cluster up` creates one stream, and neither token in its session file may write RBAC rules.

Make a crate named `a-token-that-may-not` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-cluster = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread", "signal"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/a-token-that-may-not.rs}}
```

Build it with `cargo build --release`, with `CARGO_TARGET_DIR` set to felix's target directory, so that it lands beside `felix-broker`.
Run it in the first terminal where you would run `felix-cluster up`, from the directory your second terminal will use, because it writes `rbac.jwt` there:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:host}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/host.txt}}
```

Point `felixctl` at it from the second terminal, as the setup shows.

You need an identity provider for the control plane to trust, and you can be one.
Make an RSA key, and register an issuer that carries its public half:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:issuer}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/issuer.txt}}
```

Now write the policy.
The principal's id is the hash of the issuer and the subject, here `alice`, joined by `|`.
Give a role one action on one stream, and assign the principal to the role:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:grant}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/grant.txt}}
```

Sign an identity token for `alice` with your key, and exchange it for a Felix token.
This is the first arrow of the sequence figure above:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:exchange}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/exchange.txt}}
```

`felixctl` has no command that prints a token, but a JWT's header and claims are only base64url, so `jq` can read them:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:claims}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/claims.txt}}
```

The header names `EdDSA` and the tenant's key id.
The claims have the audience brokers accept, a life of 900 seconds from `iat` to `exp`, and one string in `perms`.
You will find nothing about the role in there, because the control plane has already turned it into a grant.

Publish to `orders` with this token:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:allowed}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/allowed.txt}}
```

Then publish to `payments`, which the same broker serves:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:other-stream}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/other-stream.txt}}
```

The error code is `forbidden`, and `felixctl` exits with status 4.
The words before the code are `felixctl`'s report of a failed publish to the shard's owner.
The token authenticated and named the right tenant, but no grant matched `stream:t1/ns/payments`.

An action is matched as strictly as a resource.
Try to read `orders` with the same token, then look at both streams with the lab's own token, which holds wildcards:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:other-action}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/other-action.txt}}
```

Publishing does not grant subscribing.
`payments` holds the probe the cluster wrote while starting and the record you just published, and nothing from `alice`.

Last, take the policy away, wait for the broker to poll the revocation feed, and use the same token again:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:revoke}}
```

You should see something like:

```text
{{#include ../../labs/8.1-a-token-that-may-not/sample/revoke.txt}}
```

The token has not expired, and its `perms` still name `orders`.
The edit moved a cutoff for the principal, so the broker refuses the `Auth` itself, with `revoked` and exit status 3.

When you are done, stop the program, which does what Ctrl-C in the first terminal does, remove the lab's files, and clean up as the setup shows:

```sh
{{#include ../../labs/8.1-a-token-that-may-not/steps.sh:stop}}
```

What you saw is the split this chapter describes.
The control plane evaluated the policy once and wrote the answer into the token.
The broker held no rule about `alice`, and matched one string against each request until a revocation told it to stop trusting the string.
Because the control plane stayed up throughout, the lab does not show a broker that cannot reach it, and keeps accepting a revoked token until it ends.

## The code

### The tenant check

This is the loop at the end of `FelixTokenVerifier::verify`, in `crates/server/felix-authz/src/token/verifier.rs`:

<!-- expect-end: } -->
<!-- expect: for key in ordered_keys { -->
```rust
{{#include ../../../felix-src/crates/server/felix-authz/src/token/verifier.rs:79:96}}
```

Listing: Each of the tenant's keys is tried, and a token that verifies must also name the tenant.

What to notice:

- `ordered_keys` has the key named by the token's `kid` first. The common case is one signature check, even mid-rotation.
- `validate_alg` refuses a key that is not EdDSA. The broker sets that algorithm itself for every key it reads from a JWKS, whatever the JWKS says.
- A `tid` mismatch returns at once and does not try the next key. The signature was good, so no other key can change the answer.

### One grant, one request

This is `PermissionMatcher::allows`, in `crates/server/felix-authz/src/matcher.rs`:

<!-- expect-end: } -->
<!-- expect: pub fn allows(&self, action: Action, resource: &str) -> bool { -->
```rust
{{#include ../../../felix-src/crates/server/felix-authz/src/matcher.rs:39:44}}
```

Listing: A request is allowed when any grant's action grants it and its pattern matches the resource.

What to notice:

- `any` is the whole policy effect. With no deny rule, the order of grants does not matter.
- `is_granted_by` is where `stream.subscribe` grants `group.consume`. It compares two enum values, so no string is parsed on a request.

### The memo of allowed streams

This is `Scope::allows_stream`, in `services/felix-broker-service/src/serving/auth/scope.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn allows_stream(&self, action: Action, namespace: &str, stream: &str) -> bool { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/auth/scope.rs:48:73}}
```

Listing: A publish allowed once is answered from memory, and everything else goes to the matcher.

What to notice:

- Only `StreamPublish` is remembered. A subscribe happens once per subscription, and gains nothing from a memo.
- Past `PUBLISH_GRANTS` entries the oldest is dropped, and a dropped stream is found again by the matcher.
- Only an allowed publish is remembered, and we keep the fields of `Scope` private, so a context cannot be given a narrower matcher and keep the wider one's answers.
- Nothing here looks at expiry or revocation, because those end the stream, so a memo never outlives its token.

### Is this token revoked?

This is `Revocations::revokes`, in `services/felix-broker-service/src/serving/revocation.rs`:

<!-- expect-end: } -->
<!-- expect: pub fn revokes( -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/revocation.rs:61:79}}
```

Listing: A token is revoked when a cutoff for its subject, its actor or its whole tenant is at or after its issue time.

What to notice:

- Three lookups: the subject, the actor of a delegated token, and `*` for the tenant.
- The comparison is `issued_at <= cutoff`, which revokes a token minted in the same second as the revocation, so the control plane holds a mint until that second has passed.
- We don't have the broker keep a list of revoked tokens. One time for each revoked principal is enough, because any token can be judged by its `iat`.

## What goes wrong if you get this wrong

Two tenants' tokens differ only in their claims and their key, which makes trusting the signature without the tenant dangerous.
A broker that looked up keys by the token's own `tid`, and never compared it with the tenant of the request, would let any tenant's valid token act in another tenant.

The algorithm must not come from the key set.
A JWKS is fetched over the network and treated as untrusted input, so if its `alg` field chose the algorithm, whoever could alter the response could choose a weaker one.

If a wildcard such as `node.view:*` counted as a cluster grant, a tenant administrator could grant themselves a view of every broker and shard.
The exercise below makes this change.

If a leader took a forward on the forwarder's word, anything that reached the internal port could write to any stream of any tenant.

And a broker that fetched keys on the request path, asking the control plane on every `Auth`, would stop accepting clients the moment the control plane was slow.

## Proving it

The matcher and the verifier are plain functions, tested in `felix-authz`:

```sh
cargo test -p felix-authz --lib matcher::
cargo test -p felix-authz --lib token::verifier::
```

`a_group_grant_narrows_the_stream_grant_on_that_stream` and `a_cache_wide_wildcard_does_not_reach_keys_of_other_caches` are the two stricter rules.
`verify_fails_on_tenant_mismatch` gives two tenants the same key, mints for one, and expects `TenantMismatch` from the other.

The key cache, the memo and revocations are tested in the broker service, against a stub control plane inside the test process:

```sh
cargo test -p felix-broker-service --lib serving::auth::tests::
cargo test -p felix-broker-service --lib serving::revocation::tests::
```

`existing_tenants_authenticate_while_the_control_plane_is_down_past_renewal` and `keys_past_the_maximum_staleness_are_not_used` are the two ends of an outage.
`an_unknown_kid_fetches_the_rotated_set_once` is a rotation seen from a broker.
`a_remembered_publish_grant_answers_as_the_matcher` fills the memo past its size, then swaps in a narrower scope and expects the old answers to be gone.

**Try breaking it.**
In `allows_cluster`, in `crates/server/felix-authz/src/matcher.rs`, match the cluster the way every other resource is matched:

```rust,broken
action.is_granted_by(pattern.action)
    && wildcard_match(&pattern.resource_pattern, CLUSTER_RESOURCE)
```

Before you run it, predict which grant a tenant administrator could now write to see the whole cluster.

Run the first command again.
`only_an_exact_cluster_grant_allows_cluster_actions` fails.
It tries five grants that must not reach the cluster, and names the first one that did:

```text
node.view:*
```

The resource of that grant is a bare `*`, which matches the string `cluster:*` as it matches everything.
Revert the change when you are done.

**What an operator would see.** Nothing. No request would fail, and a token with `node.view:*` would be answered when it asked a broker to inspect a shard or list every tenant's subscriptions.

## Operating notes

### Watch the age of each broker's keys

<div class="in-production">

**In production:** alert on `felix_jwks_oldest_age_seconds` growing well past 600 on any broker. See [Hardening, "What to monitor"](https://docs.getfelix.dev/security/hardening/#what-to-monitor).

**Why:** It is how long a retired key could still be verifying on that broker. At 86400 the tenant's tokens are refused.

</div>

## Further reading

- [Authentication and RBAC](https://docs.getfelix.dev/security/authentication/#rbac-model-casbin): the policy model, the objects and the actions.
- [Broker enforcement](https://docs.getfelix.dev/security/authentication/#broker-enforcement) and [Revocation](https://docs.getfelix.dev/security/authentication/#revocation): the same path from the operator's side.
- [Authentication](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/auth.md), "Keeping tenant keys current" and "Rotating signing keys": every bound on the key cache, and the waits between the three rotation steps.
- [Control plane](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/control-plane.md), "Giving a broker its credential": the node token.

## What comes next

A token names one tenant, and the tenant check keeps its requests inside it.
[Tenant isolation](tenant-isolation.md) covers what else stands between two tenants that share the same brokers.
