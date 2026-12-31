+++
title = "Why I Built Felix: One Distributed System Instead of Three"
description = "Streams, work queues, and key-value caches have different read semantics, but they can all be built as projections over one replicated append-only log."
date = 2026-12-30
slug = "why-i-built-felix"
path = "blog/why-i-built-felix.html"

[taxonomies]
topics = ["architecture", "replication", "performance"]

[extra]
read_minutes = 11
card = "cards/why-i-built-felix.svg"
+++

Felix started with an ordinary backend stack that grew one piece at a time.

I was building applications that needed asynchronous work distribution, so I deployed RabbitMQ.

Later, those applications needed caching, so I deployed Redis.

Eventually, I needed durable event streaming and replay, so I deployed Redpanda.

Each system did its job well. RabbitMQ handed work to background consumers reliably. Redis answered key lookups fast. Redpanda gave me an ordered, replayable log without running a JVM. None of them failed me on its own terms.

The problem was operating all three side by side. One application now sat on three separate distributed systems:

- Three deployment lifecycles and upgrade schedules.
- Three configuration models to learn and tune.
- Three sets of dashboards, metrics, and alerts.
- Three security models, where every service identity had to be granted permissions three different ways.
- Three sets of replication rules and failure modes to reason through before restarting a node.

Application code was also stuck holding the seams together. Whenever one action had to record an event and update cached state, my code had to write to two clusters in sequence and deal with the mess when the second write failed after the first succeeded.

My frustration was not that RabbitMQ, Redis, or Redpanda were bad. It was that I needed all three to build one application.

That frustration is why I started building [Felix](https://github.com/GetFelix/felix).

## One log, three ways of reading it {#the-central-question}

After running that stack long enough, I kept coming back to a basic question: *why do queues, streams, and caches need to be three separate distributed systems?*

Their APIs look completely different, but most of the difference comes down to how readers track their position:

- **Streams:** every subscriber maintains its own position in an ordered sequence of records.
- **Queues:** workers share responsibility for processing records, with acknowledgments tracking completed work.
- **Caches:** a key identifies the latest relevant value in the log.

You obviously can't swap a fanout stream for a work queue, and nobody wants to scan an entire event history just to read one cached key. Still, all three can be built as **projections over one append-only log**.

<figure class="fig ck">
      <div class="stage glow"><svg class="ck-svg" viewBox="0 0 460 390" role="img" aria-labelledby="wf1-t"><title id="wf1-t">Two stacked panels. Top panel, labelled three systems: an app writes separately to RabbitMQ for work queues, Redis showing order-42 pending, and Redpanda showing order-42 paid, with a broken dashed line marked glue drift between Redis and Redpanda because the second write failed. Bottom panel, labelled one append-only log: seven immutable records numbered 0 through 6 watched over by the Felix cat, with three independent pointers into the same records: cache[order-42] pointing at record 5, queue pointing at record 3, and stream pointing at record 6.</title><g font-size="16"><rect class="panel-bad" x="6" y="6" width="448" height="172" rx="10"/><text x="20" y="30" class="cap" font-size="14">THREE SYSTEMS</text><g class="rough"><rect class="box" x="20" y="80" width="70" height="48" rx="8"/></g><text x="55" y="110" text-anchor="middle" font-size="16">app</text><g class="rough"><rect class="metal" x="142" y="38" width="130" height="36" rx="7"/></g><text x="207" y="61" text-anchor="middle" font-size="15">RabbitMQ</text><text x="284" y="61" class="mono m" font-size="13.5">work queue</text><g class="rough"><rect class="metal" x="142" y="86" width="130" height="36" rx="7"/></g><text x="207" y="109" text-anchor="middle" font-size="15">Redis</text><text x="284" y="109" class="mono bad" font-size="13.5">order-42: pending</text><g class="rough"><rect class="metal" x="142" y="134" width="130" height="36" rx="7"/></g><text x="207" y="157" text-anchor="middle" font-size="15">Redpanda</text><text x="284" y="157" class="mono bad" font-size="13.5">order-42: paid</text><path class="ln" d="M90 96C114 90 116 56 142 56M90 104H142M90 112C114 118 116 152 142 152"/><path class="lnb dash" d="M207 122V134"/><text x="55" y="159" class="hand bad" text-anchor="middle" font-size="18.5">glue drift</text><rect class="panel-ok" x="6" y="192" width="448" height="192" rx="10"/><text x="20" y="216" class="cap" font-size="14">ONE APPEND-ONLY LOG</text><text x="280" y="242" class="mono" text-anchor="middle" font-size="14">cache[order-42]</text><path class="ln" d="M280 248V268M274 260l6 8 6-8"/><g class="chw"><rect x="20" y="272" width="40" height="38" rx="5"/><text x="40" y="297" text-anchor="middle" font-size="15" class="mono">0</text></g><g class="chw"><rect x="68" y="272" width="40" height="38" rx="5"/><text x="88" y="297" text-anchor="middle" font-size="15" class="mono">1</text></g><g class="chw"><rect x="116" y="272" width="40" height="38" rx="5"/><text x="136" y="297" text-anchor="middle" font-size="15" class="mono">2</text></g><g class="chw"><rect x="164" y="272" width="40" height="38" rx="5"/><text x="184" y="297" text-anchor="middle" font-size="15" class="mono">3</text></g><g class="chw"><rect x="212" y="272" width="40" height="38" rx="5"/><text x="232" y="297" text-anchor="middle" font-size="15" class="mono">4</text></g><g class="chw"><rect x="260" y="272" width="40" height="38" rx="5"/><text x="280" y="297" text-anchor="middle" font-size="15" class="mono">5</text></g><g class="chw"><rect x="308" y="272" width="40" height="38" rx="5"/><text x="328" y="297" text-anchor="middle" font-size="15" class="mono">6</text></g><path class="lnm" d="M184 335V314M178 322l6-8 6 8"/><text x="184" y="354" class="m" text-anchor="middle" font-size="15.5">queue</text><path class="lna" d="M328 335V314M322 322l6-8 6 8"/><text x="328" y="354" class="a" text-anchor="middle" font-size="15.5">stream</text><text x="184" y="375" class="m" text-anchor="middle" font-size="14.5">three positions on the same records</text><g class="rough"><g transform="translate(366 246) scale(0.54)"><path class="tl-e" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="tl" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="cf" d="M30 80C14 108 11 160 20 188L86 188C96 160 94 110 72 80Z"/><path class="cw" d="M38 90C33 120 37 150 50 168C63 150 67 120 62 90C56 97 44 97 38 90Z"/><ellipse class="cf" cx="38" cy="187" rx="12" ry="6"/><ellipse class="cf" cx="64" cy="187" rx="12" ry="6"/><g transform="translate(0 -2)"><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="hap" d="M31 47Q38 39 45 47M55 47Q62 39 69 47"/><path class="mo" d="M42 70Q50 79 58 70"/><path d="M33 83Q50 91 67 83" fill="none" stroke="var(--accent)" stroke-width="5" stroke-linecap="round"/></g></g></g></g></svg></div>
      <figcaption><b>Figure 1</b>Three separate clusters rely on application glue to agree. On one append-only log, streams, queues, and caches are three ways of indexing and reading the same bytes.</figcaption>
    </figure>

In Felix, every shard writes to an append-only log on disk. New records land at the end, and bytes already written are never modified in place.

For a **stream**, that log does almost all the work. A subscriber supplies its offset and reads forward in order, so the broker holds no durable per-subscriber state that a restart could lose.

For a **queue**, workers poll a consumer group on the shard. The group keeps a durable consumer-group cursor that advances across contiguous acknowledgments, hands out claims under a visibility timeout so a crashed worker can't hold a job forever, and moves repeated failures to dead letters.

For a **cache**, every `put` or `delete` is still a log append, paired with an in-memory key-to-offset index pointing each key at its newest record. Background compaction copies live keys forward to the tail and drops old sealed segments without rewinding offset numbers. Counters work the same way by folding signed deltas over the log.

None of these readings disturbs the others. Finishing a queue job doesn't move a stream subscriber's offset, and updating a key appends a record instead of overwriting history. [`docs/projections.md`](https://github.com/GetFelix/felix/blob/main/docs/projections.md) maps each projection to the integration tests that check it.

## How Felix puts this together {#introducing-felix}

Felix is a QUIC-native distributed data platform written in Rust. A cluster runs two binaries: **brokers**, which store shard logs, replicate data, enforce permissions, and serve clients over QUIC; and a **control plane**, which serves tenant metadata and shard placement over REST. Three or more control-plane nodes form an embedded Raft group (or run in memory for local dev), so there is no external database to run beside Felix.

Starting in Felix 0.8, every durable shard is also its own Raft group (`openraft`), while ephemeral in-memory streams run as single-voter memory groups on their assigned owner. Because streams, queues, and caches share that engine, they share the operational plumbing underneath:

- **One replication and recovery path.** A cache shard replicates, elects a replacement leader, and rebalances online through the exact same Raft code as a stream shard. Crash recovery follows one rule everywhere: a torn record at end-of-file is truncated on startup because it could never have been acknowledged, while a bad checksum in the middle of a segment halts startup rather than silently dropping acknowledged data.
- **One permission model.** Every call carries a `(tenant, namespace)` scope, checked at the broker with OIDC-exchanged JWTs down to a stream, cache, or key prefix, with mutual TLS between brokers.
- **One wire protocol and metrics surface.** Clients speak one framed protocol over QUIC that negotiates new features through capability bits instead of version bumps, and every service exposes Prometheus metrics.

<aside class="callout" aria-label="Consistency and disk durability">
      <p class="callout-t"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>Consistency and disk flushing are separate settings</p>
      <p>Durable streams and caches default to <code>Quorum</code> consistency in 0.8: writes wait for a Raft majority, and linearizable reads confirm leadership via a clock-free read-index round. <code>Leader</code> acknowledges from the leased leader alone for lower latency, trading a failover loss window. Disk flushing is set separately via <code>FsyncMode</code>: <code>Periodic</code> (250 ms default, surviving process crashes via the OS page cache), <code>OnCommit</code> (group-committed <code>fsync</code> before ack), or <code>None</code>. Details are in <a href="https://docs.getfelix.dev/architecture/semantics/">Delivery Semantics</a>.</p>
    </aside>

## Where one log pays off: atomic event and state updates {#atomic-commits}

Here is a concrete place where one log changes how you write application code.

Suppose an order service processes a payment, moving `order-42` from `pending` to `paid`. In a typical stack, the service does two things:

1. Publish an `order.paid` event so downstream workers send the receipt and start fulfillment.
2. Update the cache so anything reading `order-42` sees `paid` right away.

Those are two independent writes to two systems. If the stream write succeeds and the cache write times out, or the app crashes between the two calls, fulfillment starts on a paid order while readers hitting the cache still see `pending`. Neither cluster did anything wrong, and neither can tell they disagree. Closing that gap usually pushes you into transactional outbox tables, background reconciliation jobs, or awkward retry plumbing.

In Felix, when an event and its keyed state live on the same durable stream shard, you can write both in one **atomic commit**. Felix appends the event and the state update together as a **single indivisible record** at one log offset. Every reader sees both or neither: subscribers receive `order.paid` at that offset, a consumer group can pull it as work, and reading the state for `order-42` returns `paid` stamped with that offset as its version, before or after a failover.

In the client SDKs, you route to the shard by an `entity_key` like `order-42` and call `commit` (or `commit_if`, which only writes if the shard is still at the offset you last read), then read projected values with `state_get`. Code examples are in [Atomic Commits](https://docs.getfelix.dev/features/atomic-commits/).

It's important to be clear about where that guarantee stops:

- **One shard only.** Ordering and Raft consensus in Felix are per shard. A commit cannot span two shards, two streams, or a stream and a standalone cache; the client rejects cross-resource commits before sending anything.
- **No distributed transactions.** Standalone caches keep their own sharded logs, so a plain `cache_put` next to a `publish` is still two independent writes. Cross-shard transactions are not supported.
- **Current status is Partial.** Atomic commits work on durable shards today, but they aren't idempotent on retry yet (retrying after a lost response can append the commit twice), `commit_if` checks the whole shard's next offset rather than a per-key version, and shards holding commits don't reclaim disk segments under retention yet ([#4157](https://github.com/GetFelix/felix/issues/4157)).

## Why Rust and QUIC {#why-rust-and-quic}

Rust and QUIC aren't the reason Felix exists, and neither makes a system fast on its own. I picked them for specific problems on the hot path.

Rust gives predictable latency when a broker is busy. When a node is flushing segments to NVMe, answering Raft heartbeats, and fanning messages out to hundreds of subscribers at once, avoiding garbage-collection pauses keeps tail latency steady. Explicit ownership also makes byte-level memory limits practical: client and broker both gate in-flight traffic with byte-sized semaphores, and fanout encodes a published batch once into a shared reference-counted buffer whether ten or five hundred subscribers read it. Writing the reference `felix-client` in Rust also lets our Python, TypeScript, C, C#, and upcoming 0.9 Go SDKs wrap one core and run against one conformance suite.

On the network, clients speak QUIC (`quinn`) to brokers, while the optional Kafka listener and control-plane REST API use TCP. TLS 1.3 is built into QUIC's handshake so plaintext connections can't happen by mistake, and independent streams avoid TCP's socket-wide head-of-line blocking when a packet drops.

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 460 320" role="img" aria-labelledby="wf2-t"><title id="wf2-t">One QUIC connection with TLS 1.3 always on between a client box on the left and a broker box on the right. Four separated horizontal stream lanes sit between them: control (bidi) carrying publish, sub, and ack both ways; cache pool (bidi) carrying get and put both ways; sub 1 (uni) delivering events smoothly from broker to client; and sub 2 (uni) dashed in red and stopped at a window full badge on the client side while the other three lanes continue unaffected.</title><g font-size="15"><text x="230" y="26" class="cap" text-anchor="middle" font-size="13">ONE QUIC + TLS 1.3 CONNECTION</text><g class="rough"><rect class="box" x="12" y="42" width="72" height="258" rx="8"/></g><text x="48" y="176" text-anchor="middle" font-size="16">client</text><g class="rough"><rect class="box" x="376" y="42" width="72" height="258" rx="8"/></g><text x="412" y="176" text-anchor="middle" font-size="16">broker</text><text x="230" y="66" class="mono" text-anchor="middle" font-size="13.5">control (bidi): publish, sub, ack</text><path class="ln" d="M98 80H362M106 74l-8 6 8 6M354 74l8 6-8 6"/><text x="230" y="128" class="mono" text-anchor="middle" font-size="13.5">cache pool (bidi): get, put</text><path class="ln" d="M98 142H362M106 136l-8 6 8 6M354 136l8 6-8 6"/><text x="230" y="190" class="mono a" text-anchor="middle" font-size="13.5">sub 1 (uni): events flowing</text><path class="lna" d="M362 204H98M106 198l-8 6 8 6"/><text x="230" y="246" class="mono bad" text-anchor="middle" font-size="13.5">sub 2 (uni): stalled alone</text><path class="lnb dash" d="M362 268H198"/><g class="badp"><rect x="96" y="255" width="96" height="26" rx="5"/><text x="144" y="273" class="mono" text-anchor="middle" font-size="12.5">window full</text></g></g></svg></div>
      <figcaption><b>Figure 2</b>Each subscription gets its own broker-opened unidirectional QUIC stream, so a slow reader fills only its own flow-control window.</figcaption>
    </figure>

[Felix splits QUIC streams by role](https://docs.getfelix.dev/features/quic-transport/): one bidirectional control stream handles auth, publishes, subscribe requests, and acks; pooled bidirectional cache streams multiplex `get` and `put` calls by request ID so lookups don't pay stream setup; and each subscription gets its own broker-opened unidirectional stream with an independent flow-control window underneath Felix's bounded subscriber queue (`DropNew` by default, or `Block`).

User-space QUIC still needed tuning. Running `quinn` drivers on the shared async runtime originally capped macOS loopback throughput near 73 MB/s due to per-datagram wakeup latency; dedicating single-threaded I/O runtimes and tuning path-MTU bounds and ACK frequency removed that ceiling. Felix doesn't use 0-RTT, unreliable datagrams, multipath, or connection migration yet.

## What the numbers look like {#performance}

The argument for Felix is operational simplicity, not winning benchmark charts. Still, putting three workloads on one engine only makes sense if the engine stays out of the hardware's way.

Here are three representative **v0.8.0** results from our published Azure suite ([getfelix.dev/performance.html](/performance.html), commit `f2802bdd1892`), all sending **4 KiB records in batches of 64** over QUIC with TLS 1.3 on:

<div class="table-wrap">
      <table class="perf">
        <thead>
          <tr><th scope="col">Setup</th><th scope="col">Hardware &amp; shards</th><th scope="col">Durability before ack</th><th scope="col">Ingestion rate</th></tr>
        </thead>
        <tbody>
          <tr><td>Single broker, memory</td><td>1 &times; 8-vCPU <code class="nowrap">L8as_v4</code>, 48 shards, RF=1</td><td>In-memory write (no disk)</td><td class="num"><span class="nowrap">4.8 GB/s</span> <span class="nowrap">(1.2M msg/s)</span></td></tr>
          <tr><td>Single broker, durable</td><td>1 &times; 8-vCPU <code class="nowrap">L8as_v4</code>, NVMe <code class="nowrap">fio</code> 1.48 GB/s, RF=1</td><td><code class="nowrap">on_commit</code> <code class="nowrap">fsync</code> per ack</td><td class="num"><span class="nowrap">1.35 GB/s</span> (330k/s, 91% disk)</td></tr>
          <tr><td>3-broker cluster, RF=3</td><td>3 &times; 4-vCPU <code class="nowrap">L4as_v4</code> across 3 zones, NVMe <code class="nowrap">fio</code> 0.74 GB/s, 12 shards</td><td><code class="nowrap">Quorum</code>: 3 copies, majority <code class="nowrap">fsync</code></td><td class="num"><span class="nowrap">0.73 GB/s</span> (178k/s, 98% disk)</td></tr>
        </tbody>
      </table>
    </div>

Both durable runs sit right up against what the Azure `Standard_L8as_v4` and `Standard_L4as_v4` local NVMe drives write in `fio` with `fdatasync`. Each figure is the mean of two interleaved 90-second runs driven by 64 publishers across four `Standard_D4as_v5` load-generator VMs, keys spread across shards, lossless queue waiting enabled (`pub_ingress_wait`), 24 MiB UDP buffers, and a 3,872-byte MTU bound. Throughput counts **acknowledged message payload bytes** accepted by the brokers, without headers.

Three caveats keep those numbers honest:

- **These are project benchmarks, not independent verification.** Every script, VM size, and flag lives in [`scripts/perf/cloud/`](https://github.com/GetFelix/felix/blob/main/scripts/perf/cloud/README.md) so anyone can rerun them, but we ran them ourselves.
- **Ingestion throughput is not end-to-end subscriber delivery.** No subscribers were attached in the ingestion matrix above. End-to-end fanout delivery, 256 B message rates, larger 16-vCPU cluster runs, and unloaded latencies (around 0.35 ms p50 on one broker with `on_commit` `fsync`, and 1.03 ms p50 across three zones at RF=3) are documented on the [full performance page](/performance.html), in the [v0.8.0 release notes](https://github.com/GetFelix/felix/blob/main/docs/releases/v0.8.0.md#performance), and in the [`latency-demo` methodology guide](https://docs.getfelix.dev/features/benchmarks/).
- **Felix doesn't beat every broker on every workload.** Mature brokers outperform Felix on several shapes.

<aside class="callout" aria-label="Comparison and scaling notes">
      <p class="callout-t"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>Comparisons and known bottlenecks</p>
      <p>We haven't run controlled benchmarks against Kafka or Redpanda. On the same 8-vCPU VM against NATS 2.15.0 with TLS, Felix 0.8.0 had higher throughput in four batched JetStream cells (partly helped by deeper in-flight client batch windows on 256 B durable writes and higher CPU use on 256 B in-memory writes), while core NATS was 1.34 to 1.39&times; faster at fire-and-forget (v0.6.0) and NATS answered single in-flight publishes 13 to 80 &micro;s sooner at p50. Inside Felix, forwarding through a non-owning broker is 1.3 to 4.4&times; slower than using the shard-aware client, single-broker 256 B in-memory batching trails v0.6.2 by 17% (<a href="https://github.com/GetFelix/felix/issues/4111">#4111</a>), and idle Raft groups still burn heartbeat CPU (<a href="https://github.com/GetFelix/felix/issues/4065">#4065</a>).</p>
    </aside>

## What Felix is not {#what-felix-is-not}

Putting three workloads on one log has real costs. Felix is pre-1.0, and it isn't meant to replace every feature of Kafka, RabbitMQ, or Redis. The [capability status table](https://docs.getfelix.dev/getting-started/what-felix-is-for/) tracks what is **Shipped**, **Partial**, or **Planned**:

- **Not a drop-in for the Kafka ecosystem.** Each broker's optional TCP [Kafka listener](https://docs.getfelix.dev/features/kafka/) (**Shipped**) works for Kafka producers (including idempotent ones) and consumers that assign their own partitions (`kcat`, `librdkafka`; Java is untested). Felix deliberately refuses consumer groups and transactions rather than rebuilding Kafka's rebalance coordinator, so Kafka Connect, Kafka Streams, ksqlDB, Debezium, and MirrorMaker won't run.
- **Not an AMQP routing broker.** Felix has none of RabbitMQ's exchanges, topic bindings, per-message TTLs, or priority queues. Consumer-group work queues (**Partial**) support polling, acks, visibility-timeout redelivery, and replicated dead letters, but each group is tied to a single shard today; balancing workers across shards is up to your app.
- **Not a Redis data-structure server.** The log-backed cache (**Partial**) handles key-value reads and writes, TTL expiry, compare-and-set, gap-free keyed watches, and at-least-once counters. There are no lists, sets, sorted sets, hashes, or Lua scripts. Each shard also holds its full key-to-offset index in memory with no cap ([#1073](https://github.com/GetFelix/felix/issues/1073)), and per-shard Raft cache state must fit under a 1 GiB snapshot limit.
- **No cross-shard transactions or stream processing.** There are no stream joins, windowing, distributed transactions, or end-to-end exactly-once guarantees (producers can be idempotent across failovers; consumers still need to deduplicate redeliveries). Single-shard atomic commits are **Partial**, with the retry and retention limits described above.
- **Pre-1.0 maturity and roadmap gaps.** Nobody runs Felix in production today, and minor releases can break storage and wire formats (0.8 requires starting on empty data directories rather than upgrading in place from 0.7). Multi-node clustering and metadata Raft are **Partial** because automated fault injection runs on a single machine, and audit logging (**Partial**) covers control-plane changes only. Tiered storage is **Planned** (0.8 refuses `FELIX_DURABLE_OFFLOAD_DIR`, bounding retention to local disks), as are load-aware shard placement and workload-isolating node pools (**Planned**). Cross-region bridges aren't built yet, and encryption at rest plus the Go client target 0.9.

## Questioning the default {#conclusion}

I built Felix because I was tired of deploying another distributed system every time an application needed another way to handle data.

I don't believe one system is always better than three specialized ones. If you already run Kafka, Redis, or RabbitMQ smoothly in production, or your workload genuinely depends on Kafka Connect, AMQP routing topologies, or Redis data structures, replacing working infrastructure just to have fewer boxes on a diagram doesn't make sense.

But I do think it's worth questioning why three separate infrastructure stacks have become the default starting point for one backend application. Felix is my attempt to explore that question in code.

Felix is open source (AGPL-3.0 for the broker, control plane, and server tooling; Apache-2.0 for the wire protocol and client SDKs). If you're interested in distributed systems or Rust, take a look at [Why Felix?](https://docs.getfelix.dev/getting-started/why-felix/), check the [capability status table](https://docs.getfelix.dev/getting-started/what-felix-is-for/), browse the [documentation](https://docs.getfelix.dev/), or grab the code on [GitHub](https://github.com/GetFelix/felix). I'd love for you to try it, challenge the design, and tell me where it breaks.
