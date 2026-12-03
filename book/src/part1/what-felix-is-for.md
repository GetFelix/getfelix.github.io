# What Felix is for

<!-- Revisit before v0.8.0. felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> What problem does Felix solve, and what does a running cluster look like?

*Terms used here:* [tenant](../appendices/glossary.md#tenant), [stream](../appendices/glossary.md#stream), [shard](../appendices/glossary.md#shard), [offset](../appendices/glossary.md#offset), [projection](../appendices/glossary.md#projection). This chapter introduces them.

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

Felix is one storage system read in many ways.
Its storage holds one kind of thing: a log of records, which only grows at its end.
A log is split into independent pieces called shards, and each shard is copied to several brokers, Felix's server processes.
Every stream shard is such a log, and so is every cache shard.
Streams, caches, queues and Felix's other semantics are projections of these logs: different ways of reading records.
Every semantic rests on the same log engine, so each one gets whatever that engine provides, durability and replication included.

## How it works

### The problem Felix replaces

Many systems need a large number of processes to hold the same changing state, and each consumer has to end up with an accurate local copy.
Seeing that something changed is not enough.

The usual answer stitches several systems together.
A database holds the authoritative value, a cache serves fast reads, a message broker carries change events, and a work queue distributes jobs.
Each piece has its own semantics and failure modes, and nothing gives you a shared story about consistency between them.
We took the other road: one engine that keeps every log.
The current value, the changes to it and the work derived from them are all readings of those logs.

### One kind of log, many projections

A projection is a view computed from a log.
It holds no data of its own that the log could not rebuild.
Felix has several:

- **A stream** is a stream shard's log read forward. A subscriber holds an offset and receives each record in order.
- **A queue** is a cursor over the same stream log, shared by a group of workers. It moves forward only as the workers finish records.
- **A cache** is a cache shard's own log, folded into a table of each key's latest value. A read returns the value the newest put for that key wrote.
- **A counter** is a running sum folded from signed deltas, which are records in the same cache shard's log.
- **An atomic commit** writes an event and the stream shard's own keyed state as one record, so no reader sees half of it.

```mermaid
flowchart LR
    W1["publish or commit"] --> SL[("stream shard logs")]
    W2["cache put or delete"] --> CL[("cache shard logs")]
    W3["counter add"] --> CL
    SL --> R1["stream subscribers<br/>read forward"]
    SL --> R3["queue workers<br/>share a cursor"]
    CL --> R2["cache reads and watches<br/>each key's latest value"]
    CL --> R4["counter reads<br/>the sum of the deltas"]
```

<p class="figure-caption">A write goes into a stream shard's log or a cache shard's log, and each semantic reads the log it belongs to. All of these logs are kept by one log engine.</p>

Each log is the only source of truth for what reads it.
Durability, crash recovery, placement on brokers and replication are each built once, in the log engine, and no projection reimplements any of them.
Logs do not share order, though: a cache put and a publish land in different logs, and neither kind of reader sees the other's records.
[One kind of log, many semantics](one-log.md) shows how this works in the code.

### What the premise makes possible

Because every semantic sits on one log engine, Felix can offer combinations that usually take several systems.

**Fanout to many subscribers.**
One publish can reach many subscribers.
Felix encodes it once, however many subscribers read it, and each subscriber has its own bounded queue.
Felix's published benchmarks measure fanout to 1 and to 10 subscribers on one machine ([Measuring performance honestly](../part9/measuring-performance.md#the-numbers-this-book-has-quoted)); larger fanout is what the design is built for, and is not measured.
This is how a large population of processes stays in step with state that changes quickly: configuration, routing tables, policy, membership, task assignments.

**Cache watches.**
A watch on a key or a key prefix can start from the current value and then deliver every write, in the order the shard applied them.
It can resume from an offset with no gap.
A watch that falls behind is ended with the offset to resume from, so a consumer never silently misses a change.
Coordination stores offer this "current value, then every change" contract at modest scale.
Felix offers it with the fanout of a messaging system, because a watch is one more reader of the cache's log.

**Queue workers.**
A consumer group divides a stream's records among its workers, so that one worker holds a record at a time.
A worker claims a record and acknowledges it when done, and a claim that is not answered in time lapses, and the record is handed out again.
A record that keeps failing is moved aside as a dead letter, so one bad record does not stop the queue.
The records are the stream's own, so the same stream can be fanned out to live subscribers and worked through by a group at once.

Each of these would normally be a separate system with its own storage.
In Felix they are logs of one kind, kept by one engine, with the same durability, recovery and replication behind each.

### Why one engine does not make each semantic worse

A system that tries to serve every use case often serves none of them well.
Our answer rests on where the difficulty lives.

**The hard parts are written once.**
The difficult code in any data system is durability, crash recovery, replication, leader election and fencing.
Most subtle bugs are in this code, and it takes years of testing to trust.
In Felix they exist once, in the log engine, and every semantic uses them.
A stitched-together architecture has a copy of each in every store, plus the glue between the stores, such as dual writes and cache invalidation, which is where consistency usually breaks.

```mermaid
flowchart LR
    DB[("database")] -. "dual write" .- MB[("message broker")]
    DB -. "invalidate" .- RC[("cache")]
    MB -. "enqueue" .- WQ[("work queue")]
```

<p class="figure-caption">Stitched together: each store has its own durability, recovery and replication, and glue keeps them in step.</p>

```mermaid
flowchart LR
    E[("log engine:<br/>durability, recovery,<br/>replication")] --> SL["stream logs"]
    E --> CL["cache logs"]
    SL --> P1["stream"]
    SL --> P3["queue"]
    CL --> P2["cache"]
    CL --> P4["counter"]
```

<p class="figure-caption">Felix: one engine keeps every log, and each semantic reads the logs it belongs to.</p>

**The premise is also a filter.**
We let a feature into Felix only if it can be a reading of a log.
That rules things out, as [What Felix is not](#what-felix-is-not) lists below.
Atomic commits span one shard, and atomicity across logs is an explicit non-goal.
Even within scope, we never make a new kind of record one that a reader may skip.
A broker that meets a record kind it does not know stops at it, because skipping is never safe in general.

**Every claim is checked.**
Felix's [projections document](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/projections.md) names a test for each thing a semantic promises.
A check, `task docs:evidence`, fails when a cited test no longer exists.
The [status table](https://docs.getfelix.dev/getting-started/what-felix-is-for/) marks what is partial, and says what is missing.

The design has a cost.
Everything rests on one log engine, so a bug in it affects every semantic at once.
So the log engine is where we concentrate testing: deterministic simulation, fault injection, history checking and TLA+ models.
Parts 3 and 9 of this book are about that work.

### What Felix optimizes for

<div class="in-production">

**In production:** set the broker-wide cap on subscriber queue memory, `FELIX_SUB_QUEUE_MAX_BYTES_TOTAL`. Make a stream durable if its consumers must not miss records. See [Running in production](https://docs.getfelix.dev/deployment/production/#memory).

**Why:** Each subscriber's queue has its own limit, so the worst case grows with the number of subscribers. The broker-wide cap turns that worst case into counted drops instead of an out-of-memory kill. On a durable stream a subscription that drops is ended with the offset to resume from, so a consumer can catch up from the log.

</div>

Three properties shape almost every design choice in this book.
The first is fanout: the work a publish needs is shared by all its readers, since it is stored once and encoded once.
The second is isolation.
Every subscriber has its own bounded queue.
When a queue is full, the default is to drop for that subscriber alone.
The third is predictable tail latency, which comes from giving every stage an explicit depth or byte limit, so overload shows up as a refusal or a drop and never as a growing backlog.

```mermaid
flowchart LR
    P["publisher"] --> B["broker: stored once, encoded once"]
    B --> Q1["queue A: room"] --> S1["subscriber A"]
    B --> Q2["queue B: room"] --> S2["subscriber B"]
    B -. "full: dropped for C alone" .-> Q3["queue C: full"] --> S3["subscriber C, slow"]
```

<p class="figure-caption">A full queue drops the record for its own subscriber only. The publisher and the other subscribers carry on.</p>

Isolation has a cost: a subscriber can miss records.
On a durable stream the loss is visible and recoverable: every delivered record carries its offset, and a subscription that drops is ended with the offset to resume from.
[Subscribing](../part2/subscribing.md), in Part 2, covers how that works.

### What a cluster looks like

<div class="in-production">

**In production:** run at least three brokers in at least three zones, with `FELIX_NODE_ZONE` set on each. Run the control plane as three or five members. See the [hardening checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** With three copies of every shard in three zones, a stream survives losing a broker, or a whole zone, and keeps taking writes. The control plane's members agree on its metadata by majority, so three members survive losing one, and five survive losing two.

</div>

Two kinds of process run a cluster.

**Brokers** hold the data.
Each broker holds copies of some shards and writes their logs to disk.
It fans records out to its subscribers, and for the shards it leads, it replicates new records to the other copies.
Clients talk to brokers over QUIC.

**The control plane** holds the metadata: tenants, streams, caches, the brokers it knows, and where each shard's copies live.
It decides placement and serves the metadata over REST.
It carries no payload data and never reaches into a broker; brokers read what it says and act on it.
[The control plane](../part5/the-control-plane.md), in Part 5, covers it in full.

```mermaid
flowchart LR
    P[Publisher] -->|QUIC| B1[Broker A]
    S1[Subscriber] -->|QUIC| B2[Broker B]
    B1 <-->|replication| B2
    CP[Control plane] -.->|placement and metadata| B1
    CP -.->|placement and metadata| B2
```

<p class="figure-caption">Brokers hold and replicate the data. The control plane holds the metadata and decides placement.</p>

A client can connect to any broker.
If the shard it wants lives elsewhere, the broker forwards a publish to the shard's owner or tells a subscriber where to go.

The quickest way to see this is the Docker Compose stack.
It starts a control plane, one broker and development credentials, and gives you `felixctl` to publish and subscribe from a second terminal.
[Docker Compose](https://docs.getfelix.dev/deployment/docker-compose/) has the commands, and the [Quickstart](https://docs.getfelix.dev/getting-started/quickstart/) goes further.

### The nouns

The rest of the book uses a handful of nouns without stopping to define them, so here they are together.

| Noun | What it is |
| --- | --- |
| **Tenant** | The top level of scope. A token belongs to one tenant, and quotas and fair shares are per tenant. |
| **Namespace** | A level of scope inside a tenant, such as `production` or `staging`. |
| **Stream** | A named log of records, split into shards, read forward from an offset. A stream's full name is `tenant/namespace/name`. |
| **Shard** | One independent, totally ordered log within a stream or a cache, with its own offsets. |
| **Offset** | A record's position in its shard's log. Offsets have meaning only within one shard. |
| **Durable stream** | A stream whose shards keep their logs on disk. Each shard's copies form a Raft group: they run the Raft protocol among themselves to agree on the log's order. |
| **In-memory stream** | A stream that keeps no log on disk. Nothing survives a restart, and the records it delivers carry no offsets. |
| **Replication factor** | How many brokers keep a copy of each shard. |
| **Consistency** | When a durable stream's publisher is answered: `Quorum`, once a majority holds the record, or `Leader`, from the leader's own log while its lease holds. |

[The kind of system Felix is](distributed-systems-primer.md) explains shards, copies and consistency properly.
The [glossary](../appendices/glossary.md) has every other term.

### What Felix is not

Felix is not trying to be the system of record, a general-purpose key-value store or data-structure server, or a broker with elaborate routing.
Databases, Redis or Valkey, and RabbitMQ already do those jobs well.
A cluster may span regions, and a stream created with a `region` keeps its leader and every copy there, but Felix has no bridge agent that copies a stream from one region to another.
Its nearest neighbours are the coordination stores named under cache watches above, and it aims at their semantics at the fanout and throughput of a messaging system.
[What Felix is for](https://docs.getfelix.dev/getting-started/what-felix-is-for/) makes that case in full and says, row by row, which capabilities Felix has.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
`felix-cluster up` has already created a stream for you, `orders`, in tenant `t1` and namespace `ns`.
Ask the control plane what it holds:

```sh
{{#include ../../labs/1.1-first-stream/steps.sh:info}}
```

You should see something like:

```text
{{#include ../../labs/1.1-first-stream/sample/info.txt}}
```

`orders` is a durable stream with one shard and one copy, so its log is on the broker's disk.
Its full name is `t1/ns/orders`: tenant, namespace, stream.

Publish three records:

```sh
{{#include ../../labs/1.1-first-stream/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/1.1-first-stream/sample/publish.txt}}
```

Each publish is answered once the record is in the shard's log, and the answer names the record's offset.
Your offsets may differ from these.
What holds is that they rise in the order you published.

Now read the stream from the start of its log, with each record's shard and offset:

```sh
{{#include ../../labs/1.1-first-stream/steps.sh:subscribe}}
```

The subscriber prints the records already in the log and then waits, because it asked for five records and only four have been published so far.
The first is a record `felix-cluster` published itself, to check that the shard was serving.
In another terminal, with the same `PATH`, publish one more:

```sh
{{#include ../../labs/1.1-first-stream/steps.sh:publish-live}}
```

You should see something like:

```text
{{#include ../../labs/1.1-first-stream/sample/publish-live.txt}}
```

The subscriber prints it as it arrives and exits:

```text
{{#include ../../labs/1.1-first-stream/sample/subscribe.txt}}
```

Each line is the shard, the offset and the payload.
Every record carries the offset its publish reported, so a reader always knows where it is in the log.
The subscriber read the old records and the new one the same way: it is one reader moving forward through one log, from an offset you chose.
That is the stream projection from [One kind of log, many projections](#one-kind-of-log-many-projections).
This lab runs one broker and one copy, so it cannot show replication, or a cache, a queue or a counter reading a log.
Labs in later chapters show each of them.

## The code

The isolation property is the one to see first, because the rest of the book keeps returning to it.
The broker's default overflow policy is a constant:

<!-- expect-end: const DEFAULT_SUB_QUEUE_POLICY: SubQueuePolicy = SubQueuePolicy::DropNew; -->
<!-- expect: const DEFAULT_SUB_QUEUE_POLICY -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker.rs:61:61}}
```

Listing: The broker's default overflow policy for a subscriber's queue.

`DropNew` means that when a subscriber's queue is full, the record that just arrived is dropped for that subscriber.
Nobody else is affected, and the publisher does not wait.
An operator can choose `Block` instead, which makes a publisher wait for room.

This test shows the default at work.
It is a unit test in `crates/server/felix-broker/src/broker/publish/tests.rs`, and it needs no network: the whole broker runs inside the test.
[A map of the code](code-map.md) explains why that is possible.

<!-- expect-end: assert!(sub.try_recv().is_err()); -->
<!-- expect: let broker = Broker::new(EphemeralCache::new().into()) -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish/tests.rs:94:120}}
```

Listing: A slow subscriber does not slow the publisher or a fast subscriber.

What to notice:

- `with_topic_capacity(1)` gives every subscriber a queue that holds one record.
- The subscriber never reads before the second publish, so its queue is full when `two` arrives.
- The second `publish` still returns. Its result counts the deliveries it made, and that count is `0`. The publisher is not held up by the full queue.
- The subscriber gets `one` and then nothing. `two` was dropped for it alone.

## What goes wrong if you get this wrong

If a publisher waited for its slowest subscriber, one stalled consumer would stall every publish to that stream.
Every other subscriber would then fall behind with it.
At high fanout, some subscriber is almost always slow: a paused process, a congested link, a full disk.
A design that blocks on the slowest reader makes the whole system as slow as its worst consumer.

That is why we drop by default.
It moves the problem to where it can be handled: the slow subscriber falls behind on its own, and on a durable stream it can see exactly where its gap starts.

## Proving it

The test above guards the default:

```sh
cargo test -p felix-broker --lib slow_subscriber_drops_messages_without_blocking_publish
```

**Try breaking it.**
In `crates/server/felix-broker/src/broker.rs`, change `DEFAULT_SUB_QUEUE_POLICY` from `SubQueuePolicy::DropNew` to `SubQueuePolicy::Block`.
Before you run the same command, predict who notices first: the publisher, the fast subscriber, or the slow one.

The test no longer finishes.
The second `publish` waits for room in a queue that its only subscriber will never drain.
After 60 seconds the test harness reports that it is still running.
That hang is the stalled publisher this chapter describes, reproduced in one process.
Revert the change when you are done.

## Further reading

- [What Felix is for](https://docs.getfelix.dev/getting-started/what-felix-is-for/): the problem, the workloads Felix fits, and the status of every capability.
- [Pub/Sub](https://docs.getfelix.dev/features/pubsub/): queue sizes and overflow policies.
- [Semantics](https://docs.getfelix.dev/architecture/semantics/): the exact delivery guarantees.
- [Docker Compose](https://docs.getfelix.dev/deployment/docker-compose/) and the [Quickstart](https://docs.getfelix.dev/getting-started/quickstart/): a running cluster.

## What comes next

Felix is a particular kind of distributed system.
[The kind of system Felix is](distributed-systems-primer.md) names that kind.
It also covers the ideas from the field the rest of the book leans on: shards, Raft, majorities and leases.
