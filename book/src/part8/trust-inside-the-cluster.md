# Trust inside the cluster

> How do brokers and control-plane members know who they are talking to, and what can a compromised one do?

*Terms used here:* [broker](../appendices/glossary.md#broker), [control plane](../appendices/glossary.md#control-plane), [internal listener](../appendices/glossary.md#internal-listener), [peer](../appendices/glossary.md#peer), [member](../appendices/glossary.md#member), [Raft group](../appendices/glossary.md#raft-group), [learner](../appendices/glossary.md#learner), [Raft target](../appendices/glossary.md#raft-target), [token](../appendices/glossary.md#token), [revocation](../appendices/glossary.md#revocation).

## The short answer

Inside a Felix cluster, identity is a certificate the cluster's own certificate authority issued, and each certificate names exactly one process.
A broker's certificate carries its node id as a DNS name.
A control-plane member's carries a URI naming its cluster and its member id.
Holding a certificate from the authority only gets a process through the TLS handshake.
Every message that speaks for a broker or a member must then speak for the one the certificate names, or it is refused.

So a stolen key speaks only as its own process.
A compromised broker can still do everything that broker could do: act in the Raft groups it belongs to, read the data it holds, and replay client tokens it was shown.
It cannot vote, append or report in another broker's name, or act on a group it is not part of.
The two operations that can replace or discard the control plane's whole store sit behind a token no member holds.

## How it works

### Two ports, two kinds of name

Felix has two places where processes of the cluster trust each other.

- **Broker to broker**, on the internal listener. [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) covered the listener, the `Hello` that binds a connection to a node id, and the broker's settings, `FELIX_INTERNAL_TLS_CERT`, `_KEY` and `_CA`.
- **Control-plane member to member**, on the port in `FELIX_RAFT_BIND_ADDR`. The members of the control plane's own Raft group send votes, appends and snapshots there, as JSON over HTTP.

Both use **mutual TLS**, or mTLS: each end presents a certificate and checks that the other's chains to a certificate authority, a CA, that the operator runs for the cluster alone.
A CA says a certificate is genuine, not which process it belongs to.
The rest of this chapter is about that binding, which the two ports make differently.

### What a broker's certificate must carry

A broker's certificate carries the broker's `FELIX_NODE_ID` as a DNS name.
At startup, and at every reload, the broker checks its own chain against `FELIX_INTERNAL_TLS_CA` twice: once as a client certificate and once as a server certificate.
Every peer dials it and is dialled by it, so a certificate valid for one role only would cut it off from all of them.

The name is checked in both directions.
A broker that dials a peer checks the peer's certificate against the node id it meant to reach.
A listener checks the node id a peer names in `Hello` against the certificate the peer presented ([Listing 8.3.1](#listing-8-3-1)).

TLS session resumption is turned off on both ends.
A resumed session carries the identity of the session it resumes, so a rotated certificate would go on being accepted under the old one.

### What a member's certificate must carry

<div class="in-production">

**In production:** set `FELIX_RAFT_TLS_CERT`, `FELIX_RAFT_TLS_KEY` and `FELIX_RAFT_TLS_CA` on every member, with one certificate per member carrying the URI SAN `felix:principal:raft-member:<cluster_id>:<member_id>`. See [Raft member certificates](https://docs.getfelix.dev/security/hardening/#raft-member-certificates).

**Why:** A request that speaks for another member is refused, so a stolen member key speaks only as that member, and one member's certificate can be revoked on its own.

</div>

A member's certificate must carry exactly one URI subject alternative name (URI SAN) of this form:

```text
felix:principal:raft-member:<cluster_id>:<member_id>
```

`<cluster_id>` is the member's `FELIX_RAFT_CLUSTER_ID` and `<member_id>` its `FELIX_RAFT_NODE_ID`.
The three TLS variables must be set together, or the member does not start.

Every request on the peer port passes three checks before it reaches a handler, in the order the diagram below shows:

1. **The cluster.** The header `x-felix-raft-cluster-id` must name this cluster. A member of another group may hold a valid credential for its own group.
2. **The member.** Under mTLS, the leaf certificate must name exactly one member of this cluster and must not be revoked. The member id it names is attached to the request ([Listing 8.3.2](#listing-8-3-2)).
3. **The target.** The header `x-felix-raft-target` must name this member. Two configured addresses can reach one machine, and its vote must not count as the member the sender asked.

Then each handler compares the member its body speaks for with the member the certificate names.
A vote names its candidate, an append and a snapshot name their leader, a forming record names the member forming, and a `standing` query names the member asking.
If those differ from the caller, the request is refused with `403` ([Listing 8.3.3](#listing-8-3-3)).

```mermaid
flowchart TD
    R["request on the Raft peer port"] --> H{"TLS handshake:<br/>chains to FELIX_RAFT_TLS_CA?"}
    H -- no --> X1["connection refused"]
    H -- yes --> C{"cluster id header<br/>names this cluster?"}
    C -- no --> X2["403 wrong raft cluster id"]
    C -- yes --> M{"certificate names one member<br/>and is not revoked?"}
    M -- no --> X3["403"]
    M -- yes --> T{"target header<br/>names this member?"}
    T -- no --> X4["503, as if absent"]
    T -- yes --> S{"body speaks for<br/>the certificate's member?"}
    S -- no --> X5["403 may not speak for member"]
    S -- yes --> OK["handed to Raft"]
```

<p class="figure-caption">The checks a control-plane member makes on a Raft request under peer mTLS.</p>

A member refuses to start under a certificate that names another member, or is revoked, since every other member would refuse what it sends.

The dialling side is weaker.
A member checks that the server it reached presents a certificate from the CA that names some member of this cluster and is not revoked.
It does not yet check that it names the member it dialled ([#2912](https://github.com/GetFelix/felix/issues/2912)).

### Revoking one member

Checking against a CA has no way to withdraw one certificate before it expires.
`FELIX_RAFT_TLS_REVOKED` adds one: a comma-separated list of SHA-256 fingerprints of member certificates that are refused even though they chain to the CA.
`FELIX_RAFT_TLS_REVOKED_FILE` names a file of more fingerprints, re-read every 30 seconds with the certificates.
The variable itself is read once, at startup.

A request under a revoked certificate is refused, and so is a server that presents one.
Each refusal is counted in `felix_meta_raft_peer_rejected_total`, with the reason `revoked` or `revoked_server`.

The main use is a wiped member.
A member records no incarnation in its vote, so a member wiped and rejoined under the same id looks like its old self.
A new certificate, with the old one revoked, keeps the old machine's key from voting or answering for it.

### The peer token, and why it is not enough

`FELIX_RAFT_PEER_TOKEN` is a shared secret every member sends as a bearer token, and checks on every request.
It must be at least 32 characters.
A member refuses to start with neither the three TLS variables nor the token, unless `FELIX_RAFT_INSECURE_PEERS=true` is set.

With TLS the token is optional, and an extra check when set.
Without TLS it is the only credential, and it says that the caller is some member, never which.
Every member holds the same token, so any holder can speak as any member: vote for itself under another id, or send appends as the leader.
A member that runs on the token alone logs a warning at startup saying so.

The token can rotate without an outage; see [Operating notes](#rotating-the-raft-peer-token).

### Operator token and bootstrap token

The control plane's **bootstrap listener** seeds a new tenant before any admin token exists.
Its tenant routes, `initialize` and `dev-token`, take the **bootstrap token** in the `X-Felix-Bootstrap-Token` header.
Every member holds that token in `FELIX_BOOTSTRAP_TOKEN`.

Two other routes on the same listener can replace or discard the control plane's whole store:

| Route | What it does | Credential |
| --- | --- | --- |
| `POST /internal/bootstrap/tenants/{tenant_id}/initialize` | Seeds a tenant, once | Bootstrap token |
| `POST /internal/bootstrap/import-state` | Replaces the whole metadata store | Operator token |
| `POST /internal/bootstrap/raft/waive-lost` | Accepts that members lost their volumes | Operator token |

The import and the waiver take the **operator token**, in `X-Felix-Operator-Token`.
Members are configured with only its SHA-256 digest, in `FELIX_OPERATOR_TOKEN_SHA256`, so reading a member's environment does not give the token away.
Without a digest the routes answer `403` ([Listing 8.3.4](#listing-8-3-4)).

A compromised member holds the bootstrap token and the peer token, and neither opens these routes.
The peer port's own `propose` route refuses an import too.

### A broker's token for the control plane

A broker calls the control plane's API to register, send heartbeats, and read the catalog and revocations.
It authenticates with its node token, which [Tokens and RBAC](tokens-and-rbac.md#the-brokers-own-token) introduced.
A broker with a `FELIX_NODE_ID` refuses to start without one.

The node token's permission is `node.manage` scoped to `node:<its own id>`.
Every membership write names a node, and the control plane checks that the token covers that node.
A broker holding `node.manage` on `node:broker-a` cannot register, drain or report for `broker-b`.
An operator holding the permission on `cluster:*` covers every node.

### Inside a shard's Raft group

A broker's certificate does not say that the broker belongs to a particular shard's group.
So every Raft message that arrives on the internal listener passes one admission check before any member sees it.

First, a message that names its sender must name a member on the broker the connection is bound to.
A broker cannot send a vote or an append as a member on another broker.

Then the receiving member asks whether the sender is a voter or a learner of its own membership, effective or committed.
If not, the message is refused, and the sender learns nothing about the member's copy.
[Leadership, membership and moves](../part5/leadership-membership-and-moves.md) explained why: an outsider could otherwise raise the member's term, take its vote, or cut its log.

Two exceptions come from the control plane, through the broker's feed of it:

- A copy with no membership yet cannot know its leader. It takes messages only from brokers in the group now: those the control plane's placement or Raft target names, and the voters the group's leader last reported.
- A member that missed a membership change also takes messages from brokers the placement or target names now, so a new member that leads can still reach it.

Both lists lapse when the feed goes quiet.
They stand for two held polls after the feed's last answer, 60 seconds.
After that a member hears only from its membership, and a blank copy from no one.

The voters the control plane holds are worth protecting for the same reason.
It takes a group's voters only from a leader its stored target names, under that leader's own copy id, which [Leadership, membership and moves](../part5/leadership-membership-and-moves.md#who-may-report-a-groups-voters) shows in code.
A broker moved off the set cannot report itself back in.

### What a compromised broker can and cannot do

Felix's internal threat model, checked against the code at this release:

| A broker with a valid certificate | Can it? | Why |
| --- | --- | --- |
| Speak as another broker | No | The `Hello` name must match its certificate, and is bound for the connection |
| Vote, append or snapshot in another broker's name | No | The message's sender must be on the connection's broker |
| Act on a Raft group it is not a member of | No | The member's membership, or the control plane's placement and target, must name it |
| Act in a group it is a member of | Yes | It may stand for election, and a leader appends what it likes. Raft tolerates crashes, not lies |
| Read the records of shards it holds | Yes | They are on its disk; see [Encryption and keys](encryption-and-keys.md) |
| Write to a tenant on its own say-so | No | A forward carries the client's token, and the leader verifies it |
| Replay a client token it was shown | Yes | Until the token, or the client certificate bound to it, expires |
| Report voters for a group whose target does not name it | No | The control plane refuses the report |
| Mint short-lived tokens for any tenant | Yes, with lease tokens on | Every broker holds `FELIX_LEASE_TOKEN_KEY_FILE` |
| Exhaust another broker's listener | Bounded | Inbound connections are capped in total and per source |

Records carry no signature ([#2803](https://github.com/GetFelix/felix/issues/2803)).
So records a compromised leader appends cannot be told from real ones.
The certificate bounds who a broker can be, not what it does with the authority that broker has.

## The code

### A name the certificate must carry

This is how a broker checks a peer's certificate against a node id, in `crates/server/felix-replication/src/peer/tls.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn verify_identity( -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/peer/tls.rs:128:142}}
```

Listing: A peer's certificate must be valid for the node id it claims, as a DNS name.

What to notice:

- The chain was already verified in the handshake. This is the binding between the certificate and the name the peer claims.

### Naming the calling member

This is the middleware that turns a certificate into a member id, in `services/felix-controlplane-service/src/raft/peer.rs`:

<!-- expect-end: } -->
<!-- expect: pub(super) async fn require_member( -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/raft/peer.rs:504:529}}
```

Listing: Under peer mTLS, every request is tied to the one member its certificate names.

What to notice:

- Without TLS the check passes everything, so nothing says which member is calling.
- `member_of` refuses a certificate with no member URI SAN, and one with two.
- The member id goes into the request's extensions, where every handler can read it.

### Speaking for another member

Each Raft handler calls this before it does anything else, in the same file:

<!-- expect-end: } -->
<!-- expect: pub(super) fn refusal(caller: Option<&Self>, claimed: super::NodeId) -> Option<Response> { -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/raft/peer.rs:163:183}}
```

Listing: A request whose body speaks for a member other than the caller is refused with 403.

What to notice:

- `claimed` comes from the body: a vote's candidate, an append's or snapshot's leader.
- A caller of `None`, a group without TLS, is never refused here.
- The refusal is counted with the reason `member`.

### The operator's routes

This guards the import and the waiver, in `services/felix-controlplane-service/src/api/bootstrap.rs`:

<!-- expect-end: } -->
<!-- expect: fn ensure_operator_authorized(state: &AppState, headers: &HeaderMap) -> Result<(), ApiError> { -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/api/bootstrap.rs:380:408}}
```

Listing: The operator token is checked against digests, and with none configured the routes are off.

What to notice:

- No digest configured answers `403` before any header is read, so the routes are off by default.
- The offered token is hashed and compared with every digest in constant time, so two digests can stand side by side during a rotation.
- Every refusal is written to the audit log, with the whole cluster as its scope.

## What goes wrong if you get this wrong

**Trusting the CA alone on the Raft port.**
Every member's certificate comes from one CA.
If any of them could speak for any member, one stolen key could vote for itself under every id and win an election alone.
It could then commit any metadata change, a tenant's keys or RBAC rules included.

**Letting a member import the store.**
If the bootstrap token opened the import, every member would hold the power to replace the whole store.
A compromise of one member would be a compromise of the cluster's metadata, with no step left for an operator.

**Admitting messages from outside a group.**
A broker outside a shard's group could send a vote at a higher term and make the member step down.
An append from the outsider could then cut entries the group had acknowledged.

## Proving it

The member checks are tested in `services/felix-controlplane-service/src/raft/http/tests/identity.rs`, and the peer-port checks in `raft/peer/tests.rs` beside it:

```sh
cargo test -p felix-controlplane-service --lib raft::http::tests::identity::
cargo test -p felix-controlplane-service --lib raft::peer::tests::
```

`a_member_presenting_another_members_id_is_refused` has member 2 ask for a vote for member 3, pose as member 3 in `standing`, send a forming record and an append as member 3 and a snapshot as leader member 1, and expects `403` for each.
`a_revoked_members_certificate_is_refused` and `a_member_must_not_start_under_another_members_certificate` cover revocation and the startup check.
`a_peer_cannot_propose_an_import` checks that the peer port refuses an import.
`a_peer_of_another_cluster_is_refused_even_with_the_right_token` and `a_request_meant_for_another_member_is_refused` cover the cluster and target headers.

The admission check inside a shard's group is tested in felix-replication:

```sh
cargo test -p felix-replication --features raft --lib raft::peer::tests::
```

`a_raft_message_in_another_brokers_name_is_refused`, `an_outsider_at_a_higher_term_is_refused_and_changes_nothing` and `a_removed_broker_cannot_write_a_new_copys_first_membership` are the cases in this chapter's table.

**Try breaking it.**
In `PeerMember::refusal`, trust whatever member the body names:

```rust,broken
pub(super) fn refusal(_caller: Option<&Self>, _claimed: super::NodeId) -> Option<Response> {
    None
}
```

Before you run it, predict which requests member 2 can now send as member 3.
Run the identity tests again.
`a_member_presenting_another_members_id_is_refused` fails at its first assertion: member 2's request for a vote for member 3 reaches the vote handler and is answered with `200`.
A `StatusCode` prints as its bare number in an assertion, so the output shows:

```text
  left: 200
 right: 403
```

Revert the change when you are done.

**What an operator would see.** Nothing. `felix_meta_raft_peer_rejected_total{reason="member"}` would stay at zero, and a single stolen member key could elect itself under any id.

## Operating notes

### Keeping the operator token off the cluster

<div class="in-production">

**In production:** set `FELIX_OPERATOR_TOKEN_SHA256` only while you run a restore import or a Raft floor waiver, send the token over the bootstrap listener's mTLS or a port-forward, and remove the digest afterwards. See [Operator routes](https://docs.getfelix.dev/security/hardening/#operator-routes).

**Why:** The token is a bearer header, so the member it is sent to sees it and could replay it until its digest is removed.

</div>

### Rotating certificates without downtime

<div class="in-production">

**In production:** write the new certificate and key to temporary files and rename them over the old paths. See [Rotating credentials](https://docs.getfelix.dev/security/hardening/#rotating-credentials).

**Why:** Brokers and members re-read them every 30 seconds and use them for the next handshake, while open connections keep theirs until the certificate they opened under ends. A member's new certificate must verify against `FELIX_RAFT_TLS_CA` as client and server, name the same member, and not be revoked, or it is refused and the old one kept. To move to a new member CA, ship a bundle with both roots first, then move every leaf, then drop the old root. The broker's `FELIX_INTERNAL_TLS_CA` bundle is read once, and changing it needs restarts.

</div>

### Rotating the Raft peer token

<div class="in-production">

**In production:** roll in the new token with `FELIX_RAFT_PEER_TOKEN_NEXT`, then make it `FELIX_RAFT_PEER_TOKEN` with the old one in `FELIX_RAFT_PEER_TOKEN_PREVIOUS`, then remove the old one, each a rolling restart. See [Rotating the Raft peer token](https://docs.getfelix.dev/security/hardening/#rotating-the-raft-peer-token).

**Why:** A member accepts all three but sends only `FELIX_RAFT_PEER_TOKEN`, so at every step the token each member sends is one every other member accepts. `felix_meta_raft_peer_token_accepted_total{token="previous"}` shows when nothing sends the old one.

</div>

## Further reading

- [Threat model: the broker-internal surface](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/threat-model-internal.md), "Trust boundary", "Identity" and "Abuse cases". Parts of this page are out of date at this release.
- [Threat model](https://docs.getfelix.dev/security/threat-model/), "Broker to broker", "Broker and operator to the control plane" and "Control-plane member to member". Parts of this page are out of date at this release.
- [Hardening](https://docs.getfelix.dev/security/hardening/), "Between brokers and between control-plane members" and "Raft member certificates".

## What comes next

Certificates decide who may speak inside the cluster, but a broker still holds every record of the shards it replicates.
[Encryption and keys](encryption-and-keys.md) covers what is encrypted on the wire and at rest, and who holds the keys.
