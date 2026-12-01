# A connection

> What does a client hold open to one broker, and what happens on it?

*Terms used here:* [frame](../appendices/glossary.md#frame), [control stream](../appendices/glossary.md#control-stream), [event stream](../appendices/glossary.md#event-stream), [negotiation](../appendices/glossary.md#negotiation), [baseline](../appendices/glossary.md#baseline), [request id](../appendices/glossary.md#request-id), [unknown outcome](../appendices/glossary.md#unknown-outcome), [cluster client](../appendices/glossary.md#cluster-client).

## The short answer

A client reaches a broker over QUIC, with TLS 1.3, and checks the broker's certificate against the name it dialled.
On that connection it opens many streams, and each stream does one job: a publish writer, a cache worker, or one subscription.
Every stream authenticates for itself with the client's token, as the first thing it does.
The broker opens one more stream per subscription, one-way, to deliver its events.

One QUIC connection to a broker is enough until its streams are used up.
When a connection dies, only the streams on it fail.
What was waiting on them is told, and a publish that had already been sent is reported as an unknown outcome.

## How it works

Part 7 is about Felix's client, and the Rust client, `felix-client`, is the reference for it.
This chapter covers the smallest unit: one client talking to one broker.
[The cluster client](the-cluster-client.md), the next chapter, holds one of these for each broker it reaches.

The code has a name for this unit, `Connection`.
The name needs care, because a `Connection` is not one QUIC connection.
It is everything a client holds open to one broker, and it can hold several QUIC connections.
This chapter says "QUIC connection" for the transport's, and `Connection` for the client's.

### The QUIC connection and its TLS

<div class="in-production">

**In production:** offer the `felix/1` ALPN from every client, then set `FELIX_TLS_REQUIRE_ALPN=true` on the brokers. See the [hardening checklist](https://docs.getfelix.dev/security/hardening/#certificates-and-tls).

**Why:** A broker with the setting serves only clients that negotiate `felix/1`. It is off by default because clients built before ALPN existed offer none, so turn it on only once every client offers the protocol.

</div>

A client dials a broker's address and gives a **server name**.
The TLS handshake is TLS 1.3, the only version QUIC allows.
The client verifies the broker's certificate against the operating system's trust store, or against a CA file it was given, and the certificate must carry the server name.
A mismatch fails the connect.
A broker can also ask clients for a certificate of their own, and a client configured with one presents it.

**ALPN** is the part of a TLS handshake where the two ends name the protocol they will speak.
Felix's client protocol is named `felix/1`.
A client offers it only when asked to, because QUIC refuses a handshake where the client offered a protocol and the server chose none.
A broker's client listener selects `felix/1` for a client that offers it, and refuses a client that offers only some other protocol, such as the brokers' internal one.
A client that offers none is accepted unless the broker requires ALPN.

Two timers keep a connection honest.
A QUIC connection that has been silent for the **idle timeout**, 6 seconds by default, is closed.
A broker that is killed or cut off sends nothing to say so, and the idle timeout is how its clients find out.
A quiet but healthy connection must not die the same way, so each end sends a **keep-alive** every 2 seconds when nothing else is flowing.
A subscription to a stream nobody is publishing to is exactly that case.

### Every stream does one job

A QUIC connection carries many independent **streams**.
A stalled stream does not hold up the others, which is why Felix gives each job its own.

```mermaid
flowchart LR
    subgraph Q["one QUIC connection to a broker"]
        P["publish streams<br/>one writer task each"]
        C["cache streams<br/>one round trip at a time"]
        S["one stream per subscription,<br/>or per one-off request"]
        E["event streams,<br/>opened by the broker"]
    end
    A["application"] --> P
    A --> C
    A --> S
    S -. "subscribed, with an id" .-> R["event router"]
    E --> R
    R --> SUB["the subscription<br/>waiting for that id"]
```

<p class="figure-caption">The streams on one connection. The client opens the first three kinds, and each authenticates on open. The broker opens the event streams.</p>

Every stream the client opens is bidirectional, and is a [control stream](../part2/a-publish-arrives.md#1-the-frame) in the sense Part 2 used: frames go out, and answers come back on the same stream.
There is not one control stream per client.
There are many, sorted by what they carry:

| Stream | How many, by default | Opened | What runs on it |
| --- | --- | --- | --- |
| Publish | 8: `publish_conn_pool` (4) times `publish_streams_per_conn` (2) | At connect | One writer task per stream. By default, publishes to one Felix stream always go to the same writer, so they stay in order. |
| Publish, for one shard | Up to 4 per broker, `publish_shard_streams` | The first time a cluster client publishes to that shard | The same, for one shard alone, so a shard that stalls holds only its own stream. |
| Cache | 32: `cache_conn_pool` (8) times `cache_streams_per_conn` (4) | At connect, or at the first cache request | One request and its answer at a time. |
| Subscription or one-off request | One each | When asked for | A `Subscribe` and its answer, or another request that needs a stream to itself. |
| Event | One per subscription | By the broker | Event batches, one-way from the broker. |

The Rust client opens no one-way stream of its own.
A publish that asks for no acknowledgement travels on the same publish streams as one that does.

### How many QUIC connections

A `Connection` is built in one of two layouts.

**Shared** is what a cluster client holds for each broker.
Every stream goes on one QUIC connection.
A second is opened only when the first is saturated: it carries `cluster_streams_per_conn` streams, 1,024 by default, or the broker has granted no more stream credit.
The ceiling is `cluster_conn_pool`, 8.
At the ceiling, a new stream waits for whichever connection gets credit back first.

**Pooled** is what a tool gets when it connects to one named broker directly.
Publish, cache and event streams each get a pool of QUIC connections of their own, so each kind can have its own transport tuning.
A pool opens a connection only when a stream needs one, one stream per connection until the pool is full.

In both layouts a new stream goes on the live connection that carries the fewest.

A broker may listen for clients on several ports, each with its own socket.
Its `AuthOk` then lists those ports, and the client spreads later connections across them.
Only the port is taken from that list.
The host stays the one already dialled, so an `AuthOk` cannot move a client to another machine.

### The handshake on each stream

A stream's first exchange is `Auth` and `AuthOk`.
[Negotiation, not versions](../part4/negotiation-not-versions.md) covered the bits the two messages trade.
This is what the client does around them.

```mermaid
sequenceDiagram
    participant A as Application
    participant C as Client
    participant T as Token provider
    participant B as Broker
    A->>C: connect
    C->>T: current token?
    T-->>C: token
    C->>B: QUIC and TLS handshake
    C->>B: open a stream, auth with the token and the client's bits
    alt accepted
        B-->>C: auth_ok with the broker's bits
        Note over C: every baseline bit there? Keep the answer for this stream
    else the credential is refused
        B-->>C: error, and the stream is closed
        C->>T: that token was refused. A newer one?
        T-->>C: a different token
        C->>B: open a new stream, auth once more
    end
```

<p class="figure-caption">Opening one stream. The token is fetched before anything is dialled, and a refused token is replaced at most once.</p>

**The token comes first.**
The client asks its token provider for the current token before it dials.
A slow provider is then bounded by its own 30-second limit, and not by the broker's handshake timer.
The connect itself, handshake and first streams included, is bounded by `connect_timeout`, 10 seconds by default.

**The answer is checked, then kept.**
The client checks that the broker's `AuthOk` advertises every bit of the broker's 0.8 baseline.
A broker that falls short is refused on the spot, with an error that names the missing bits.
Nothing past the handshake ever tests for a baseline bit again.
What the broker offered beyond the baseline is kept with the stream, and every later decision on that stream reads it.

**A refused credential gets one more try.**
A broker that refuses the token answers `unauthenticated` or `forbidden` and closes the stream.
The client tells its provider that token was refused and asks again.
If the provider now has a different token, the client opens a new stream and authenticates once more.
This catches a token that expired a little earlier than its expiry time said, for example because two clocks disagree.
If the provider returns the same token, the refusal stands.

Not every refusal is about the credential.
A broker that is draining or overloaded also refuses a new stream, with a code that says so.
That is not an authentication failure, and it does not throw the token away.

Each stream authenticates for itself, so streams for different principals can share one QUIC connection.
The broker authorizes each stream's requests by that stream's own token.
A connection also outlives a token: [Staying authenticated](staying-authenticated.md), later in this part, covers how a long-lived stream moves to a new one.

### Matching answers to requests

Each kind of stream matches answers in the simplest way that is correct for it.

**A publish stream** carries many publishes at once, so each acknowledged publish has a [request id](../part4/event-and-ack-frames.md#the-publish-ack) and the ack repeats it.
A broker that granted a **publish window** in its `AuthOk` answers a stream's publishes in the order it received them, and lets that many be unanswered at once.
Any other broker answers each as it completes.
Either way the id, not the position, says which publish an answer is for.
A client waits up to 30 seconds for an ack.
That limit is a backstop for a broker that is alive and never answers: a dead broker is found by the idle timeout long before.

**A cache stream** runs one request and its answer at a time.
The answer is the next frame on the stream, and the request id is only a check.
Callers reach a cache stream through a bounded queue, which is what pushes back when the stream falls behind.

**A subscription** has two streams to bring together.
The client opens a stream, sends `Subscribe`, and reads `Subscribed`, which carries a **subscription id** the broker chose.
The broker then opens the event stream, whose first frame, `event_stream_hello`, carries the same id.
Nothing after that frame names the subscription again, so the stream itself is the binding.

Each QUIC connection has an **event router**: one task that accepts the broker's one-way streams and reads each one's hello.
A subscription registers its id with the router and waits.
The two can arrive in either order, so the router keeps both sides: subscriptions waiting for a stream, and streams waiting for a subscription.
Both are capped, at 16,384 together by default, so a broker that opens streams nobody asked for cannot grow the client's memory without bound.
A subscription waits for its stream no longer than the connect timeout, then fails as a lost subscription.

### When the connection drops

A QUIC connection ends when the broker closes it, or when the idle timeout passes with nothing heard.
Every stream on it then fails, and each failure goes to whatever was waiting on that stream.

| What was on the stream | What its owner is told |
| --- | --- |
| A publish still queued in the client, never written | An error. It never left the client. |
| A publish written, with no ack yet | The acknowledgement was lost. The broker may have appended the record: an unknown outcome. |
| A cache request in flight | An error on that request |
| A subscription | The subscription is lost, with the transport's reason |

A dead QUIC connection takes only its own streams with it.
It is dropped from the set the next time a stream is placed, and its slot is filled again when a stream needs the room.
A subscription opened afterwards therefore gets a new connection without anyone asking for one.

The publish and cache streams are different, because they are opened once.
A `Connection` that has lost the QUIC connection under them is finished.
It reports itself unusable, and it does not rebuild itself.

Rebuilding is the cluster client's job.
The next time it needs that broker, it finds the old `Connection` unusable and builds a new one in its place.
Whoever still holds the old one keeps it until their own work on it fails.
How many times the cluster client tries, how long it waits between tries, and which requests it may send again are a policy of their own.
[The cluster client](the-cluster-client.md) and *Unknown outcomes and retries* cover it.

One rule holds at every level.
The client never resends a publish whose acknowledgement was lost.
It reports the unknown outcome, and the application decides.

### Shutting down

Dropping a handle ends it, and dropping cannot wait.
So a clean shutdown waits first, in this order:

1. **Stop reading.** Drop each subscription, which closes it on the broker. A subscription holds its own stream, so closing the client does not stop it.
2. **Flush what was written.** A publish with no acknowledgement returns once it is queued in the client. `finish` waits until everything queued has been written, and acknowledged where an ack was asked for, then closes the publish streams. It ends publishing for every publisher that shares them.
3. **Close the client last.** Whatever is still pending fails, and a publish that may have been sent is reported as an unknown outcome.

`finish` is bounded by `finish_timeout`, 60 seconds by default.
A broker that never settles a commit, or never closes its side, fails it with an error.
The publishes still waiting for an ack are then unconfirmed, and anything still buffered from unacknowledged publishes is lost.

## The code

### Refusing a broker below the baseline

This is the first thing the client does with an `AuthOk`, in `authenticate_stream`, in `crates/sdk/felix-client/src/connection/handshake.rs`:

<!-- expect-end: } -->
<!-- expect: let missing = felix_wire::broker_missing_baseline( -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/connection/handshake.rs:227:238}}
```

Listing: The client checks the broker's baseline before it keeps anything from the answer.

What to notice:

- `broker_missing_baseline` comes from felix-wire, the same crate the broker checks a client with. The two ends cannot disagree about what the baseline is.
- The three zeros are the flags, the features, and the second feature word. Any missing bit is an error, and the error names it.
- This runs on every stream, not once per connection. A stream is never used with a broker that did not pass it.

### One stream, placed on the connection with most room

This is the middle of `NodeConnections::place`, in `crates/sdk/felix-client/src/connection/node.rs`.
`candidates` holds the live QUIC connections to the broker, sorted with the least loaded first:

<!-- expect-end: } -->
<!-- expect: for link in &candidates { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/connection/node.rs:185:201}}
```

Listing: A new stream takes the first connection with room, and passes over one that is full or closed.

What to notice:

- The list is sorted by load, so the first connection at its stream budget ends the search: every later one is at least as full.
- The stream is counted against the connection before it is opened. Two callers placing at once each see the other's claim.
- `try_open_bi` polls the open once. It succeeds when the broker's stream credit allows a stream now, and reports `Saturated` when the open would have to wait. No timer is needed to tell the two apart.
- A closed connection is passed over like a full one. The code after this loop adds a connection, or waits at the ceiling.

### A stream that arrives before its subscription

This is the end of the event router's loop, in `crates/sdk/felix-client/src/connection/event_router.rs`.
By this point it has accepted a one-way stream from the broker, and read the subscription id from its hello:

<!-- expect-end: pending_streams.insert(subscription_id, recv); -->
<!-- expect: if let Some(waiter) = pending_waiters.remove(&subscription_id) { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/connection/event_router.rs:130:137}}
```

Listing: An event stream goes to the subscription waiting for it, or is kept until one registers.

What to notice:

- A waiting subscription gets the stream at once. Otherwise the stream is kept under its id, and the registration that arrives later finds it there.
- A second stream for an id that already has one is dropped. The first stream is the binding.
- The registration side of the loop, above this, is the mirror image. Neither order loses a stream.

## What goes wrong if you get this wrong

**One stream for everything.**
If publishes, cache requests and subscriptions shared one ordered stream, a large event batch would delay every publish ack behind it.
A stalled subscriber would stall the client's writes.
Separate streams let each job be slow on its own.

**Trusting an answer the broker did not give.**
A client that used a baseline feature without checking would send a request the broker cannot decode, or read a frame at the wrong positions.
Checking once, on every stream, is what lets the rest of the client assume the baseline without testing for it.

**Assuming the subscription registers first.**
The broker's `Subscribed` and its event stream travel on different streams, and QUIC promises no order between streams.
A router that dropped a stream nobody was waiting for yet would lose that subscription's events for good, and the subscriber would wait for a stream that had already come.

**Keeping a dead connection in the set.**
A closed QUIC connection that still counted as live would be offered to every new stream.
Each would find it closed, and the client would report one connection more than it has.
The exercise below does exactly this.

**Resending a publish after the connection dropped.**
The broker may have appended the first copy before the connection died.
A second copy sent on the new connection would be a duplicate with no error anywhere.

## Proving it

The tests for the connection set are in `crates/sdk/felix-client/src/connection/node/tests.rs`.
They run a small broker inside the test that accepts connections and echoes frames:

```sh
cargo test -p felix-client --lib connection::
```

`streams_share_one_connection_while_it_has_room` and `grows_to_the_ceiling_when_stream_credit_runs_out` cover placement.
`a_dead_connection_is_replaced_and_only_its_streams_fail` opens four streams on two connections and kills one connection.
It checks that the two streams on it fail, that the other two still work, and that the next streams get a new connection in the dead one's slot.

The router's tests are in `connection/event_router/tests.rs`.
`stream_arrives_before_registration_is_delivered` opens the broker's stream first and registers the subscription second.
The handshake's are in `connection/handshake/tests.rs`: `a_credential_refusal_fetches_a_fresh_token` and `a_draining_or_overloaded_refusal_keeps_the_token` pin the two kinds of refusal.

**Try breaking it.**
In `connection/node.rs`, make `State::prune` keep every connection, closed or not:

```rust,broken
fn prune(&mut self) {}
```

Before you run it, predict how many connections the client will say it has after the broker closes one of two.
Run the tests again.
One fails, `a_dead_connection_is_replaced_and_only_its_streams_fail`:

```text
  left: 2
 right: 1
```

The streams on the dead connection failed, as they should, and the survivors still work.
But the client still counts the closed connection as one of its two.
Nothing removes it, so its slot is never free for a replacement.
Revert the change when you are done.

**What an operator would see.** A client whose reported connection count never falls after a broker restart. It would still work, because a closed connection is passed over when a stream is placed, but each dead connection would hold a slot under the ceiling for the life of the process.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Trusting the broker

<div class="in-production">

**In production:** give the broker a real certificate that carries every name clients dial, and give clients the CA file when the CA is private. See [Trusting the broker](https://docs.getfelix.dev/clients/auth-and-tls/#trusting-the-broker).

**Why:** A client trusts the operating system's root certificates by default, and the server name must match a name in the broker's certificate. A mismatch fails the connect. The token is sent on this connection, so the certificate is what says who receives it.

</div>

## Further reading

- [Rust: Clusters and Operations](https://docs.getfelix.dev/clients/rust/operations/): connections per broker, the idle timeout and keep-alives.
- [Resilient clients](https://docs.getfelix.dev/clients/resilient-clients/#shutting-down-cleanly), "Shutting down cleanly": the order to close things in, in every language.
- [Authentication and TLS](https://docs.getfelix.dev/clients/auth-and-tls/): trust roots, client certificates, and what the broker checks.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Capability negotiation": the `Auth` and `AuthOk` exchange this chapter builds on.

## What comes next

One `Connection` reaches one broker, and ends when that broker does.
[The cluster client](the-cluster-client.md) holds one for every broker it needs, finds the broker that leads each shard, and replaces a connection that is gone.
