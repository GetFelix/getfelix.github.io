# Summary

<!--
The book has ten parts. Each part is a numbered entry with a short landing
page (partN/index.md), and its chapters are nested under it, so they are
numbered 2.1, 2.2 and so on.

A page stays a draft entry, "[Title]()", until it is signed off; it then shows
greyed out in the sidebar and is not built. To publish a signed-off chapter,
give its entry the file path, e.g. "[Fanout](part2/fanout.md)". Publish a
part's landing page with its first chapter.
-->

[Introduction](introduction.md)

- [The model](part1/index.md)
    - [What Felix is for](part1/what-felix-is-for.md)
    - [The kind of system Felix is](part1/distributed-systems-primer.md)
    - [Keys and shards](part1/keys-and-shards.md)
    - [One kind of log, many semantics](part1/one-log.md)
    - [A map of the code](part1/code-map.md)

- [The life of a record](part2/index.md)
    - [A publish arrives](part2/a-publish-arrives.md)
    - [Claiming a place in line](part2/claiming-a-place-in-line.md)
    - [Making it durable](part2/making-it-durable.md)
    - [Fanout](part2/fanout.md)
    - [Subscribing](part2/subscribing.md)
    - [Tasks, threads and blocking](part2/tasks-threads-and-blocking.md)
    - [The whole path](part2/the-whole-path.md)

- [The storage engine](part3/index.md)
    - [Segments and the byte format](part3/segments-and-the-byte-format.md)
    - [Recovery](part3/recovery.md)
    - [Indexes and the read path](part3/indexes-and-the-read-path.md)
    - [Retention and trimming](part3/retention-and-trimming.md)
    - [When a flush fails](part3/when-a-flush-fails.md)

- [The wire](part4/index.md)
    - [Frames and flags](part4/frames-and-flags.md)
    - [Event and ack frames](part4/event-and-ack-frames.md)
    - [Negotiation, not versions](part4/negotiation-not-versions.md)
    - [Brokers talking to brokers](part4/brokers-talking-to-brokers.md)
    - [Idempotent producers](part4/idempotent-producers.md)

- [Many brokers](part5/index.md)
    - [Why per-shard Raft](part5/why-per-shard-raft.md)
    - [The control plane](part5/the-control-plane.md)
    - [A Raft group on the segment store](part5/a-raft-group-on-the-segment-store.md)
    - [Terms, leases and fences](part5/terms-leases-and-fences.md)
    - [Reading safely](part5/reading-safely.md)
    - [Snapshots and catching up](part5/snapshots-and-catching-up.md)
    - [Storage and copy identity](part5/storage-and-copy-identity.md)
    - [Re-forming a group](part5/re-forming-a-group.md)
    - [Leadership, membership and moves](part5/leadership-membership-and-moves.md)
    - [Thousands of groups per broker](part5/thousands-of-groups.md)

- [Projections](part6/index.md)
    - [Caches](part6/caches.md)
    - [Cache watches](part6/cache-watches.md)
    - [Counters](part6/counters.md)
    - [Queues: claims and the cursor](part6/queues.md)
    - [Dead letters and redrive](part6/dead-letters.md)
    - [Atomic commits and keyed state](part6/atomic-commits-and-keyed-state.md)
    - [Kafka over the same log](part6/kafka.md)
    - [MQTT over the same log](part6/mqtt.md)

- [Clients](part7/index.md)
    - [A connection](part7/a-connection.md)
    - [The cluster client](part7/the-cluster-client.md)
    - [Publishing from a client](part7/publishing-from-a-client.md)
    - [Unknown outcomes and retries](part7/unknown-outcomes.md)
    - [Subscribing across brokers](part7/subscribing-across-brokers.md)
    - [Slow consumers](part7/slow-consumers.md)
    - [Working a queue](part7/working-a-queue.md)
    - [Caches and watches from a client](part7/cache-and-watches.md)
    - [Staying authenticated](part7/staying-authenticated.md)
    - [One implementation, several bindings](part7/bindings.md)

- [Security](part8/index.md)
    - [Tokens and RBAC](part8/tokens-and-rbac.md)
    - [Tenant isolation](part8/tenant-isolation.md)
    - [Trust inside the cluster](part8/trust-inside-the-cluster.md)
    - [Encryption and keys](part8/encryption-and-keys.md)
    - [Trusting a release](part8/trusting-a-release.md)

- [How Felix knows it works](part9/index.md)
    - [Deterministic simulation](part9/deterministic-simulation.md)
    - [History checking and the cluster harness](part9/history-checking.md)
    - [Fault injection](part9/fault-injection.md)
    - [TLA+ models](part9/tla-models.md)
    - [Fuzzing and conformance](part9/fuzzing-and-conformance.md)
    - [Measuring performance honestly](part9/measuring-performance.md)

- [Running it](part10/index.md)
    - [Configuration, startup and shutdown](part10/configuration-and-lifecycle.md)
    - [Observability](part10/observability.md)
    - [Diagnosing and inspecting](part10/diagnosing.md)
    - [Upgrades and fleet features](part10/upgrades.md)
    - [Scaling and moving shards](part10/scaling-and-moving-shards.md)
    - [Backup, restore and disaster recovery](part10/backup-and-restore.md)
    - [Sizing and capacity](part10/sizing.md)

- [Appendices](appendices/index.md)
    - [A. Tests the book cites](appendices/tests.md)
    - [B. Source files the book quotes](appendices/source-files.md)
    - [C. Glossary](appendices/glossary.md)
    - [D. Settings](appendices/settings.md)
    - [E. Metrics](appendices/metrics.md)
    - [F. Error codes](appendices/error-codes.md)
    - [G. Files on disk](appendices/files-on-disk.md)
    - [H. Production checklist](appendices/production-checklist.md)
    - [I. Listings and figures](appendices/listings-and-figures.md)
    - [J. felixctl commands](appendices/felixctl-commands.md)
    - [K. Labs](appendices/labs.md)

[Epilogue: The design rules](closing/design-rules.md)
