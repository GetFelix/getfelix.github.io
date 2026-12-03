# Trust inside the cluster

> How do brokers and control-plane members know who they are talking to, and what can a compromised one do?

*Terms used here:* [broker](../appendices/glossary.md#broker), [control plane](../appendices/glossary.md#control-plane), [internal listener](../appendices/glossary.md#internal-listener), [peer](../appendices/glossary.md#peer), [member](../appendices/glossary.md#member), [Raft group](../appendices/glossary.md#raft-group), [learner](../appendices/glossary.md#learner), [Raft target](../appendices/glossary.md#raft-target), [token](../appendices/glossary.md#token), [revocation](../appendices/glossary.md#revocation).

## The short answer

Inside a Felix cluster, identity is a certificate the cluster's own certificate authority issued, and each certificate names exactly one process.
A broker's certificate carries its node id as a DNS name.
A control-plane member's carries a URI naming its cluster and its member id.
Holding such a certificate only gets a process through the TLS handshake.
After that, a message speaking for any broker or member but the one the certificate names is refused.

So a stolen key speaks only as its own process.
A compromised broker can still do everything that broker could do, which includes acting in its Raft groups, reading the data it holds and replaying client tokens it was shown.
But it cannot vote, append or report in another broker's name, or act on a group it is not part of.
We put the two operations that can replace or discard the control plane's whole store behind a token no member holds.

## How it works

### Two ports, two kinds of name

Processes of a Felix cluster have to trust each other in two places.

- Brokers talk to brokers on the internal listener. [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) covered that listener, the `Hello` that binds a connection to a node id, and the broker's settings, `FELIX_INTERNAL_TLS_CERT`, `_KEY` and `_CA`.
- Control-plane members talk to each other on the port in `FELIX_RAFT_BIND_ADDR`, where the members of the control plane's own Raft group send votes, appends and snapshots as JSON over HTTP.

On both we use **mutual TLS**, or mTLS, in which each end presents a certificate and checks that the other's chains to a certificate authority, a CA, that the operator runs for the cluster alone.
That still leaves a gap, because a CA says a certificate is genuine but not which process it belongs to.
The two ports close it differently, and the rest of this chapter is about how.

### What a broker's certificate must carry

Every peer dials a broker and is dialled by it, so a certificate valid for only one of those roles would cut the broker off from all of them.
That is why, at startup and at every reload, a broker checks its own chain against `FELIX_INTERNAL_TLS_CA` twice, once as a client certificate and once as a server certificate.
The name that certificate carries, as a DNS name, is the broker's `FELIX_NODE_ID`.

That name is checked in both directions.
A broker that dials a peer holds the peer's certificate to the node id it meant to reach, and a listener holds the node id a peer names in `Hello` to the certificate that peer presented ([Listing 8.3.1](#listing-8-3-1)).

A resumed TLS session carries the identity of the session it resumes, which means a rotated certificate would go on being accepted under the old one.
We turn session resumption off on both ends.

### What a member's certificate must carry

Every member's certificate comes from the same CA, so if a genuine certificate were enough to speak for any member, one stolen key could vote for itself under every id.

<div class="in-production">

**In production:** set `FELIX_RAFT_TLS_CERT`, `FELIX_RAFT_TLS_KEY` and `FELIX_RAFT_TLS_CA` on every member, with one certificate per member carrying the URI SAN `felix:principal:raft-member:<cluster_id>:<member_id>`. See [Raft member certificates](https://docs.getfelix.dev/security/hardening/#raft-member-certificates).

**Why:** A request that speaks for another member is refused, which confines a stolen member key to speaking as that member, and you can revoke one member's certificate on its own.

</div>

To keep a stolen key to its own member, we require a member's certificate to carry exactly one URI subject alternative name (URI SAN) of this form:

```text
felix:principal:raft-member:<cluster_id>:<member_id>
```

Here `<cluster_id>` is the member's `FELIX_RAFT_CLUSTER_ID` and `<member_id>` its `FELIX_RAFT_NODE_ID`.
You have to set the three TLS variables together, or the member does not start.

Before a request on the peer port reaches a handler, it passes three checks, in the order the diagram below shows:

1. The header `x-felix-raft-cluster-id` must name this cluster, because a member of another group may hold a valid credential for its own group.
2. Under mTLS, the leaf certificate must name exactly one member of this cluster and must not be revoked, and the member id it names is attached to the request ([Listing 8.3.2](#listing-8-3-2)).
3. The header `x-felix-raft-target` must name this member. Two configured addresses can reach one machine, and its vote must not count as the member the sender asked.

The body of a request speaks for a member too.
A vote names its candidate, an append and a snapshot name their leader, a forming record names the member forming, and a `standing` query names the member asking.
Each handler compares that member with the one the certificate names, and if they differ the request is refused with `403` ([Listing 8.3.3](#listing-8-3-3)).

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

A member also refuses to start under a certificate that names another member, or is revoked, because every other member would refuse whatever it sent.

The dialling side is weaker.
A member checks that the server it reached presents a certificate from the CA that names some member of this cluster and is not revoked.
It does not yet check that it names the member it dialled ([#2912](https://github.com/GetFelix/felix/issues/2912)).

### Revoking one member

Checking against a CA gives you no way to withdraw one certificate before it expires.
`FELIX_RAFT_TLS_REVOKED` adds one: a comma-separated list of SHA-256 fingerprints of member certificates that are refused even though they chain to the CA.
That variable is read once, at startup, while `FELIX_RAFT_TLS_REVOKED_FILE` names a file of more fingerprints, re-read every 30 seconds with the certificates.

Both a request under a revoked certificate and a server that presents one are refused, and each refusal is counted in `felix_meta_raft_peer_rejected_total`, with the reason `revoked` or `revoked_server`.

You will mostly need this after wiping a member.
Because a member records no incarnation in its vote, one that is wiped and rejoined under the same id looks like its old self.
Give it a new certificate and revoke the old one, and the old machine's key can no longer vote or answer for it.

### The peer token, and why it is not enough

A shared secret can tell you that a caller is some member, but never which one.
`FELIX_RAFT_PEER_TOKEN` is that kind of secret, which every member sends as a bearer token and checks on every request.
It must be at least 32 characters.
With neither the three TLS variables nor the token, a member refuses to start, unless `FELIX_RAFT_INSECURE_PEERS=true` is set.

With TLS the token is optional, and an extra check when you set it.
Without TLS it is the only credential, and every member holds the same one.
So any holder can speak as any member, for instance to vote for itself under another id or to send appends as the leader.
A member that runs on the token alone logs a warning at startup saying so.

You can rotate the token without an outage, as the [Operating notes](#rotating-the-raft-peer-token) describe.

### Operator token and bootstrap token

A new tenant has to be seeded before any admin token exists, and the control plane's **bootstrap listener** does that.
Its tenant routes, `initialize` and `dev-token`, take the **bootstrap token** in the `X-Felix-Bootstrap-Token` header.
Every member holds that token in `FELIX_BOOTSTRAP_TOKEN`.

That would be too widely held a credential for two other routes on the same listener that can replace or discard the control plane's whole store:

| Route | What it does | Credential |
| --- | --- | --- |
| `POST /internal/bootstrap/tenants/{tenant_id}/initialize` | Seeds a tenant, once | Bootstrap token |
| `POST /internal/bootstrap/import-state` | Replaces the whole metadata store | Operator token |
| `POST /internal/bootstrap/raft/waive-lost` | Accepts that members lost their volumes | Operator token |

So the import and the waiver take the **operator token**, in `X-Felix-Operator-Token`.
We configure members with only its SHA-256 digest, in `FELIX_OPERATOR_TOKEN_SHA256`, so that reading a member's environment does not give the token away, and without a digest the routes answer `403` ([Listing 8.3.4](#listing-8-3-4)).

A compromised member holds the bootstrap token and the peer token, but neither opens these routes, and the peer port's own `propose` route refuses an import too.

### A broker's token for the control plane

A broker calls the control plane's API to register, send heartbeats, and read the catalog and revocations.
It authenticates with its node token, which [Tokens and RBAC](tokens-and-rbac.md#the-brokers-own-token) introduced, and a broker with a `FELIX_NODE_ID` refuses to start without one.

The node token's permission is `node.manage` scoped to `node:<its own id>`.
Since every membership write names a node and the control plane checks that the token covers it, a broker holding `node.manage` on `node:broker-a` cannot register, drain or report for `broker-b`.
An operator holding the permission on `cluster:*`, on the other hand, covers every node.

### Inside a shard's Raft group

A broker's certificate does not say that the broker belongs to a particular shard's group, which is why every Raft message arriving on the internal listener passes one admission check before any member sees it.

First, a message that names its sender must name a member on the broker the connection is bound to, so no broker can send a vote or an append as a member on another broker.

Then the receiving member asks whether the sender is a voter or a learner of its own membership, effective or committed.
If not, the message is refused and the sender learns nothing about the member's copy.
The reason is that an outsider could otherwise raise the member's term, take its vote, or cut its log, as [Leadership, membership and moves](../part5/leadership-membership-and-moves.md) explained.

Membership alone would shut out some senders a member needs to hear, so there are two exceptions, both taken from the control plane through the broker's feed of it:

- A copy with no membership yet cannot know its leader. It takes messages only from brokers in the group now, meaning those the control plane's placement or Raft target names and the voters the group's leader last reported.
- A member that missed a membership change also takes messages from brokers the placement or target names now, so a new member that leads can still reach it.

Both lists lapse when the feed goes quiet.
They stand for two held polls after the feed's last answer, 60 seconds.
After that a member hears only from its membership, and a blank copy from no one.

Since a blank copy relies on the voters the control plane holds, those are worth protecting too.
The control plane takes a group's voters only from a leader its stored target names, under that leader's own copy id, which [Leadership, membership and moves](../part5/leadership-membership-and-moves.md#who-may-report-a-groups-voters) shows in code.
A broker moved off the set cannot report itself back in.

### What a compromised broker can and cannot do

A certificate bounds who a broker can be, not what it does with the authority that broker has.
The table below is Felix's internal threat model, checked against the code at this release:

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

Records carry no signature ([#2803](https://github.com/GetFelix/felix/issues/2803)), so you cannot tell the records a compromised leader appends from real ones.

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

- By this point the handshake has already verified the chain, and what this function adds is the binding between the certificate and the name the peer claims.

### Naming the calling member

This is the middleware that turns a certificate into a member id, in `services/felix-controlplane-service/src/raft/peer.rs`:

<!-- expect-end: } -->
<!-- expect: pub(super) async fn require_member( -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/raft/peer.rs:504:529}}
```

Listing: Under peer mTLS, every request is tied to the one member its certificate names.

What to notice:

- Without TLS the check passes everything, which leaves nothing to say which member is calling.
- `member_of` refuses a certificate with no member URI SAN, and one with two.
- Every handler can read the member id afterwards, because it goes into the request's extensions.

### Speaking for another member

Each Raft handler calls this before it does anything else, in the same file:

<!-- expect-end: } -->
<!-- expect: pub(super) fn refusal(caller: Option<&Self>, claimed: super::NodeId) -> Option<Response> { -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/raft/peer.rs:163:183}}
```

Listing: A request whose body speaks for a member other than the caller is refused with 403.

What to notice:

- `claimed` comes from the body, as a vote's candidate or an append's or snapshot's leader.
- A caller of `None`, meaning a group without TLS, is never refused here.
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

- With no digest configured the answer is `403` before any header is read, so the routes are off by default.
- The offered token is hashed and compared with every digest in constant time, which lets two digests stand side by side during a rotation.
- Every refusal is written to the audit log, with the whole cluster as its scope.

## What goes wrong if you get this wrong

Suppose the Raft port trusted the CA alone.
Every member's certificate comes from that one CA.
So one stolen key could vote for itself under every id, win an election alone, and then commit any metadata change, a tenant's keys or RBAC rules included.

If the bootstrap token opened the import, every member would hold the power to replace the whole store.
Compromising one member would then compromise the cluster's metadata, with no step left for an operator.

And if a shard's group admitted messages from outside, a broker that doesn't belong to it could send a vote at a higher term and make the member step down.
An append from that outsider could then cut entries the group had acknowledged.

## Proving it

The member checks are tested in `services/felix-controlplane-service/src/raft/http/tests/identity.rs`, and the peer-port checks in `raft/peer/tests.rs` beside it:

```sh
cargo test -p felix-controlplane-service --lib raft::http::tests::identity::
cargo test -p felix-controlplane-service --lib raft::peer::tests::
```

`a_member_presenting_another_members_id_is_refused` has member 2 ask for a vote for member 3, pose as member 3 in `standing`, send a forming record and an append as member 3 and a snapshot as leader member 1.
It expects `403` for each.
`a_revoked_members_certificate_is_refused` and `a_member_must_not_start_under_another_members_certificate` cover revocation and the startup check.
`a_peer_cannot_propose_an_import` checks that the peer port refuses an import.
`a_peer_of_another_cluster_is_refused_even_with_the_right_token` and `a_request_meant_for_another_member_is_refused` cover the cluster and target headers.

The admission check inside a shard's group is tested in felix-replication:

```sh
cargo test -p felix-replication --features raft --lib raft::peer::tests::
```

`a_raft_message_in_another_brokers_name_is_refused`, `an_outsider_at_a_higher_term_is_refused_and_changes_nothing` and `a_removed_broker_cannot_write_a_new_copys_first_membership` are the cases in this chapter's table.

**Try breaking it.**
Make `PeerMember::refusal` trust whatever member the body names:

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

An operator would see nothing, since `felix_meta_raft_peer_rejected_total{reason="member"}` would stay at zero while a single stolen member key could elect itself under any id.

## Operating notes

### Keeping the operator token off the cluster

<div class="in-production">

**In production:** we recommend that you set `FELIX_OPERATOR_TOKEN_SHA256` only while you run a restore import or a Raft floor waiver.
We also recommend that you send the token over the bootstrap listener's mTLS or a port-forward, and remove the digest afterwards. See [Operator routes](https://docs.getfelix.dev/security/hardening/#operator-routes).

**Why:** The token is a bearer header, which means the member you send it to sees it and could replay it until you remove its digest.

</div>

### Rotating certificates without downtime

<div class="in-production">

**In production:** write the new certificate and key to temporary files and rename them over the old paths. See [Rotating credentials](https://docs.getfelix.dev/security/hardening/#rotating-credentials).

**Why:** Brokers and members re-read them every 30 seconds and use them for the next handshake, while open connections keep theirs until the certificate they opened under ends. A member accepts its new certificate only if it verifies against `FELIX_RAFT_TLS_CA` as client and server, names the same member, and is not revoked; otherwise it refuses it and keeps the old one. When you move to a new member CA, ship a bundle with both roots first, then move every leaf, then drop the old root. The broker's `FELIX_INTERNAL_TLS_CA` bundle is different, because it is read once and changing it needs restarts.

</div>

### Rotating the Raft peer token

<div class="in-production">

**In production:** roll in the new token with `FELIX_RAFT_PEER_TOKEN_NEXT`, then make it `FELIX_RAFT_PEER_TOKEN` with the old one in `FELIX_RAFT_PEER_TOKEN_PREVIOUS`, then remove the old one, each a rolling restart. See [Rotating the Raft peer token](https://docs.getfelix.dev/security/hardening/#rotating-the-raft-peer-token).

**Why:** A member accepts all three but sends only `FELIX_RAFT_PEER_TOKEN`, so at every step the token each member sends is one every other member accepts. Watch `felix_meta_raft_peer_token_accepted_total{token="previous"}` to see when nothing sends the old one.

</div>

## Further reading

- [Threat model: the broker-internal surface](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/threat-model-internal.md), "Trust boundary", "Identity" and "Abuse cases". Parts of this page are out of date at this release.
- [Threat model](https://docs.getfelix.dev/security/threat-model/), "Broker to broker", "Broker and operator to the control plane" and "Control-plane member to member". Parts of this page are out of date at this release.
- [Hardening](https://docs.getfelix.dev/security/hardening/), "Between brokers and between control-plane members" and "Raft member certificates".

## What comes next

Certificates decide who may speak inside the cluster, but they do nothing about the fact that a broker holds every record of the shards it replicates.
[Encryption and keys](encryption-and-keys.md) covers what is encrypted on the wire and at rest, and who holds the keys.
