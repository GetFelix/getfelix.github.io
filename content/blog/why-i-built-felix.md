+++
title = "Why I Built Felix: One Distributed System Instead of Three"
description = "Streams, work queues, and key-value caches have different read semantics, but they can all be built as projections over one replicated append-only log."
date = 2026-12-30
slug = "why-i-built-felix"
path = "blog/why-i-built-felix.html"

[taxonomies]
topics = ["architecture", "replication", "performance"]

[extra]
read_minutes = 9
card = "cards/why-i-built-felix.svg"
+++

Felix started with an ordinary backend stack that grew one reasonable decision at a time.

I was building applications that needed asynchronous work distribution, so I deployed RabbitMQ. Later, those applications needed caching, so I deployed Redis. Eventually, I needed durable event streaming and replay, so I deployed Redpanda.

Each system was excellent at its job. None of them failed me on its own terms. Yet one application now depended on operating three distributed systems:

- Three deployment lifecycles and upgrade paths.
- Three configuration models.
- Three monitoring surfaces.
- Three security and credential models.
- Three sets of replication rules and failure scenarios.
- Three systems to upgrade, troubleshoot, and maintain.

Application code was also left coordinating state across the seams. When one domain change had to append an event and update a cached view, my service made two writes to two systems. If the second write failed, the stream and the cache quietly disagreed, and neither platform could tell because only my glue code knew the writes belonged together.

My frustration was not that RabbitMQ, Redis, or Redpanda were bad. It was that I needed all three to build one application. That experience motivated me to create [Felix](https://github.com/GetFelix/felix).

## Why do queues, streams, and caches need to be three separate distributed systems? {#the-central-question}

Once you look past wire protocols, those three primitives sit closer together at the storage layer than they appear at the API layer:

- **Streams** represent ordered, immutable records with independent consumer positions.
- **Queues** represent records distributed among workers with shared progress, claims, and acknowledgments.
- **Caches** represent the latest value associated with a key.

These are distinct read and delivery semantics, yet all three can be built as **projections over a single append-only log**.

<figure class="fig ck">
      <div class="stage glow"><svg class="ck-svg" viewBox="0 0 560 340" role="img" aria-labelledby="wf1-t"><title id="wf1-t">Left, labelled three platforms: an app wired to RabbitMQ for work queues, Redis showing state paid, and Redpanda showing event refunded, with broken app glue between Redis and Redpanda and a caption reading 3 configs, 3 auths, 3 failure modes. Right, labelled one append-only log: records 0 through 6 in one row with the Felix cat above them, and three markers pointing into the same log: cache[key] at record 5, queue at record 3, and stream at record 6.</title><g font-size="18.5"><path class="ground" d="M6 330H554"/><path class="lnm dash" d="M276 20V318"/><text x="138" y="30" class="cap" text-anchor="middle" font-size="14">THREE PLATFORMS</text><text x="418" y="30" class="cap" text-anchor="middle" font-size="14">ONE APPEND-ONLY LOG</text><g class="rough"><rect class="box" x="12" y="142" width="64" height="52" rx="8"/></g><text x="44" y="174" text-anchor="middle" font-size="16">app</text><g class="rough"><rect class="metal" x="124" y="50" width="142" height="54" rx="8"/></g><text x="195" y="75" text-anchor="middle" font-size="15">RabbitMQ</text><text x="195" y="95" class="mono m" text-anchor="middle" font-size="11">work queues</text><g class="rough"><rect class="metal" x="124" y="142" width="142" height="54" rx="8"/></g><text x="195" y="167" text-anchor="middle" font-size="15">Redis</text><text x="195" y="187" class="mono bad" text-anchor="middle" font-size="11">state: paid</text><g class="rough"><rect class="metal" x="124" y="234" width="142" height="54" rx="8"/></g><text x="195" y="259" text-anchor="middle" font-size="15">Redpanda</text><text x="195" y="279" class="mono bad" text-anchor="middle" font-size="11">event: refunded</text><path class="ln" d="M76 160C100 150 100 77 124 77M76 169H124M76 178C100 188 100 261 124 261"/><path class="lnb dash" d="M195 198V232"/><path class="lnb" d="M189 209l12 12M201 209l-12 12"/><text x="26" y="238" class="hand bad" text-anchor="start" font-size="18">app glue</text><text x="138" y="312" class="m" text-anchor="middle" font-size="13">3 configs, 3 auths, 3 failure modes</text><g class="chw"><rect x="296" y="196" width="30" height="34" rx="4"/><text x="311.0" y="218.0" text-anchor="middle" font-size="14" class="mono">0</text></g><g class="chw"><rect x="330" y="196" width="30" height="34" rx="4"/><text x="345.0" y="218.0" text-anchor="middle" font-size="14" class="mono">1</text></g><g class="chw"><rect x="364" y="196" width="30" height="34" rx="4"/><text x="379.0" y="218.0" text-anchor="middle" font-size="14" class="mono">2</text></g><g class="chw"><rect x="398" y="196" width="30" height="34" rx="4"/><text x="413.0" y="218.0" text-anchor="middle" font-size="14" class="mono">3</text></g><g class="chw"><rect x="432" y="196" width="30" height="34" rx="4"/><text x="447.0" y="218.0" text-anchor="middle" font-size="14" class="mono">4</text></g><g class="chw"><rect x="466" y="196" width="30" height="34" rx="4"/><text x="481.0" y="218.0" text-anchor="middle" font-size="14" class="mono">5</text></g><g class="chw"><rect x="500" y="196" width="30" height="34" rx="4"/><text x="515.0" y="218.0" text-anchor="middle" font-size="14" class="mono">6</text></g><path class="lna" d="M515 262V240M509 248l6-8 6 8"/><text x="515" y="280" class="a" text-anchor="middle" font-size="14">stream</text><path class="lnm" d="M413 262V240M407 248l6-8 6 8"/><text x="413" y="280" class="m" text-anchor="middle" font-size="14">queue</text><path class="ln" d="M481 160V188M475 180l6 8 6-8"/><text x="485" y="152" class="mono" text-anchor="middle" font-size="13">cache[key]</text><text x="418" y="312" class="m" text-anchor="middle" font-size="14">three projections, one log</text><g class="rough"><g transform="translate(300 70) scale(0.62)"><path class="tl-e" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="tl" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="cf" d="M30 80C14 108 11 160 20 188L86 188C96 160 94 110 72 80Z"/><path class="cw" d="M38 90C33 120 37 150 50 168C63 150 67 120 62 90C56 97 44 97 38 90Z"/><ellipse class="cf" cx="38" cy="187" rx="12" ry="6"/><ellipse class="cf" cx="64" cy="187" rx="12" ry="6"/><g transform="translate(0 -2)"><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="hap" d="M31 47Q38 39 45 47M55 47Q62 39 69 47"/><path class="mo" d="M42 70Q50 79 58 70"/><path d="M33 83Q50 91 67 83" fill="none" stroke="var(--accent)" stroke-width="5" stroke-linecap="round"/></g></g></g></g></svg></div>
      <figcaption><b>Figure 1</b>Three separate systems rely on application glue to agree. On an append-only log, streams, queues, and caches are different pointers over the same mechanism.</figcaption>
    </figure>

On a shard log where records are never rewritten in place, a stream subscriber is a client-held offset advancing over every record. A queue is a consumer group sharing a durable committed cursor and dead-letter record, issuing claims under a visibility timeout and advancing across contiguous acknowledgments. A cache is an in-memory key-to-offset index rebuilt from the log: puts and deletes append records, reads follow a key's latest offset, and background compaction copies live entries to the tail without rewinding offsets before removing sealed segments. Counters fold signed deltas the same way.

No reading disturbs another: acknowledging work never moves a subscriber's offset, and updating a key appends rather than overwrites. [`docs/projections.md`](https://github.com/GetFelix/felix/blob/main/docs/projections.md) pairs each projection with the integration tests enforcing it.

## Introducing Felix, and where its guarantees stop {#introducing-felix}

Felix is a QUIC-native distributed data platform in Rust providing streams, work queues, distributed caching, and counters over one log engine.

A cluster runs two binaries: **brokers** (`felix-broker-service`), which store and replicate shard logs, check permissions, and serve QUIC clients; and a **control plane** (`felix-controlplane-service`), which serves metadata and shard placement over REST, backed by memory or an embedded Raft group (three or more instances, no external database). Since 0.8, each durable shard is its own Raft group (`openraft`), while ephemeral streams run as single-voter memory groups on their assigned owner.

Sharing one log engine gives every primitive the same machinery:

- **Storage and recovery.** Streams, caches, counters, and metadata share `felix-storage`. Indexes are derived and rebuilt if missing; recovery truncates torn tails at end-of-file and halts startup on interior checksum corruption rather than silently losing acknowledged data.
- **Replication.** Cache and stream shards share Raft leader election, online joint-consensus rebalancing, zone-aware placement, and replica restoration.
- **Security, protocol, and metrics.** Operations are scoped to `(tenant, namespace)` and authorized at the broker via OIDC-exchanged JWTs down to a key prefix, with broker mTLS, one capability-negotiated wire protocol (`felix-wire`) over QUIC, and Prometheus metrics.

One engine does **not** make cross-resource calls transactional. Ordering and Raft consensus hold **per shard**; separate shards are independent logs. Within one durable stream shard, an [atomic commit](https://docs.getfelix.dev/features/atomic-commits/) (`commit` or conditional `commit_if`) routes by `entity_key` and writes one event (`publish` or `enqueue`) plus keyed state updates (`put` or `delete`) as **one indivisible record**, observed together at the same offset by subscribers, consumer groups, and `state_get` calls across failovers. Commits cannot span shards, streams, or standalone caches (`CommitError::NotOnOwningShard`); a `cache_put` beside a `publish` remains two writes, and cross-log transactions are a non-goal.

Consistency and durability are orthogonal: `Quorum` (the 0.8 durable default) waits for a Raft majority and serves linearizable reads via clock-free read-index rounds, whereas `Leader` acknowledges from the leased leader alone with a failover loss window. `FsyncMode` chooses `Periodic` (250 ms default flush; survives process crashes via OS page cache), `OnCommit` (group-committed `fsync` before ack), or `None`.

## Why Rust and QUIC? {#why-rust-and-quic}

Rust and QUIC are engineering choices, not the product pitch, and neither guarantees speed automatically. Both address tail-latency and isolation problems in a high-fanout data plane.

Rust gives memory safety without garbage-collection pauses alongside explicit byte accounting. Symmetric byte semaphores (`PublishAdmission`) bound in-flight memory on client and broker, and fanout wraps each batch in a shared `DeliveryEnvelope` encoded once whether ten or five hundred subscribers read it. Explicit concurrency lets Felix run Raft shard state machines on dedicated group threads (turning cross-thread wakeups into local queue pushes, cutting per-message Raft CPU 12 to 33%), offer opt-in core-pinned runtimes (`core_shards`), and share one Rust `felix-client` core across Python, TypeScript, C, C#, and upcoming 0.9 Go bindings.

Clients speak QUIC (`quinn` in `felix-transport`) to brokers; the optional Kafka listener and control-plane REST API use TCP. Built-in TLS 1.3 prevents plaintext misconfiguration, and independent streams avoid TCP socket-wide head-of-line blocking on packet loss.

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 560 250" role="img" aria-labelledby="wf2-t"><title id="wf2-t">One QUIC + TLS 1.3 connection between a client on the left and a broker on the right, carrying four independent streams: a bidirectional control stream for auth, publish, subscribe, and acks; pooled bidirectional cache streams multiplexing request_id gets and puts; unidirectional sub stream 1 flowing cleanly from broker to client; and unidirectional sub stream 2 marked flow-controlled without blocking stream 1.</title><g font-size="17"><rect class="panel" x="108" y="18" width="344" height="214" rx="12"/><text x="280" y="40" class="cap" text-anchor="middle" font-size="12">ONE QUIC CONNECTION (TLS 1.3 ALWAYS ON)</text><g class="rough"><rect class="box" x="14" y="86" width="80" height="78" rx="8"/></g><text x="54" y="130" text-anchor="middle" font-size="16">client</text><g class="rough"><rect class="box" x="466" y="86" width="80" height="78" rx="8"/></g><text x="506" y="130" text-anchor="middle" font-size="16">broker</text><path class="ln" d="M124 72H436M132 66l-8 6 8 6M428 66l8 6-8 6"/><text x="280" y="64" class="mono" text-anchor="middle" font-size="12">bidi control: auth, publish, sub, acks</text><path class="ln" d="M124 116H436M132 110l-8 6 8 6M428 110l8 6-8 6"/><text x="280" y="108" class="mono" text-anchor="middle" font-size="12">bidi cache pool: request_id get / put</text><path class="lna" d="M436 160H124M132 154l-8 6 8 6"/><text x="280" y="152" class="mono a" text-anchor="middle" font-size="12">uni sub 1: event batches (healthy)</text><path class="lnb dash" d="M436 204H170"/><g class="badp"><rect x="122" y="191" width="46" height="24" rx="4"/><text x="145" y="207" class="mono" text-anchor="middle" font-size="11">full</text></g><text x="306" y="196" class="mono bad" text-anchor="middle" font-size="12">uni sub 2: own window, isolated</text></g></svg></div>
      <figcaption><b>Figure 2</b>How Felix maps traffic onto QUIC streams so a stalled subscription cannot block unrelated traffic on the connection.</figcaption>
    </figure>

[Felix separates QUIC streams](https://docs.getfelix.dev/features/quic-transport/) by role: one **bidirectional control stream** for auth, publishes, subscribes, and acks; pooled **bidirectional cache streams** multiplexing `request_id`-tagged calls without per-request stream setup; and one broker-opened **unidirectional stream per subscription** with its own QUIC flow-control window below Felix's bounded subscriber queue (`DropNew` default, or `Block`).

User-space QUIC took real tuning: dedicated single-threaded I/O runtimes (`io_runtime.rs`) removed a ~73 MB/s macOS loopback wakeup ceiling, aided by path-MTU bounds and QUIC ACK-frequency tuning (every 20 packets / 2 ms, ~+15% throughput). Client pools isolate traffic classes without multiplying throughput, and Felix does not yet use 0-RTT, datagrams, multipath, or connection migration.

## Measured performance {#performance}

Current **v0.8.0** benchmarks on [getfelix.dev/performance.html](/performance.html) (commit `f2802bdd1892`, reproducible via [`scripts/perf/cloud/`](https://github.com/GetFelix/felix/blob/main/scripts/perf/cloud/README.md)) run on Azure over QUIC + TLS 1.3 with 64 publishers across four `Standard_D4as_v5` (4 vCPU, 16 GiB) generators, 64 requests in flight per publisher for 90 seconds (two-trial means), keys spread across shards. Non-default settings: `on_commit` fsync before durable acks, in-memory ack-after-write, lossless `pub_ingress_wait`, 24 MiB UDP buffers, and MTU 3,872. Rates count acknowledged payload bytes:

<div class="table-wrap">
      <table class="perf">
        <thead>
          <tr><th scope="col">Hardware (v0.8.0)</th><th scope="col">Durability &amp; RF</th><th scope="col">Payload &amp; batch</th><th scope="col">Publish throughput</th></tr>
        </thead>
        <tbody>
          <tr><td>1 &times; 8-vCPU <code>L8as_v4</code> (48 shards)</td><td>In-memory, RF=1</td><td>4 KiB, b64</td><td class="num">4.8 GB/s (1.2M/s)</td></tr>
          <tr><td>1 &times; 8-vCPU <code>L8as_v4</code> (48 shards)</td><td>In-memory, RF=1</td><td>256 B, b64 / b1</td><td class="num">1.8 GB/s (7.2M/s) / 0.16 GB/s (609k/s)</td></tr>
          <tr><td>1 &times; 8-vCPU (NVMe <code>fio</code> 1.48 GB/s)</td><td>Durable <code>on_commit</code>, RF=1</td><td>4 KiB / 256 B, b64</td><td class="num">1.35 GB/s (91% disk) / 0.60 GB/s (2.4M/s)</td></tr>
          <tr><td>3 &times; 4-vCPU <code>L4as_v4</code>, 3 zones (12 shards)</td><td>In-memory, 1 copy</td><td>4 KiB / 256 B, b64</td><td class="num">5.2 GB/s / 2.2 GB/s (8.5M/s)</td></tr>
          <tr><td>3 &times; 4-vCPU, 3 zones (<code>fio</code> 0.74 GB/s)</td><td>Durable RF=3 <code>Quorum</code> fsync</td><td>4 KiB / 256 B, b64</td><td class="num">0.73 GB/s (98% disk) / 0.68 GB/s (2.6M/s)</td></tr>
          <tr><td>3 &times; 16-vCPU, 1 zone (<code>fio</code> 2.97 GB/s)</td><td>Durable RF=3 <code>Quorum</code> fsync</td><td>4 KiB / 256 B, b64</td><td class="num">2.10 GB/s (512k/s) / 1.78 GB/s (6.9M/s)</td></tr>
        </tbody>
      </table>
    </div>

Saturated latency reflects Little's-law queueing (`bytes_in_flight / throughput`). Unloaded (one 256 B publish in flight, `on_commit` fsync), v0.8.0 publish-to-ack latency measured **0.35 / 0.42 ms** (p50/p99) on one 8-vCPU broker (matching [v0.6.0's](https://docs.getfelix.dev/features/v060-performance/#unloaded-latency) three-trial 312 / 393 / 437 &micro;s p50/p99/p999 `on_commit`, 180 / 220 / 246 &micro;s periodic, and 163 / 202 / 237 &micro;s in-memory medians) and **1.03 / 1.15 ms** across three zones with RF=3 majority `fsync`. On three 16-vCPU `Standard_D16ls_v6` VMs (RF=3 `Quorum`, 1 KiB, 250 ms periodic sync), 32-in-flight batch-1 acks ran at **0.60 / 0.81 ms**, and steady 100k msg/s (batch 64) hit **2.0 ms p99**.

Key qualifications:

- **Publish vs. delivery.** The table measures publish rates without subscribers. End-to-end delivery on the 3 &times; 16-vCPU RF=3 cluster (10k msg/s, 1 KiB, fanout 4, 24 rounds in the [v0.8.0 notes](https://github.com/GetFelix/felix/blob/main/docs/releases/v0.8.0.md#performance)) measured **981 &micro;s p50 / 1.62 ms p99** (one outlier in [#4089](https://github.com/GetFelix/felix/issues/4089)). `latency-demo` ([methodology](https://docs.getfelix.dev/features/benchmarks/)) measures lossless delivery past the 64 MiB QUIC send window for loopback regression gating, not cluster sizing.
- **Comparisons.** No controlled Kafka or Redpanda benchmarks exist. Against NATS 2.15.0 on the same 8-vCPU VM (TLS, 48 streams/shards), Felix 0.8.0 led four batched JetStream cells (1,346 vs. 433 MB/s durable 4 KiB; 4,835 vs. 1,195 MB/s in-memory 4 KiB), though client window depth explains part of the durable 256 B ratio (16 batches on the wire vs. 1 in `nats bench`) and Felix used 94% CPU vs. NATS's 41% on in-memory 256 B. Core NATS was **1.34 to 1.39&times; faster** in v0.6.0 fire-and-forget runs, and NATS answered lone publishes **13 to 80 &micro;s sooner at p50**.
- **Limits.** The 16-vCPU 4 KiB RF=3 run hit Azure NIC caps; non-owner forwarding is 1.3 to 4.4&times; slower than the shard-aware client; single-broker batched 256 B in-memory trails v0.6.2 by 17% ([#4111](https://github.com/GetFelix/felix/issues/4111)); and idle Raft groups cost heartbeat CPU ([#4065](https://github.com/GetFelix/felix/issues/4065)).

## What Felix is not {#what-felix-is-not}

Felix is pre-1.0 and does not replace every feature of Kafka, RabbitMQ, or Redis. The [capability status table](https://docs.getfelix.dev/getting-started/what-felix-is-for/) marks shipped, partial, and target items:

- **Kafka ecosystem.** The shipped TCP [Kafka listener](https://docs.getfelix.dev/features/kafka/) serves producers (including idempotent) and manual-partition consumers (`kcat`, `librdkafka`; Java untested), but deliberately refuses consumer groups and transactions, ruling out Connect, Streams, ksqlDB, Debezium, and MirrorMaker. Tiered storage is unimplemented (Target; 0.8 refuses `FELIX_DURABLE_OFFLOAD_DIR`), bounding retention to local disks.
- **RabbitMQ routing.** There is no AMQP, exchanges, bindings, per-message TTL, or priority queueing. Consumer groups (Partial) poll one shard with acks, visibility timeouts, and dead letters.
- **Redis data structures.** The log-backed cache (Partial) offers key-value ops, TTL, compare-and-set, keyed watches, and at-least-once counters, without lists, sets, sorted sets, hashes, or Lua. Its key index sits wholly in memory ([#1073](https://github.com/GetFelix/felix/issues/1073)) under a 1 GiB per-shard Raft snapshot cap.
- **Stream processing and transactions.** There are no joins, windowing, cross-shard transactions, or end-to-end exactly-once guarantees. Single-shard `commit` is Partial (non-idempotent on retry, shard-offset-checked, and prevents retention cleanup under [#4157](https://github.com/GetFelix/felix/issues/4157)).
- **Production maturity.** Nobody runs Felix in production today. Minor releases can break formats (0.8 cannot upgrade in place from 0.7), fault injection is single-host (Partial), load-aware placement and node pools are unimplemented Targets, audit logs cover control-plane edits only, cross-region bridges are unbuilt, and encryption at rest plus the Go client target 0.9.

## The bigger idea {#the-bigger-idea}

The goal of Felix is not to prove that one system is always better than three specialized ones. If you already run Kafka, Redis, or RabbitMQ well in production, or need their specialized ecosystems, replacing working infrastructure to lower system count rarely pays off.

The question is whether new applications that need event streams, work queues, and cached state with live watches should automatically inherit the operational burden of three distributed platforms and the glue code between them. Felix is my attempt to offer another option, prioritizing architectural coherence and operational simplicity over feature count.

## Explore, break, and challenge it {#call-to-action}

Felix is open source (AGPL-3.0 for server binaries and tooling; Apache-2.0 for the wire protocol and client SDKs), and critical feedback from distributed systems engineers and Rust developers is welcome:

- Read [Why Felix?](https://docs.getfelix.dev/getting-started/why-felix/), the [documentation](https://docs.getfelix.dev/), and the [capability status table](https://docs.getfelix.dev/getting-started/what-felix-is-for/).
- Run the Docker Compose quickstart, laptop failover demo, or `latency-demo` benchmarks.
- Review the Rust codebase and TLA+ specs, report bugs, challenge the design, or contribute on [GitHub](https://github.com/GetFelix/felix).
