# The cluster client

<!-- Revisit before v0.8.0. felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 2 lines here rest on an in-memory shard having no log and one placed owner, and on its generation not being a Raft term. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> How does a client find the right broker for every shard?

*Terms used here:* [cluster client](../appendices/glossary.md#cluster-client), [routing key](../appendices/glossary.md#routing-key), [shard count](../appendices/glossary.md#shard-count), [leader](../appendices/glossary.md#leader), [entry broker](../appendices/glossary.md#entry-broker), [publish ack](../appendices/glossary.md#publish-ack), [retry class](../appendices/glossary.md#retry-class), [idempotent producer](../appendices/glossary.md#idempotent-producer).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

The cluster client starts from a few broker addresses you give it, its **seeds**, and asks the first one that answers which other brokers exist.
For each stream it publishes to, it asks how many shards there are and which broker leads each.
It then works out a record's shard with the same function the brokers use and sends the record straight to that shard's leader.

Everything it learns this way is a cache over a path that already works, because any broker forwards a publish it does not lead.
So a wrong or missing answer costs a hop, never a record.
When a broker it was sent to says "not me", the client drops what it believed and asks again.

## How it works

The previous chapter's `Connection` talks to one broker, but a stream's shards can be led by different brokers.
A `Client`, the **cluster client**, holds a `Connection` for each broker it reaches, and it is what we recommend your application use, on one broker or many.
The Python, Node.js and C clients wrap the Rust client, and the C# client wraps the C one, so they behave the same way.

To use those connections well, a client has three things to find out, and it asks a broker for each.

| The question | The request | What comes back |
| --- | --- | --- |
| Which brokers can I connect to? | `topology` | Each broker's node id and the `host:port` it serves clients on |
| How is this stream split? | `stream_shards` | The shard count, and the mapping from keys to shards |
| Who leads each shard? | `shard_owners` | Per shard: the leader's node id, its address, and a generation |

Felix's client code calls a shard's leader its **owner**, and this chapter uses both words for the same broker.

### Seeds, and finding the rest

<div class="in-production">

**In production:** give the client more than one seed, as `host:port` names and not IP addresses. See [Connecting to a cluster](https://docs.getfelix.dev/clients/resilient-clients/#connecting-to-a-cluster).

**Why:** One reachable seed is enough to start, but if you list several, the first connection survives one of them being down. And when no broker the client knows answers, it resolves the names again, which is how it gets back in after a rollout has given every broker a new address.

</div>

A client connects to whichever seed answers first, and that broker becomes its **entry broker**, where it sends anything it has no better place for.

It then sends `topology`, and the broker answers with the brokers a client may connect to, as the control plane last described them.
A broker is listed only if it has been told where clients reach it, with `FELIX_CLIENT_ADVERTISE_ADDR`, because handing over an address that would refuse the connection is worse than handing over none.

That description can be wrong: a broker's view may be stale, or brokers may advertise addresses your client cannot reach.
The client keeps a list of every address worth trying, its **endpoints**, and each topology answer rebuilds it, so a broker that has left the cluster stops being tried.
But the client always puts the seeds back.
Whatever the cluster says about itself, the client never has fewer ways in than you configured, and that is what makes the answer safe to take.

A broker may advertise a name instead of an address, in which case the client resolves it when it is handed one, and checks that broker's certificate against the name.

### One connection per broker

One broker can be several things to a client at once, for instance its entry broker and the leader of a shard.
The client keeps one `Connection` for each broker whatever its roles, so a broker with both is connected to once.
Every stream to it, the three questions above included, is multiplexed on one QUIC connection, in the shared layout [A connection](a-connection.md#how-many-quic-connections) described.
A second connection opens only when the first is carrying all the streams it can, up to `cluster_conn_pool`, 8 by default.

### Working out the shard

A client that hashed keys its own way would keep aiming records at brokers that then had to forward them.
That is why we define the hash from a routing key to a shard once, in felix-wire, where clients can use it, as [Keys and shards](../part1/keys-and-shards.md) showed.
The client links the same crate, so for the same key it computes the same shard as the broker.

Before it can do that, it needs the stream's shard count, and whether the stream maps keys by modulo or by jump hashing.
The client's code calls the pair the stream's **width**.
It asks for the width with `stream_shards` on the first keyed publish to a stream, and keeps the answer.
A publish with no key needs no width, because it always goes to shard 0.

A kept width can go stale: if a stream is deleted and created again with another shard count, the client would go on routing by the old one.
So with each keyed batch the client states the width it routed by, and the broker refuses a batch whose width is not the stream's, with the error code `stale_width`.
The client then forgets the width and asks again.
It also asks again every 5 seconds while it publishes to the stream.

### Finding the leader

The shard number says which log a record belongs to, but not which broker to send it to.
One way the client learns that is by asking.
The first publish to a stream sends `shard_owners`, and waits up to a second for the answer.
The answer names each shard's leader, and the client keeps it as a snapshot for that stream.
It opens no connection yet, since a leader is connected to the first time one of its shards is published to.
A snapshot is trusted for 5 seconds, then refreshed by a task of its own while publishes carry on.

The client is also told.
A publish that reached a broker that does not lead the shard is forwarded, as [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed.
Its ack carries the leader's node id and address, the owner hint from [Event and ack frames](../part4/event-and-ack-frames.md#the-publish-ack).
The client remembers that leader for the shard, and sends the next batch there.

Answers about one shard can arrive out of order, so both kinds carry a **generation**, a number that only grows as a shard's leadership changes.
On a durable shard it is the leader's Raft term.
The client keeps an answer only if its generation is higher than the one it holds.

```mermaid
flowchart TD
    P["publish with a routing key"] --> W["shard = the stream's mapping<br/>applied to the key"]
    W --> O{"a leader known<br/>for this shard?"}
    O -->|"yes"| D["send to the leader"]
    O -->|"no"| E["send to the entry broker,<br/>which forwards"]
    D --> A{"the answer"}
    E --> A
    A -->|"ack"| K["done. A forwarded ack names<br/>the leader, and it is remembered"]
    A -->|"refused, nothing applied"| F["forget the leader,<br/>go through the entry broker"]
    A -->|"may have been applied"| U["returned to the caller"]
```

<p class="figure-caption">Where a publish goes. A known leader saves a hop, and the entry broker is always there when none is known.</p>

### Forwarding, and redirects

A request can land on a broker that does not lead its shard, and that broker has two ways to deal with it.

It can **forward** the request, sending it to the leader itself and relaying the answer, which is what happens to a plain publish and a cache request.
Your client needs to do nothing, but it pays in throughput, because the record is decrypted at the entry broker, encrypted again for the leader, and decrypted there.

Or it can **redirect**, which means refusing with `not_leader`, naming the leader and its address, and letting the client go there.
The retry class of that refusal is `redirect`, which says nothing was applied.
A subscribe, a consumer-group request and an idempotent publish are redirected.
A subscription has to be served by a broker that holds a copy of the shard, its leader or a follower that knows the leader.
An idempotent publish must reach the leader by one path only, as [Idempotent producers](../part4/idempotent-producers.md) explained.

The cluster client follows a redirect by itself: it connects to the broker named, sends the request again, and remembers that broker for the shard.
In the middle of a move, though, two brokers that disagree could bounce a client between them for ever.
So for a subscribe or a group request it follows at most three in a row, and never returns to a broker it has already tried.

### When what it knows is wrong

Leadership moves when a broker fails, a shard is rebalanced, or a broker is drained before an upgrade, and the client finds out when it sends to the broker it remembered.

```mermaid
sequenceDiagram
    participant C as Cluster client
    participant A as Broker A, entry
    participant B as Broker B, old leader
    participant D as Broker C, new leader
    C->>B: publish, shard 2
    B-->>C: refused: not_leader, nothing applied
    Note over C: forgets B for shard 2
    C->>A: the same publish
    A->>D: forwarded
    D-->>A: committed
    A-->>C: ack, naming broker C
    Note over C: remembers C for shard 2
    C->>D: the next publish, shard 2
```

<p class="figure-caption">A shard's leadership moved from B to C. The client's remembered leader refuses, and the entry broker's forward teaches it the new one.</p>

What it does next depends on who refused.

When a **remembered leader** says nothing was applied, waiting and asking it a second time only delays the record, because that broker was deposed or is draining and will not start leading the shard again.
So the client forgets it at once and sends the same publish through the entry broker with no wait.

A refusal from the **entry broker** means the cluster itself has not settled, for example while a shard is between leaders.
The client backs off and tries again, under its **reconnect policy**:

| Setting | Default | What it bounds |
| --- | --- | --- |
| `attempts` | 5 | How many times one call tries |
| `backoff` | 200 ms | The first wait's ceiling. It doubles each attempt |
| `max_backoff` | 2 s | The longest any one wait can be |
| `deadline` | none | The whole call, across every attempt and wait |

Every client of a cluster notices a failover at the same moment, and if they all waited the same time they would arrive together at the broker that was just elected.
Each wait is a random time between zero and its ceiling.

A broker that does not answer at all is a different case.
The client replaces its entry broker with another endpoint, trying the one that just failed last, and asks `topology` again.
The failed publish may have been written, so it is returned to the caller, and [Unknown outcomes and retries](unknown-outcomes.md) covers what a caller does with it.

A rollout that restarts every broker at a new address leaves a client holding only dead addresses, and the names are the only way back in.
So if no endpoint answers, the client resolves every name it holds again, both its seeds and the names brokers last advertised.

### What a single connection lacks

If you use a `Connection` alone, without the cluster client, its broker failing ends it for good, even though every other broker could have served.
For as long as it runs, every publish to a shard its broker does not lead is forwarded.
And a `not_leader`, which the cluster client would have followed, reaches your code as an error to act on.

Felix's tools use a `Connection` to talk to one named broker.
For an application we recommend the cluster client even against a single broker, where discovery finds nothing to add.

## Try it

Start a cluster and point `felixctl` at it as [Running the labs](../introduction.md#running-the-labs) shows, with three brokers, four shards and three copies of each:

```sh
felix-cluster up --nodes 3 --shards 4 --replication-factor 3
```

First, see what the cluster would tell a client.
`topology` asks a broker for the leader of each shard of `orders` and for the brokers clients can connect to:

```sh
{{#include ../../labs/7.2-cluster-client-routes/steps.sh:owners}}
```

You should see something like:

```text
{{#include ../../labs/7.2-cluster-client-routes/sample/owners.txt}}
```

These are the answers to the `topology` and `shard_owners` requests in the chapter's first table.
Your leaders and ports will differ, so note which broker leads which shard on your run.

Now run a cluster client, using a short program that gives it only two of the three brokers as seeds, publishes six keyed records, and prints the shard each went to and that shard's leader.
It gets the shard from the report of each `publish_records` call, and the leaders from the `shard_owners` answer of its entry broker.

Make a crate named `cluster-client-routes` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/cluster-client-routes.rs}}
```

Build it with `cargo build --release`, put its `target/release` directory on your `PATH`, and run it from the directory that holds `token.jwt` and `brokers.pem`:

```sh
{{#include ../../labs/7.2-cluster-client-routes/steps.sh:route}}
```

You should see something like:

```text
{{#include ../../labs/7.2-cluster-client-routes/sample/route.txt}}
```

The first line shows discovery.
The client was given two seeds but holds three endpoints, because the entry broker's `topology` answer named the third and the seeds stay in the list.
Each following line is a record whose shard the client worked out itself, with the same function the brokers use, and since the hash is fixed, a key gets the same shard on every run.
Compare the leaders with the `topology` table, shard by shard, and you should find the same ones.
By the chapter's flowchart, the client sends each record to that leader.
The last line counts one connection for each broker the client reached, whatever role it plays, as in "One connection per broker".

The program pairs each shard with the leader its entry broker named, but it does not watch which connection a record took.
Nor can it show you a wrong guess, since a redirect or a re-route needs a leader to move while the client runs, and this cluster's leaders stay where they are.

## The code

### The seeds stay

This is the end of `Client::refresh_topology`, in `crates/sdk/felix-client/src/cluster.rs`.
`discovered` holds the addresses the broker's answer resolved to:

<!-- expect-end: *endpoints = next; -->
<!-- expect: let mut next = discovered.clone(); -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster.rs:365:371}}
```

Listing: A topology answer replaces the list of endpoints, and the configured seeds are put back.

What to notice:

- `next` starts from the answer, not from the old list, which is how a broker the cluster no longer names gets dropped.
- The seeds are added to whatever the answer held, so even an empty or wrong answer leaves the client with exactly what it was configured with.

### The broker's own function

This is the body of `StreamWidths::shard_of`, in `crates/sdk/felix-client/src/publish/widths.rs`:

<!-- expect-end: (shard, width) -->
<!-- expect: let stream_key = StreamKeyRef::new(tenant_id, namespace, stream); -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/publish/widths.rs:190:208}}
```

Listing: The client asks for a stream's width once, then routes each key with felix-wire's function.

What to notice:

- `get_or_init` means concurrent first publishes share one question. Every later publish uses whichever answer lands, so two callers cannot route one key by two widths.
- `shard_for_routing` is the function from [Keys and shards](../part1/keys-and-shards.md), called with the stream's own mapping. We write nothing about the hash a second time in the client.
- The width is returned with the shard and travels with the batch, which lets the broker check the width that chose the shard.

### An older answer does not win

This is `replaces`, in `crates/sdk/felix-client/src/cluster/routing.rs`.
It decides whether a leader learned now takes the place of the one remembered:

<!-- expect-end: } -->
<!-- expect: fn replaces( -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/routing.rs:164:173}}
```

Listing: Generations order two answers about one shard.

What to notice:

- With the same width on both sides, only a higher generation replaces. Without that rule, two brokers in the middle of a move would take turns overwriting each other in the client's memory.
- Under two different widths, the shard number names two different shards, and their generations say nothing about each other. We let the newer report win there, so that an entry from a stale width cannot keep the right leader out.

### Forget a stale route at once

This is the middle of `next_step`, in `crates/sdk/felix-client/src/cluster/retry.rs`.
It decides what follows a broker's refusal, by its retry class:

<!-- expect-end: RetryClass::Retry | RetryClass::Redirect => backoff, -->
<!-- expect: RetryClass::Fatal => Next::Fail, -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/retry.rs:321:332}}
```

Listing: A refusal from a remembered leader re-routes, and the same refusal from the entry broker backs off.

What to notice:

- `attempt.routed` is true when the request went to a remembered leader, not to the entry broker. That one fact separates `Reroute` from `backoff`.
- The decision reads the class and not the code, because a code this client has never seen still carries a class it knows, as [Event and ack frames](../part4/event-and-ack-frames.md#codes-and-retry-classes) showed.
- `stale_width` and `stale_claim` are excluded from the re-route. Both come from a broker that does lead the shard, so the route is not what is wrong.
- `OutcomeUnknown` fails unless the caller said a resend is acceptable. [Unknown outcomes and retries](unknown-outcomes.md) depends on that line.

## What goes wrong if you get this wrong

**Letting discovery replace the seeds.**
Suppose a client kept only what a broker told it.
One wrong answer, whether from a stale view or from brokers advertising addresses the client cannot reach, could leave it with no address that works and no way to ask again.
Because we keep the seeds, the worst a bad answer can do is add addresses that fail.

**A hash of the client's own.**
A client with its own hash would still get each record into the right shard, since the broker decides.
But it would be aiming at the wrong leader, so every keyed publish would be forwarded, and two batches with one key could travel by two connections and arrive out of order.

**Asking a deposed leader again.**
Suppose a client backed off and asked the same broker again.
It would spend its retry budget there, and your publish would be late, or fail, while another broker was ready to take it.
The exercise below removes the immediate re-route.

**Following redirects without a bound.**
During a move, the old leader can name the new one before the new one has taken over, and the new one can name the old, so an unbounded client would loop between them.
With a limit of three hops and a list of brokers already tried, the caller sees an error instead.

## Proving it

The retry decisions are plain functions, tested with no broker at all, in `crates/sdk/felix-client/src/cluster/tests/decisions.rs`:

```sh
cargo test -p felix-client --lib cluster::tests::decisions::
```

`every_code_from_the_entry_broker` holds the whole table, which is each of the twenty error codes and what the client does with it.
It fails if a code is added to felix-wire and nobody decided.
`a_routed_retry_or_redirect_reroutes` checks that `shard_unavailable`, `draining` and `not_leader` from a remembered leader each give `Reroute`.

The rest of the client's tests run it against stub brokers on the loopback interface, in the same directory:

```sh
cargo test -p felix-client --lib cluster::tests::
```

`a_name_is_resolved_again_when_every_broker_has_moved` gives a client one seed name, moves every broker, and checks that the next publish lands.
`generations_decide_unless_the_widths_differ` pins the rule in the third listing.
`discovered_owners_take_publishes_that_get_no_ack` checks that a publish asking for no acknowledgement still goes to its shard's leader, which only the `shard_owners` answer can teach.

**Try breaking it.**
In `next_step`, make a refusal from a remembered leader back off like any other, by changing the result of the first `Retry | Redirect` arm:

```rust,broken
backoff
```

Before you run it, predict what a publish does when the broker it remembered has just handed the shard to another.
Run the decision tests again.
Two fail.
`a_routed_retry_or_redirect_reroutes` fails at its first assertion, for the first code it tries:

```text
  left: Backoff { at_least: 0ns }
 right: Reroute
shard_unavailable
```

`an_unknown_code_follows_its_class` fails with it, since it checks the same re-route for a code the client does not know.
Revert the change when you are done.

**What an operator would see.** Nothing on the brokers. After a rebalance or a drain, each long-running client's next publish to a moved shard would wait out a backoff before it went through the entry broker. A subscription sent on to a broker that no longer held the shard would not go back and ask again.

## Operating notes

### Tell each broker where clients reach it

<div class="in-production">

**In production:** set `FELIX_CLIENT_ADVERTISE_ADDR` on every broker, to a DNS name where you can. See the [environment variable reference](https://docs.getfelix.dev/reference/environment-variables/#node-identity-and-membership).

**Why:** A broker with no advertised client address is left out of `topology`, and a redirect or an owner hint that names it carries no address. So clients reach it only through a seed, and its shards only by forwarding. We suggest a name because it survives the broker moving to a new IP, and the client checks the broker's certificate against it.

</div>

### Set a deadline from your own latency budget

<div class="in-production">

**In production:** leave the reconnect policy's attempts and backoff at their defaults, and set its deadline only from your application's own latency budget, above the client's publish timeout. See [Reconnection](https://docs.getfelix.dev/clients/resilient-clients/#reconnection).

**Why:** We leave the deadline off by default. If you set one shorter than a single attempt's own timeout, it prevents any retry, because the first attempt spends the budget, and a client that would have ridden out a failover fails instead.

</div>

## Further reading

- [Running a client against a cluster](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/multi-node-client.md): discovery, connections, redirects and the retry table, in full.
- [Resilient clients](https://docs.getfelix.dev/clients/resilient-clients/): the same behaviour from each language's client, with examples.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md): the `topology`, `stream_shards`, `shard_owners` and `not_leader` messages.
- [Sharding](https://docs.getfelix.dev/features/sharding/): routing keys and the two mappings.

## What comes next

The client now knows which broker leads each shard, and holds a connection to it.
[Publishing from a client](publishing-from-a-client.md) follows a publish call from the application to the frame on the wire.
