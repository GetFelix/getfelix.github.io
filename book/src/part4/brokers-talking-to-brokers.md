# Brokers talking to brokers

> What travels between brokers, and how does a forwarded publish keep its guarantees?

*Terms used here:* [broker](../appendices/glossary.md#broker), [frame](../appendices/glossary.md#frame), [leader](../appendices/glossary.md#leader), [term](../appendices/glossary.md#term), [Raft group](../appendices/glossary.md#raft-group), [committed](../appendices/glossary.md#committed), [unknown outcome](../appendices/glossary.md#unknown-outcome), [internal listener](../appendices/glossary.md#internal-listener), [peer](../appendices/glossary.md#peer), [correlation id](../appendices/glossary.md#correlation-id), [capability](../appendices/glossary.md#capability), [entry broker](../appendices/glossary.md#entry-broker).

## The short answer

Brokers talk to each other on a listener of their own, in a protocol of their own.
A client cannot reach it, and a client's frame does not decode on it.
Two things travel there: publishes and cache operations forwarded to a shard's leader, and the messages each shard's Raft group sends between its members.

A connection serves nothing until its first message, `Hello`, has named a broker and the name has been checked against the certificate the peer presented.
A forwarded publish keeps its guarantees because the leader treats it as its own.
The leader checks that it leads, checks the client's token again, and answers only once the record is committed.
If that answer is lost, the broker that forwarded tells the client the outcome is unknown, and never sends the batch again by itself.

## How it works

### A separate listener

<div class="in-production">

**In production:** give every broker its own certificate, with `FELIX_INTERNAL_TLS_CERT`, `FELIX_INTERNAL_TLS_KEY` and `FELIX_INTERNAL_TLS_CA`. The certificate carries the broker's `FELIX_NODE_ID` as a DNS name. Never set `FELIX_INTERNAL_ALLOW_UNAUTHENTICATED=true` without a network policy that admits brokers alone to `FELIX_INTERNAL_BIND`. See [Between brokers and between control-plane members](https://docs.getfelix.dev/security/hardening/#between-brokers-and-between-control-plane-members).

**Why:** With the three set, both ends of every peer connection present a certificate, and its name is checked against the node id in both directions. Without them the link is encrypted but anything that can reach the port is treated as a broker, and can forward writes.

</div>

A broker has two QUIC listeners.
Clients connect to one, and other brokers to the other, the **internal listener**, on port 5001 by default.
A broker that connects to another is its **peer**.
We keep the two listeners apart three ways, in the order a connection meets them.
Startup refuses a configuration where the two share a port.
Next comes the protocol name: both ends of a peer connection ask TLS for the protocol `felix-internal/1`, while the client listener serves `felix/1` and refuses a client that offers only another protocol.
A client pointed at the internal port, or a broker pointed at the client port, therefore fails in the TLS handshake, before any frame is read.
Last is the magic: an internal frame starts with `FLXI` where a client frame starts with `FLX1`, and a frame from one side fails to decode on the other.

None of those is authentication.
That is mutual TLS: each end presents a certificate, and each checks that the other's chains to the cluster's own certificate authority.
A broker that dials a peer also checks the peer's certificate against the node id it meant to reach, so an address that now belongs to another broker fails in the handshake.

### The internal frame

An internal frame has a 12-byte header, like a client frame, but its third field is different:

```mermaid
packet-beta
0-31: "magic: FLXI"
32-47: "version: 1"
48-63: "kind"
64-95: "length of the body"
96-127: "body: starts with a correlation id"
```

<p class="figure-caption">The 12-byte internal frame header. Each row is 32 bits.</p>

[Frames and flags](frames-and-flags.md) showed that a client frame's flags each change one shared layout.
Here every message has a layout of its own, so the header carries a **kind**: a number that names the message.
The rule from the client protocol still holds.
A broker never interprets a kind it does not know, because the kind says how to read the body.

A peer connection carries many requests at once, and closing it for one unknown frame would fail them all.
So an unknown kind does not end the connection.
The header says how long the body is, and the reader steps over it.
Every body starts with a **correlation id**, a number the requester chose, and every answer repeats it, which lets the reader answer "unsupported kind" to the right request and carry on.

Adding a message therefore means adding a kind, and an older broker refuses it by name.

### Hello: which broker is this?

The TLS handshake proves that a peer holds a certificate from the cluster's authority.
It does not say which broker the peer is.
The first message on a connection, `Hello`, does: it names the caller's node id.
The listener checks that name against the certificate the peer presented, so a broker holding a valid certificate for one name cannot speak as another.
The answer, `HelloOk`, names the listener, and the caller checks it against the broker it dialled.

Until a `Hello` is accepted, the listener serves nothing else:

| What the peer does | What the listener does |
| --- | --- |
| Sends any request before its `Hello` | Answers `Unauthorized` and closes the connection |
| Says nothing for 10 seconds | Closes the connection |
| Names a node its certificate does not carry | Answers `Unauthorized` and closes the connection |
| Says `Hello` again as another node | Answers `Unauthorized` and closes the connection |

The node id is bound once, for the life of the connection.
Every later request is answered as that broker's.
That is what lets a Raft member refuse a message sent in another broker's name: the message names its sender, and the sender's broker must be the connection's.

### Saying what you can do

Brokers in one cluster can run different builds for the length of an upgrade, and a newer build must not send an older one something it cannot read.
So the `Hello` also carries a word of **capability** bits, one per thing the caller can do beyond the base protocol, and the answer carries the listener's.
Each broker remembers what every peer said, from whichever side dialled.

A message that needs a capability goes only to a peer that offered it.
Raft messages go only to a peer that offered `RAFT`.
A forwarded batch whose records have headers goes only to a leader that offered `RECORD_HEADERS`, and is refused to the client otherwise, never sent with the headers left off.

One capability carries a value.
A Raft message's body is laid out by Felix's replication code, field by field, and its first byte is a **layout** number.
A listener that runs Raft groups states the range of layouts it reads, and the sender picks the highest layout both read.
If they share none, it sends no Raft message at all.
It tells Raft the member is unreachable, with a reason that names both ranges, logs a warning about once a minute, and counts the refusal in `felix_broker_raft_peer_refusals_total{reason="layout"}`.

A peer that offers `RAFT` and states no layouts is read as reading layout 6, the layout every build had when the range was added.
We keep that reading frozen, and silence is never taken to mean "the same as me".
[Negotiation, not versions](negotiation-not-versions.md) showed the same rule in `ORIGINAL_V1_FLAGS`.

### What travels

On a 0.8 broker, a peer connection carries two kinds of traffic.
A publish or a cache operation that arrived at a broker that does not lead its shard is forwarded to the one that does.
Each shard's Raft group also sends its appends, votes, heartbeats and snapshots between its members' brokers.
The transport does not read those: it reads the correlation id and hands the rest to the group runtime.
[Part 5](../part5/index.md) covers what they say.

The traffic on this connection depends on itself.
A forwarded publish is answered when its record commits, and a record commits when Raft appends are answered.
If an append waited behind a forward on one ordered stream, the forward could be waiting for the append stuck behind it.
A heartbeat stuck behind a large batch would also read as a dead leader.
So a connection multiplexes several QUIC streams, and each request goes on a stream of its own class:

| Class | Streams | Carries |
| --- | --- | --- |
| Control | 1 | `Hello`, and Raft messages that carry no entries, such as votes and heartbeats |
| Forward | `FELIX_INTERNAL_STREAMS_PER_CONN`, 4 by default | Forwarded publishes and cache operations |
| Replication | The same number again | Raft appends that carry entries |

### A forwarded publish

[A publish arrives](../part2/a-publish-arrives.md#5-routing) left a publish at a broker that does not lead its shard.
That broker is the **entry broker**, and this is the rest of the path.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as Entry broker
    participant L as Shard's leader
    participant G as Raft group
    C->>A: publish, with its token
    A->>L: forward: shard, records, the client's token
    L->>L: do I lead this shard?
    L->>L: does this token allow the publish?
    L->>G: propose, at the term led now
    G-->>L: committed
    L-->>A: ok, with the offsets
    A-->>C: acknowledged
```

<p class="figure-caption">A forwarded publish. The entry broker acknowledges only from the leader's answer.</p>

The leader makes three decisions, and each is its own.

First, does it lead?
The entry broker resolved the leader from a view that may already be wrong, so the leader checks against its own Raft member.
If another broker leads, it answers `NotLeader` and names that broker.
It never forwards onward, because a request relayed through a chain of brokers would have no bound on its latency.

Second, may this client publish?
Leading the shard says the leader may write it, and nothing about the client behind the forward.
So the forward carries the client's own token, and the leader verifies it as it would for a direct publish.
A forward with no token, or one the token does not allow, is refused before anything is written.
The publisher recorded with the record is the one the leader verified.

Third, at which term?
The forward names the term the entry broker saw, and the leader does not use it.
It proposes the batch at the term it leads now and answers when the batch commits, so a forwarded publish gets the acknowledgement the stream promises, whichever broker the client reached.

The entry broker acknowledges the client from the leader's answer and from nothing else.
It holds the shard's next forward until this one is answered, which keeps one publisher's batches in order across the hop.

### When the answer does not come

The entry broker sorts every outcome by one question: could the leader already have applied this batch?

| What happened | Applied? | What the entry broker does |
| --- | --- | --- |
| Nothing was sent: the peer was unreachable, or over its in-flight limit | No | Tries again |
| `NotLeader` | No | Tries the broker it names |
| `Unavailable`, `Overload`, `StaleRoute` | No, refused before writing | Tries again after a short pause |
| `Unauthorized` | No | Tells the client it is forbidden |
| `StorageFailed`: proposed, but its commit was not confirmed | Unknown | Tells the client the outcome is unknown |
| The connection dropped, or no answer came in time | Unknown | Tells the client the outcome is unknown |

It makes at most three attempts, inside a time budget shorter than the client's own wait.
A redirect back to a broker it has already tried, at the same term, is a loop, and ends the attempts.

The last two rows are never retried, because the batch may be in the leader's log and a second copy sent from inside the cluster would be a duplicate the client could not see.
The client holds the only means to resend safely, an idempotent producer, so the client is told and decides.

A forward waits at least one second longer than the leader's own commit wait, so when a commit is slow the leader's answer arrives first and the client learns why.

## The code

### Nothing before Hello

This is where every request on a peer connection meets the connection's identity.
It is in `serve_connection`, in `crates/server/felix-replication/src/peer/server.rs`:

<!-- expect-end: }; -->
<!-- expect: let bound = identity.lock().clone(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/peer/server.rs:651:680}}
```

Listing: A request that is not `Hello`, on a connection no `Hello` has bound, is refused and the connection closed.

What to notice:

- `identity` is set by the first accepted `Hello` and never changed. `from` is that node id, handed to whatever answers the request.
- The check is in the read loop, ahead of every handler, so no kind of request can skip it.
- The refusal is written, then the whole connection is closed with its own close code. A peer that skips the greeting is not one of Felix's, so it gets no second stream.

### A peer that states no layouts

This is how a sender picks a Raft layout for a peer, in `crates/server/felix-replication/src/raft/wire.rs`:

<!-- expect-end: } -->
<!-- expect: /// The layout to send a peer in: the highest both read. `None` when they -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/wire.rs:55:60}}
```

Listing: `choose_layout`: the highest layout both ends read, or nothing.

`UNSTATED_LAYOUTS` is the range 6 to 6, a few lines above.
This build writes layout 7, so a peer that stated nothing shares no layout with it, and is sent no Raft message.

### The leader's own term

This is the first step of `apply_on_raft`, in `services/felix-broker-service/src/serving/forward/owner.rs`.
By this point the leader has checked that it leads, and verified the client's token:

<!-- expect-end: }; -->
<!-- expect: let Some(term) = self.engine.raft_term(key) else { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/forward/owner.rs:321:325}}
```

Listing: A forwarded batch is proposed at the term this broker leads now.

`raft_term` asks this broker's own member, at this moment.
The term in the forward is not consulted.
A broker that stopped leading since the first check answers `Unavailable`.
Nothing was written, so the entry broker may try again.

### An answer that never came

This is one arm of the match on the leader's answer, in `forward_publish`, in `services/felix-broker-service/src/serving/forward.rs`:

<!-- expect-end: } -->
<!-- expect: Err(err) if err.may_have_been_sent() => { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/forward.rs:388:396}}
```

Listing: A forward that may have reached the leader is reported, never resent.

`may_have_been_sent` is true for a dropped connection, a timeout and a request abandoned at shutdown.
Every other transport error is returned before the frame left this broker.
`Indeterminate` reaches the client as the error code `unacknowledged`, which its client library reports as an unknown outcome.

## What goes wrong if you get this wrong

Trust the certificate alone, and every broker can pose as every other, because every certificate comes from the same authority.
Any broker could send a vote or an append in another broker's name.
A broker outside a shard's group could then take its leadership, and cut acknowledged entries from its log.

Trust the entry broker, and a client's permissions depend on the honesty of the broker it reached.
If the leader wrote whatever a peer forwarded, anything able to reach the internal port could write to any stream.
Carrying the client's token and checking it again makes the leader's decision depend on the client's authority.

Retry a forward whose answer was lost, and the first copy may already have committed.
The retry commits too, and the stream now holds the batch twice, with one acknowledgement.
No error was reported anywhere.

Read a silent peer as a match, and an older peer is sent bodies it cannot read and refuses each at its first byte.
To Raft that looks like a member that is down, with nothing to say the builds disagree.

## Proving it

The listener's rules are tested in `crates/server/felix-replication/src/peer/tests/`:

```sh
cargo test -p felix-replication --features raft --lib peer::tests::listener::
cargo test -p felix-replication --features raft --lib peer::tests::mtls::
```

`every_request_before_a_hello_is_refused` sends a Raft message, a forward and three other requests, each first on a new connection.
It expects each connection to be closed, and the handler to have seen nothing.
`a_peer_cannot_claim_a_node_id_its_certificate_does_not_carry` checks the name against the certificate.

The layout rule has tests on both sides of it:

```sh
cargo test -p felix-replication --features raft --lib layout
```

`a_peer_on_other_layouts_is_refused_with_the_reason` checks that nothing is sent and that the reason names both ranges.
`a_peer_that_reads_this_layout_is_sent_one` checks the other direction, and that a peer which states nothing is refused.

**Try breaking it.**
In `choose_layout`, read a silent peer as reading whatever this build writes:

```rust,broken
ours.common(theirs.unwrap_or(ours))
```

Before you run it, predict what a peer that states no layouts is now sent.
Run the layout tests again.
Two fail.
`a_sender_chooses_a_layout_the_peer_reads` expected layout 6 for a silent peer, and got the sender's highest:

```text
  left: Some(8)
 right: Some(6)
```

`a_peer_that_reads_this_layout_is_sent_one` fails at its last line.
It counts the messages sent to a silent peer and expects none, and one was sent.
Revert the change when you are done.

**What an operator would see.** During an upgrade across a layout change, the older brokers would refuse every Raft message from the newer ones.
Groups with members on both would lose those members, and `felix_broker_raft_peer_refusals_total` would stay at zero.

## Operating notes

### Renewing a broker's certificate

<div class="in-production">

**In production:** renew a broker's certificate by writing the new files and renaming them over the old ones. See `FELIX_INTERNAL_TLS_CERT` in the [environment variable reference](https://docs.getfelix.dev/reference/environment-variables/).

**Why:** A broker reads its certificate and key again every 30 seconds, and uses the new ones for its next handshake. Connections already open keep the identity they were made with, so a renewal drops no traffic. A certificate that does not verify against the authority is refused, and the old one is kept.

</div>

## Further reading

- [Broker-internal forwarding protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/internal-protocol.md), "Framing", "Handshake", "Capabilities", "Retrying a forwarded publish" and "The transport". Parts of this page are out of date at this release.
- [Threat model](https://docs.getfelix.dev/security/threat-model/), "Broker to broker": what a peer can and cannot do.
- [Errors](https://docs.getfelix.dev/clients/errors/): `unacknowledged` and `storage`, and what each client calls an unknown outcome.

## What comes next

A forward whose answer is lost leaves the client holding a batch that may or may not be in the log.
[Idempotent producers](idempotent-producers.md) shows how the client can send it again and have it land exactly once.
