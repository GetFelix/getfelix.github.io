# Glossary

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 5 lines here rest on the mechanism it replaces. Also felix #3387 (storage reads only the version 9 formats; a segment of versions 2 to 8 is refused at open): about 1 lines here rest on older versions being read. Also felix #3362 (a 0.8 baseline feature set; its remaining work removes the broker's JSON publish path): about 1 lines here rest on brokers accepting JSON publishes. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 3 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

This glossary defines the terms the book uses, each with a link to the chapter that explains it best.

<div class="coming-change">

**Changing before 0.8.0:** this glossary describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will read only version 9 segments, and will refuse an older one when it opens it ([#3387](https://github.com/GetFelix/felix/issues/3387)). Felix 0.8.0 is set to remove the broker's JSON publish path, as part of making a baseline set of features mandatory ([#3362](https://github.com/GetFelix/felix/issues/3362)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The entries that rest on today's behaviour will be rewritten when that lands.

</div>



### ABI

Application binary interface: how a compiled function is called, how its arguments are laid out, and who frees what.
`felix-capi` exports the Rust client through C's ABI.
See [One implementation, several bindings](../part7/bindings.md).

### Ack lost

The client's error, `AckLost`, for a commit or a conditional publish that was sent and never answered.
A cache write or a group call whose answer is lost gets a plain error instead.
The outcome is unknown, as it is for the `outcome_unknown` retry class.
See [Unknown outcomes and retries](../part7/unknown-outcomes.md).

### Ack mode

Whether a publish call waits for the broker's answer: `None`, or `PerMessage` and `PerBatch`.
See [Publishing from a client](../part7/publishing-from-a-client.md).

### Active segment

The newest segment of a shard's log, and the only one that is written.
Startup scans it in full, because it is the only segment that can have a torn tail.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Add

A cache shard's log entry that changes a counter by a signed delta.
Its answer is the sum after it.
See [Counters](../part6/counters.md).

### ALPN

The part of a TLS handshake where the two ends name the protocol they will speak.
Felix's client protocol is `felix/1`, and a broker can be set to require it.
See [A connection](../part7/a-connection.md).

### Answer task

The task spawned for each Raft proposal.
It waits for the commit and the turn, answers the batch's publishers, and usually runs the release.
See [Tasks, threads and blocking](../part2/tasks-threads-and-blocking.md).

### Applied edge

One past the last entry a member has applied.
A cache watch joins there.
See [Cache watches](../part6/cache-watches.md).

### Atomic commit

A write of an event and the stream shard's own keyed state as one record, so no reader sees half of it.
It spans one shard, and a cache put cannot be part of it.
See [Atomic commits and keyed state](../part6/atomic-commits-and-keyed-state.md).

### Attempt bound

The most times a consumer group hands a record out before it gives up on it, `FELIX_GROUP_MAX_ATTEMPTS`, 5 by default.
See [Dead letters and redrive](../part6/dead-letters.md).

### Backup point

A file from `felixctl backup-point` that records, for each shard, an offset its leader had committed and the term of the entry below it.
A restore cuts each leader's copied directory back to this offset.
See [Backup, restore and disaster recovery](../part10/backup-and-restore.md).

### Base

The log a re-formed epoch starts from: the longest prefix some surviving copy can vouch for as committed.
The copies that hold it are the new epoch's voters.
See [Re-forming a group](../part5/re-forming-a-group.md).

### Base offset

The offset of a segment's first record, stored as `base_offset` in the segment header.
It lets a copy's log begin at any offset, because the file name does not carry it.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Baseline

The flag and feature bits every 0.8 client must offer and every 0.8 broker must advertise when a stream authenticates.
A peer that offers less is refused with `below_baseline`. The set is frozen, so a bit added later never joins it.
See [Negotiation, not versions](../part4/negotiation-not-versions.md).

### Batch in doubt

An idempotent producer's batch that failed with no definite answer.
The producer keeps it and its sequence, and only that batch may be sent under that sequence.
See [Unknown outcomes and retries](../part7/unknown-outcomes.md).

### Binary batch

A frame body that carries many records in a compact layout, marked by `FLAG_BINARY_PUBLISH_BATCH`.
It is the data path, and every Felix client sends its ordinary publishes this way.
See [A publish arrives](../part2/a-publish-arrives.md).

### Binding

A thin layer that lets one language call code written in another.
Felix's Python, Node.js, C and C# clients are bindings over the Rust client.
See [One implementation, several bindings](../part7/bindings.md).

### Boot id

A random id the kernel gives each boot of a machine.
It tells a process crash, which keeps the page cache, from a machine crash, which does not.
See [Storage and copy identity](../part5/storage-and-copy-identity.md).

### Broker

The process that holds the data.
It keeps copies of some shards on disk, fans records out to its subscribers, and replicates the shards it leads.
Clients talk to brokers over QUIC.
See [What Felix is for](../part1/what-felix-is-for.md).

### Cache

A key-value store folded from a cache shard's own log of puts and deletes.
Every member of the shard's Raft group applies the log in order and keeps each key's latest value in memory, so a read returns the newest write.
See [Caches](../part6/caches.md).

### Capability

A bit a broker states in its `Hello` for something it can do beyond the base internal protocol.
A message that needs one goes only to a peer that offered it.
See [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md).

### Cardinality

The number of series a metric has, one for each distinct set of label values.
Felix caps its one unbounded label, `tenant`, at `FELIX_TENANT_METRICS_MAX` tenants per broker.
See [Observability](../part10/observability.md).

### Catalog

The control plane's tenants, streams and caches, as a broker holds them.
A durable broker accepts no client, and does not report ready, until its first catalog sync is applied.
See [Configuration, startup and shutdown](../part10/configuration-and-lifecycle.md).

### Change

What one applied entry did to one cache key: the new value, or a removal.
Its offset is the entry's index.
See [Cache watches](../part6/cache-watches.md).

### Checkpoint

A consumer's saved position: the last offset it handled, one per shard.
Resuming starts each shard at that offset plus one.
See [Subscribing across brokers](../part7/subscribing-across-brokers.md).

### Claim

A consumer group's hold on a record it handed to a worker.
No other worker gets the record while the claim stands, and it lapses after the visibility timeout.
See [Working a queue](../part7/working-a-queue.md).

### Cluster client

The client Felix provides in every language, built on the Rust `Client`.
It takes several seed brokers, sends each record to its shard's leader, and follows shards that move.
On a durable stream it resubscribes after a drop or a lost connection.
See [The cluster client](../part7/the-cluster-client.md).

### Cluster harness

The `felix-cluster` crate, which starts real broker processes and an in-process control plane on one machine for tests.
It runs a prebuilt `felix-broker` binary.
See [History checking and the cluster harness](../part9/history-checking.md).

### Commit hold

The place a stream's committed batches wait to be released, once each batch's turn has come.
A stream has one release running at a time. It takes the batches out in offset order, appends each to the replay ring, then fans it out.
See [Fanout](../part2/fanout.md).

### Committed

The state of a Raft entry that a majority of the voters hold in the leader's current term.
A committed entry is permanent, because any future leader must have it.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Conditional publish

A publish that names the offset it expects to take.
It is written there, or refused with the shard's next offset.
See [Unknown outcomes and retries](../part7/unknown-outcomes.md).

### Conditional write

A cache put or delete applied only if the key is absent, or still at a named version.
A refusal is an answer, and it carries the key's current version.
See [Caches and watches from a client](../part7/cache-and-watches.md).

### Conformance suite

A catalogue of behaviours every client must have, and a verifier that checks a client's test results against it.
A required scenario that was skipped counts as a failure.
See [One implementation, several bindings](../part7/bindings.md).

### Connection writer

The broker task that writes every subscription of one client connection.
It keeps a short queue of frames per subscription, and drops for a subscription whose queue is full.
See [Slow consumers](../part7/slow-consumers.md).

### Consistency

A stream's setting for how many copies hold a record before it is acknowledged.
It is either `Quorum` or `Leader`, and it combines with the broker's durability setting.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Consumer group

A group of workers that share one cursor over a stream shard's log.
A worker claims a record and acknowledges it, and a claim not answered in time lapses.
A record that keeps failing is moved aside as a dead letter.
See [Queues: claims and the cursor](../part6/queues.md).

### Control plane

The service that holds the cluster's metadata: tenants, streams, caches, brokers, and where each shard's copies live.
It decides placement and serves the metadata over REST.
It carries no payload data.
See [What Felix is for](../part1/what-felix-is-for.md).

### Control stream

The bidirectional QUIC stream a client sends its publishes on.
Most other requests travel on it too, such as authenticating, subscribing and cache requests.
See [A publish arrives](../part2/a-publish-arrives.md).

### Copy id

An id minted in a shard copy's own directory when its Raft member is first created there.
A Raft member is named by its broker id and its copy id together.
A copy with a fresh copy id has never voted, so it can never vote with an older copy's lost entries.
See [Storage and copy identity](../part5/storage-and-copy-identity.md).

### Copy root

The code that opens every Raft copy on a broker.
It judges each shard directory before its log is opened, and keeps its copy id or rotates it.
See [Storage and copy identity](../part5/storage-and-copy-identity.md).

### Corpus

The set of inputs a fuzzer keeps because each reached new code.
Felix's corpora are not in git; the nightly fuzz runs carry them from one run to the next in the GitHub Actions cache.
See [Fuzzing and conformance](../part9/fuzzing-and-conformance.md).

### Correlation id

The number at the start of every message between brokers, chosen by the requester and repeated in the answer.
It matches answers to requests on a connection that carries many at once.
See [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md).

### Counter

A running sum folded from a log of signed deltas.
A counter belongs to a cache, and its deltas are entries in that cache shard's log, but a counter and a cache key of the same name are separate things.
See [Counters](../part6/counters.md).

### Creation token

The term and index that name one incarnation of a consumer group.
A write decided before a seek or a delete of its group carries the old token, and is dropped when it is applied.
See [Dead letters and redrive](../part6/dead-letters.md).

### Cursor

A consumer group's position in a stream shard's log.
Every record below it is finished, and it moves only over a run of finished records with no gap.
See [Queues: claims and the cursor](../part6/queues.md).

### Cut batch

An idempotent batch whose leader stopped with only its first records replicated.
A resend to the next leader writes only the missing records.
See [Idempotent producers](../part4/idempotent-producers.md).

### Cutoff

The time a revocation records for one principal of a tenant.
A token of that principal issued at or before it is revoked, and the principal `*` stands for all of them.
See [Tokens and RBAC](../part8/tokens-and-rbac.md).

### Dead letter

An offset a consumer group gave up on after too many attempts.
The record stays in the log, and an operator can redrive it or discard it.
See [Working a queue](../part7/working-a-queue.md).

### Delivered throughput

The rate at which subscribers receive records, counted over every subscriber.
At a fanout of N it is about N times the publish throughput.
See [Measuring performance honestly](../part9/measuring-performance.md).

### Delivery envelope

The shared wrapper a committed batch is put in once, for every subscriber.
Each subscriber's queue gets a pointer to it, not a copy.
It encodes one frame per frame shape the first time it is asked, and keeps it.
See [Fanout](../part2/fanout.md).

### Delivery order

The order in which subscribers and the replay ring receive a shard's batches.
Felix's rule is that it always follows the order of offsets.
See [Claiming a place in line](../part2/claiming-a-place-in-line.md).

### Drain

Marking a broker so that placement moves its leaderships and copies elsewhere while it still serves.
See [Leadership, membership and moves](../part5/leadership-membership-and-moves.md).

### Dual write

Writing one change to two systems with two separate writes.
Either can fail after the other succeeded.
See [Atomic commits and keyed state](../part6/atomic-commits-and-keyed-state.md).

### Durability

Where a record is on each copy: in the kernel's page cache, or flushed to the device.
The broker's `FELIX_DURABLE_FSYNC_MODE` sets it to `none`, `periodic` or `on_commit`.
See [Making it durable](../part2/making-it-durable.md).

### Durable bound

The offset below which everything in a log is on the device.
A caller whose offset is already below it returns at once.
Callers that one flush covered see the bound move and return together.
See [Making it durable](../part2/making-it-durable.md).

### Durable mark

A small file, `durable.mark`, that records how far a shard's newest segment had been synced.
Bytes past it were never reported durable, so recovery may cut any damage there.
See [Recovery](../part3/recovery.md).

### Durable stream

A stream whose shards keep their logs on disk, so its records survive a broker restart.
Every delivered batch carries its offset, so a subscriber can see a drop and resume from the log.
See [Subscribing](../part2/subscribing.md).

### Egress budget

The bytes one connection's subscriptions may have built into frames and not yet written, 256 MiB by default.
Each subscription gets an equal share, and its feeder waits when that share is full.
See [Slow consumers](../part7/slow-consumers.md).

### Election timeout

The random 1 to 2 seconds a follower waits, after its promise to its leader runs out, before it stands for election.
See [Terms, leases and fences](../part5/terms-leases-and-fences.md).

### Entity key

The key an atomic commit or a state read carries to pick its shard, as a routing key does for a publish.
See [Atomic commits and keyed state](../part6/atomic-commits-and-keyed-state.md).

### Entry broker

The broker a client's request arrived at, when another broker leads the shard.
It forwards the request to the leader and relays the answer.
See [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md).

### Epoch gap

The offsets between the end of a re-formed group's base and the first index of its new epoch, where no record is ever written.
The first segment of the new epoch marks it in its header, and readers step over it.
See [Re-forming a group](../part5/re-forming-a-group.md).

### Error code

A stable name for what went wrong, such as `shard_unavailable`.
A client keeps a code it does not know, and acts on the retry class sent beside it.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Event batch

The binary frame that delivers records to a subscriber.
It holds a count and that many payloads, with one base offset for the whole batch.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Event router

The task on each client connection that accepts the broker's event streams and hands each to the subscription waiting for its id.
See [A connection](../part7/a-connection.md).

### Event stream

A one-way QUIC stream the broker opens for each subscription.
It starts with `event_stream_hello`, carries event batches, and may end with a JSON message saying why.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Executor

One of the publish scheduler's fixed set of tasks, 4 by default for the whole process, that run jobs off its lanes.
It holds a lane only for the ordered part of a job, such as a Raft proposal.
See [Tasks, threads and blocking](../part2/tasks-threads-and-blocking.md).

### Extension word

A 32-bit word of further layout bits at the start of a frame's body, present when `FLAG_EXTENDED` is set.
Record headers are the only extension at 0.8, and a broker reads the word only on a stream that agreed one.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Failure domain

A set of copies that could be lost together: a zone, or a single broker that registered none.
See [The control plane](../part5/the-control-plane.md).

### Fanout

Delivering one publish to many subscribers.
The work is shared by all the readers: the batch is stored once and encoded once.
See [Fanout](../part2/fanout.md).

### Fault injection

Making a fault happen on purpose in a test, through a seam in the broker's code or from outside it, as with a signal or a proxy.
Felix builds its in-process seams only into debug builds and builds with the `fault-injection` feature.
See [Fault injection](../part9/fault-injection.md).

### Feature bit

A bit a client or broker sets when a stream authenticates, saying that a request or a message exists.
It never appears on a frame, unlike a flag, which says how a frame's body is laid out.
See [Negotiation, not versions](../part4/negotiation-not-versions.md).

### Feeder

The task per subscription that drains its subscriber queue into frames.
It waits on its share of the connection's egress budget.
See [Tasks, threads and blocking](../part2/tasks-threads-and-blocking.md).

### Fencing

Making sure a leader that has been replaced cannot land its writes.
Raft refuses entries from an old term, and Felix closes a shard to writes once its member stops leading.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Finalize

To turn a fleet feature on for the whole cluster.
The control plane accepts it only once every live broker reports the feature, and it cannot be undone.
A fresh cluster finalizes some features by itself at its first broker registration.
See [The control plane](../part5/the-control-plane.md).

### Flags

The 16-bit word in a frame header that says how the body is laid out.
A broker refuses a frame with a flag it does not understand, because the body would be misread.
Segment headers have a flags field of their own, with one bit defined: `FOLLOWS_GAP`, on a segment that starts past the offsets a re-form skipped.
See [Frames and flags](../part4/frames-and-flags.md).

### Fleet feature

A change that alters what one broker expects of another, such as `jump_hash_routing` or `raft_written_commit`.
It cannot be turned on while any serving broker predates it.
Every 0.8 cluster starts new and finalizes its release's features by itself; a feature a later release adds waits for an operator to finalize it after the upgrade.
See [The control plane](../part5/the-control-plane.md).

### Floor

The offset below which a log refuses reads, set by the highest applied head trim.
On a Raft shard it applies once the trim entry is committed, so every member hides the same records.
See [Retention and trimming](../part3/retention-and-trimming.md).

### Flush queue

The appends of one Raft log that wait for an fsync, served by one task.
It waits once for the newest, and answers every one before it, in order.
See [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md).

### Fold

Working state out by applying a log's entries in order, from an empty start.
Members that fold the same entries hold the same state.
See [Caches](../part6/caches.md).

### Follower

A member of a shard's replica set that is not the leader.
It receives entries from the leader and reports what it has written.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Frame

One message on a Felix connection: a 12-byte header, then a body.
The header's length field says where the next frame starts.
See [Frames and flags](../part4/frames-and-flags.md).

### Frame header

The 12 bytes at the start of every frame.
They hold the magic `FLX1`, the frame format's version, the flags, and the length of the body.
See [Frames and flags](../part4/frames-and-flags.md).

### Frame shape

The set of fields a subscriber's event frames carry.
Every 0.8 client takes offsets and skips. Publisher, times and headers are optional, and a subscriber agrees to them when it authenticates.
Subscribers with the same shape share the same encoded bytes.
See [Fanout](../part2/fanout.md).

### Fuzz target

A function that takes arbitrary bytes, hands them to one decoder and asserts properties of the result.
libFuzzer changes its inputs to reach new code, and records any input that makes it panic.
See [Fuzzing and conformance](../part9/fuzzing-and-conformance.md).

### Gap

A turn taken by a batch the group gave up on, because the broker stopped leading before it committed.
Live subscribers see its offsets as a drop, and a reader resuming below it reads the log.
A record a subscriber's queue dropped is also called a gap.
Not to be confused with an [epoch gap](#epoch-gap) or a [heartbeat gap](#heartbeat-gap).
See [Claiming a place in line](../part2/claiming-a-place-in-line.md).

### Generation

The Raft term of the leader that wrote a record, plus one, stored in the record's header.
Zero means the writer is unknown.
It tells an old leader's writes from a newer one's.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Generation-start record

The blank entry a newly elected leader appends in its own term.
Once it commits, the leader knows it holds every committed record, and only then does Felix let it serve.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Golden vector

A frame or record written out byte by byte, by hand, which the encoder must reproduce exactly.
It pins a format, so a change to the bytes fails a test.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Grant

One `action:resource` string in a token's list of permissions.
A request is allowed when any grant matches it.
See [Tokens and RBAC](../part8/tokens-and-rbac.md).

### Group commit

Sharing one fsync among many appends.
One flush covers every append written before it, and every publisher waiting on it is answered together.
See [Making it durable](../part2/making-it-durable.md).

### Group entry

One change to a consumer group, written as an entry in its stream shard's own Raft log.
Every member folds it into the group table, and it takes an offset no reader receives.
See [Queues: claims and the cursor](../part6/queues.md).

### Group epoch

A count of how many times a shard's Raft group has been re-formed, from 0.
Every Raft message carries it, and a member takes a message only from its own epoch.
See [Re-forming a group](../part5/re-forming-a-group.md).

### Group table

A stream shard's consumer groups as every member has applied them: each group's cursor, claims, acknowledgements ahead of the cursor, and dead letters.
It is carried in the shard's snapshot.
See [Queues: claims and the cursor](../part6/queues.md).

### Group thread

A single-threaded runtime that runs a few Raft groups' tasks.
A broker has one per four cores, at most 8, and none on a machine with fewer than 8 cores.
See [Tasks, threads and blocking](../part2/tasks-threads-and-blocking.md).

### Hand-over

A leader giving its leadership to a caught-up voter.
The shard is closed for writes until the next term opens.
See [Leadership, membership and moves](../part5/leadership-membership-and-moves.md).

### Head trim

A record in the log that sets a floor, written by a client's `trim_before` or by a Raft leader enforcing retention.
It hides records; it does not delete them.
See [Retention and trimming](../part3/retention-and-trimming.md).

### Header checksum

A CRC-32 over the record header's bytes before it, stored as `header_crc`.
It is checked before any field is used, so a damaged length is never mistaken for an unfinished write.
The segment header has one of its own.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Heartbeat

A broker's report to the control plane, every 5 seconds, that it is running. A broker silent for 15 seconds is marked down.
Inside a Raft group, a heartbeat is the leader's message to its followers when it has no entries to send.
See [The control plane](../part5/the-control-plane.md).

### Heartbeat gap

The longest a Raft leader may stay silent, carried in a field named `gap` on every append and heartbeat it sends.
A follower waits by it before it calls the leader dead, so a leader can slow its idle heartbeats without being deposed.
See [Thousands of groups per broker](../part5/thousands-of-groups.md).

### High watermark

Kafka's name for the offset a consumer may read up to.
On Felix's Kafka listener it is the shard's read bound.
See [Kafka over the same log](../part6/kafka.md).

### History

The record of every client operation in a test run, with its start time, end time and outcome.
A checker compares it with the final state of the log.
See [History checking and the cluster harness](../part9/history-checking.md).

### Idempotent producer

A publisher that numbers its batches with a producer id and a sequence number.
The shard's leader recognises a re-sent batch and does not append it again, so a retry lands once.
See [Idempotent producers](../part4/idempotent-producers.md).

### Idempotent recovery

The property that a second open of a recovered log finds nothing left to repair.
It makes a crash during recovery safe, because the next open plans the same repair again.
See [Recovery](../part3/recovery.md).

### Identity

A tenant and a token subject together, as a broker counts them on one connection.
Each identity gets its own publish byte budget and subscription cap, so a gateway acting for many users cannot let one starve the rest.
See [Tenant isolation](../part8/tenant-isolation.md).

### Idle group

A Raft group whose leader has sent no entry for 5 seconds.
Its leader heartbeats every 2 seconds, and its followers wait longer before they may stand for election.
See [Thousands of groups per broker](../part5/thousands-of-groups.md).

### Idle timeout

How long a QUIC connection may be silent before it is closed, 6 seconds by default in the client.
It is how a client notices a broker that died without saying so.
See [A connection](../part7/a-connection.md).

### In-memory stream

A stream that keeps no log on disk, so nothing survives a broker restart.
Its batches carry no offsets, so a subscriber cannot see a drop.
It can be resumed only from what its replay ring still holds.
See [Subscribing](../part2/subscribing.md).

### Instructions per message

The user-space CPU instructions the broker executes for each acknowledged message, counted under callgrind.
A CI gate holds it within 3% of a committed baseline.
See [Measuring performance honestly](../part9/measuring-performance.md).

### Internal listener

The QUIC listener a broker opens for other brokers, on its own port and in its own protocol.
A connection on it serves nothing until its `Hello` has named a broker that its certificate carries.
See [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md).

### Invariant

A property that must hold in every state a model can reach.
TLC checks it in each state it visits.
See [TLA+ models](../part9/tla-models.md).

### Isolation

The property that every subscriber has its own bounded queue.
By default a full queue drops the record for that subscriber alone, and the publisher does not wait.
See [What Felix is for](../part1/what-felix-is-for.md).

### Join floor

The lowest metadata level a control-plane member must run to stay in the group: the highest level the applied state already depends on.
A member below it is held, and the leader sends it no entries and no snapshot.
See [Upgrades and fleet features](../part10/upgrades.md).

### Joint consensus

Raft's way of changing voters when the old and new sets might not share a majority.
While a joint membership holds both sets, every decision needs a majority of the old voters and a majority of the new.
openraft writes one only when it has to, as when one follower's seat is swapped for another; adding or removing one voter is a single entry with no joint membership.
See [Leadership, membership and moves](../part5/leadership-membership-and-moves.md).

### JSON message

A frame with no flags set, whose body decodes into felix-wire's `Message` enum.
Most control-stream traffic other than publishes is JSON, and brokers still accept JSON publishes.
See [A publish arrives](../part2/a-publish-arrives.md).

### Jump consistent hashing

A mapping from a key's hash to a shard, from Lamping and Veach.
Growing from `n` to `n + 1` shards moves about one key in `n + 1`, and only to the added shard.
A stream's mapping is recorded when it is created and never changes.
See [Keys and shards](../part1/keys-and-shards.md).

### JWKS

A JSON Web Key Set: the public halves of a tenant's signing keys, which the control plane publishes.
Brokers fetch and cache it to verify tokens.
See [Tokens and RBAC](../part8/tokens-and-rbac.md).

### Keyed state

A stream shard's table of keys and values, folded from the atomic commits in its log.
Each value's version is the offset of the commit that wrote it.
See [Atomic commits and keyed state](../part6/atomic-commits-and-keyed-state.md).

### Lag report

A message, `subscription_lagged`, that ends a durable-stream subscription at its first dropped record.
It carries the offset to resume from, and is sent even if nothing more is published.
Every 0.8 client must offer `FEATURE_SUBSCRIPTION_LAGGED` when it connects, so every durable-stream subscription gets one.
See [Subscribing](../part2/subscribing.md).

### Lane

A per-shard queue in the publish scheduler that runs one proposal at a time, in arrival order.
The publish at the front takes the plain publishes queued behind it, up to 64 publishes or 1 MiB, and they are proposed to the shard's Raft group as one batch.
The lane is held only for the proposal.
See [A publish arrives](../part2/a-publish-arrives.md).

### Leader

The member of a shard's replica set that decides the order of its log.
The copies elect it among themselves, and other brokers forward writes for the shard to it.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Leader consistency

A stream setting, `Leader`, under which a publish is acknowledged from the leader's own log while its lease holds.
It is faster than `Quorum`, but can lose recent records if the leader is lost.
See [Making it durable](../part2/making-it-durable.md).

### Learner

A Raft member that receives the log but does not vote.
A new copy joins its group as a learner, and once it has caught up the leader makes it a voter through a membership change.
See [Leadership, membership and moves](../part5/leadership-membership-and-moves.md).

### Lease

A leader's permission to act alone, measured from the newest message a majority has answered.
While it holds, the leader acknowledges `Leader` writes, and serves a read that could start below a head trim's floor without a read-index round.
Setting `FELIX_SHARD_RAFT_LEASE_MS=0` turns it off.
See [Terms, leases and fences](../part5/terms-leases-and-fences.md).

### Lease token

A token a broker mints for whoever wins a conditional put to a lease key, good until the value expires.
See [Caches](../part6/caches.md).

### Leeway

The 60 seconds of clock difference a broker allows past a token's expiry.
See [Staying authenticated](../part7/staying-authenticated.md).

### Log thread

A thread owned by one log that runs its fsyncs or its appends, so no task serving network traffic waits on the disk.
It exits after 10 seconds idle.
See [Tasks, threads and blocking](../part2/tasks-threads-and-blocking.md).

### Magic

The four bytes at the start of a frame or a file that name its format.
A frame starts with `FLX1`, a segment with `FLSG`, and a segment index with `FLSI`.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Marks

A record at the data directory's root of what each shard's copy should hold: its copy id, its highest vote and a recent log position.
A directory below its marks was put back from an older state.
See [Storage and copy identity](../part5/storage-and-copy-identity.md).

### Match

The highest entry a leader knows a member holds.
The leader sends that member what comes after it.
See [Snapshots and catching up](../part5/snapshots-and-catching-up.md).

### Member

A broker's copy of a shard, as a participant in the shard's Raft group.
A member is a voter, or a learner that has not caught up yet.
See [Subscribing across brokers](../part7/subscribing-across-brokers.md).

### Membership change

A change to which copies are a Raft group's voters, made when a copy moves to another broker or is replaced.
The control plane records the new replica set, one seat at a time, and the group's leader adds each new copy as a learner, then changes the voters.
Each change is an entry in the log: one entry when a voter is added or removed, and a joint membership and then a leave entry when one is swapped for another.
See [Leadership, membership and moves](../part5/leadership-membership-and-moves.md).

### Metadata level

The newest kind of command a control-plane member's build can apply.
The leader proposes a newer command only once every member has said it can apply it.
See [The control plane](../part5/the-control-plane.md).

### Mount

An MQTT topic prefix tied to one durable stream.
Every topic that starts with it belongs to that stream, and a tenant's mounts cannot overlap.
See [MQTT over the same log](../part6/mqtt.md).

### Mutual TLS

TLS in which both ends present a certificate and each checks the other's against a certificate authority.
Felix uses it between brokers and between control-plane members, with a CA that serves only the cluster.
See [Trust inside the cluster](../part8/trust-inside-the-cluster.md).

### Namespace

The level of scope between a tenant and its streams and caches.
Within a tenant, namespaces separate environments or teams, as in `acme/production/orders` and `acme/staging/orders`.
See [A publish arrives](../part2/a-publish-arrives.md).

### Negotiation

The exchange of flag and feature bits in `Auth` and `AuthOk`, the first messages on a control stream.
Each side then sends only what the other offered.
See [Negotiation, not versions](../part4/negotiation-not-versions.md).

### Nemesis

The part of a test run that chooses which fault to inject next, on which target and when, and heals it.
Felix's simulator has one, and so do the cluster harness's history runs.
See [Fault injection](../part9/fault-injection.md).

### Network partition

Brokers that are running but cannot reach each other, in one direction or both.
It is not Kafka's partition, which is one ordered log of a topic.
See [Fault injection](../part9/fault-injection.md).

### Node ticker

The one task per broker that stands in for every Raft group's timers.
Each pass it runs a timer check only on the groups whose heartbeat or election wait is due.
See [Thousands of groups per broker](../part5/thousands-of-groups.md).

### Node token

A broker's own token for its calls to the control plane, given in `FELIX_NODE_TOKEN` or `FELIX_NODE_TOKEN_FILE`.
Its `node.manage` permission is scoped to that broker's own node id.
See [Tokens and RBAC](../part8/tokens-and-rbac.md).

### Offset

A record's position in its shard's log.
Every record gets the next one, and it is the record's Raft log index.
See [Claiming a place in line](../part2/claiming-a-place-in-line.md).

### Open term

A term whose blank entry has committed on the member that leads it.
A broker serves a shard's writes only in a term it has open.
See [Terms, leases and fences](../part5/terms-leases-and-fences.md).

### openraft

The open-source Rust library that implements Raft for Felix.
Felix supplies the log, the network between brokers and the state each shard keeps, and openraft runs the elections and decides what is committed.
See [The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order).

### Operator token

The bearer token for the control plane's whole-store import and its waiver of lost Raft members.
Members hold only its SHA-256 digest, in `FELIX_OPERATOR_TOKEN_SHA256`, so no member can use those routes.
See [Trust inside the cluster](../part8/trust-inside-the-cluster.md).

### Overflow policy

What a stream does when a subscriber's queue is full.
Under `DropNew`, the default, the batch is dropped for that subscriber alone.
Under `Block`, the stream waits for room, and `DropOld` behaves as `DropNew`.
See [Fanout](../part2/fanout.md).

### Owner

The client code's word for the broker that leads a shard.
A client learns it by asking, or from the acknowledgement of a forwarded publish.
See [The cluster client](../part7/the-cluster-client.md).

### Partition

Kafka's name for one ordered log of a topic.
On Felix's Kafka listener, partition `n` is shard `n`.
See [Kafka over the same log](../part6/kafka.md).

### Peer

Another broker, as seen over the internal listener.
Peers forward writes to each other and carry each shard's Raft messages.
See [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md).

### Pipelining

Writing acknowledged publishes back to back without waiting for each answer.
Answers are matched to calls by request id.
See [Publishing from a client](../part7/publishing-from-a-client.md).

### Placement

The control plane's choice of which brokers hold the copies of each shard.
It spreads copies evenly and names a preferred leader, which the elected leader hands over to once that is safe.
See [The control plane](../part5/the-control-plane.md).

### Poison record

A record whose handler fails every time.
Without an attempt bound it would hold a group's cursor at its offset for ever.
See [Dead letters and redrive](../part6/dead-letters.md).

### Poisoned log

A log stopped for good by a failed fsync. It refuses every later write, because the kernel may have dropped the data the fsync was meant to keep. A Raft copy with a poisoned log is replaced by a new, empty copy under a new copy id.
See [When a flush fails](../part3/when-a-flush-fails.md).

### Pre-vote

A round in which a Raft member asks the others whether they would vote for it, before it raises its term.
A member that can reach nobody keeps its term, and does not depose a healthy leader when it returns.
See [Terms, leases and fences](../part5/terms-leases-and-fences.md).

### Predictable tail latency

The property that every stage has an explicit depth or byte limit.
Overload shows up as a refusal or a drop, not a growing backlog.
See [What Felix is for](../part1/what-felix-is-for.md).

### Preferred leader

The broker placement would like to lead a shard.
The group's leader hands over to it once that is safe.
See [Leadership, membership and moves](../part5/leadership-membership-and-moves.md).

### Principal

One identity inside a tenant, named by the hex SHA-256 of its identity provider's issuer and subject.
A token's `sub` holds it.
See [Tokens and RBAC](../part8/tokens-and-rbac.md).

### Producer epoch

A small number a Kafka producer raises when it restarts its sequences at zero.
The Kafka listener packs it into the Felix producer id, so a new epoch is a new producer to the log.
See [Kafka over the same log](../part6/kafka.md).

### Producer mark

The producer id, sequence, batch length and position stored with each record of an idempotent batch.
Every copy of the log holds it, so any leader can recognise a resend.
See [Idempotent producers](../part4/idempotent-producers.md).

### Producer state

The table a broker derives from the producer marks in a shard's log: each producer's newest sequence, and where its recent batches landed.
It can always be rebuilt from the log.
See [Idempotent producers](../part4/idempotent-producers.md).

### Projection

A view computed from a log, which holds no data the log could not rebuild.
Streams, caches, queues and counters are projections.
See [What Felix is for](../part1/what-felix-is-for.md).

### Proposal order

A stream shard's lock-guarded line for handing batches to its Raft group.
Under the lock, a batch takes the next place and is queued with openraft, so places follow log indexes.
See [Claiming a place in line](../part2/claiming-a-place-in-line.md).

### Publish ack

The binary frame that answers an acknowledged binary publish, matched by its request id.
A failure carries an error code and a retry class, and a success may carry the offset of the batch's first record.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Publish scheduler

The broker's bounded queue for the publishes it serves.
It keeps each shard's order through lanes, and feeds tenants fairly by deficit round robin over bytes.
See [A publish arrives](../part2/a-publish-arrives.md).

### Publish window

The most acknowledged publishes a broker lets one publish stream have unanswered, 256 by default.
The client's writer takes a slot before each one.
See [Publishing from a client](../part7/publishing-from-a-client.md).

### Purge

Dropping a Raft log's entries up to a point, after a snapshot at that point.
It is the only way a Raft shard frees disk below its floor.
See [Retention and trimming](../part3/retention-and-trimming.md#freeing-the-disk-is-a-purge).

### QoS

MQTT's delivery level for a message.
Felix serves 0 (send and forget) and 1 (kept until acknowledged), and refuses 2.
See [MQTT over the same log](../part6/mqtt.md).

### Queue

A cursor over a stream's log, shared by a consumer group.
The cursor moves forward only over a run of acknowledged records with no gaps, so delivery is at least once.
See [Queues: claims and the cursor](../part6/queues.md).

### Quorum consistency

A stream setting, `Quorum`, under which a publish is acknowledged once a majority of the copies hold it.
It survives losing the leader, and a `Quorum` cache confirms each read with a majority.
See [Making it durable](../part2/making-it-durable.md).

### Raft

The consensus protocol the copies of a shard use to agree on the order of its log.
The copies elect one leader per term, the leader sends each new entry to the others, and an entry is committed once a majority holds it.
A committed entry survives any later change of leader, so a group of three keeps its acknowledged records when it loses one broker.
Diego Ongaro and John Ousterhout defined it in [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf) (2014).
See [The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order).

### Raft group

The brokers that hold the copies of one shard, running Raft among themselves.
Felix runs one group per durable stream shard and per cache shard, so each shard elects its own leader and commits its own entries.
The control plane keeps its metadata in a Raft group of its own.
See [The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order).

### Raft target

The members the control plane wants a shard's Raft group to have: a copy id for each broker in the set, and a version that rises with every change.
The group's leader acts on a target newer than its membership.
See [The control plane](../part5/the-control-plane.md).

### Re-form

Starting a Raft group again after it lost a majority of its voters, from a copy that survived.
An operator plans and applies it with `felixctl raft reform`, and a shard with one replica re-forms by itself after a relaxed broker's machine crash.
The group's new epoch starts at an offset above every offset given out before, so no offset is used twice.
See [Re-forming a group](../part5/re-forming-a-group.md).

### Read barrier

The wait in front of a stream read that could start below a trim's floor.
A follower asks its leader for a read index and applies it first.
See [Reading safely](../part5/reading-safely.md).

### Read bound

One past the last entry a member's state machine has applied.
No reader on that member is served past it, so nothing uncommitted is ever read.
See [Reading safely](../part5/reading-safely.md).

### Read index

The leader's commit index, taken once a majority has confirmed that it still leads.
A reader that has applied it sees every write answered before its read began.
See [Reading safely](../part5/reading-safely.md).

### Readiness probe

The `/ready` endpoint an orchestrator polls to decide whether to send a process traffic.
A broker answers 503 while it starts or drains, and `/live` answers 200 throughout.
See [Configuration, startup and shutdown](../part10/configuration-and-lifecycle.md).

### Receive window

The number of unread bytes a QUIC receiver will hold for a stream or a connection.
A sender that has filled it waits until the receiver reads.
See [Slow consumers](../part7/slow-consumers.md).

### Reconnect policy

The bounds on a call the cluster client retries: a number of attempts, a random backoff with a cap, and an optional deadline.
Every retrying call shares it.
See [Unknown outcomes and retries](../part7/unknown-outcomes.md).

### Record headers

A record's own key and named byte values, such as a trace id, carried in a block in front of the record.
The key in a record's headers does not route the record.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Record kind

The top four bits of a record's `payload_len`, which say what the record is.
Data kinds reach clients, while Felix's own kinds, such as a blank entry or a trim, never do.
Every kind takes an offset.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Redirect

A broker's `not_leader` answer to a request it does not forward, naming the shard's leader and its client address.
Nothing was applied, and the cluster client goes to the broker named.
See [The cluster client](../part7/the-cluster-client.md).

### Redrive

Putting a dead letter back in its group's queue with its attempts reset.
The group's cursor does not move back.
See [Working a queue](../part7/working-a-queue.md).

### Refresh token

A longer-lived secret that buys a new token from the control plane.
It works once, and each use returns its replacement.
See [Staying authenticated](../part7/staying-authenticated.md).

### Relaxed broker

A broker whose fsync mode is `periodic` or `none`.
Once `raft_written_commit` is finalized, its Raft logs report an entry as soon as it is written, before the fsync.
After a machine crash it takes a fresh storage identity, so a copy that lost entries never votes again.
See [Making it durable](../part2/making-it-durable.md).

### Release gate

The written list of what Felix's replication has to prove before a release: correctness, throughput, latency, failover, and groups per broker.
See [Why per-shard Raft](../part5/why-per-shard-raft.md).

### Rendezvous hashing

Choosing brokers for a shard by scoring each broker against the shard's name and taking the highest scores.
Removing a broker moves only the shards it held.
See [The control plane](../part5/the-control-plane.md).

### Replay ring

A stream shard's recent records, kept in memory: 1024 by default, within a byte bound.
A resuming subscriber copies its backlog from the ring, and reads anything older from the log.
See [Subscribing](../part2/subscribing.md).

### Replica set

The brokers that each hold a copy of a shard.
The control plane decides it, and the shard's Raft group changes its members to match.
One of its members is the leader at any moment.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Replication factor

The number of copies of each shard, which is the size of its replica set.
A factor of 3 survives losing one copy, while 2 buys no availability for a `Quorum` stream.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Reproducible build

A build whose output bytes depend only on its source, toolchain and build tools.
Felix builds its Linux x86_64 server archive this way twice for each release, and compares the checksums.
See [Trusting a release](../part8/trusting-a-release.md).

### Request id

A number a client puts on a request so that it can match the answer.
Answers can arrive in any order.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Reservation

The highest index a Raft copy may report as written, kept in a synced file and raised first.
It survives when the entries under it do not, so a re-form knows which offsets may have been given out.
See [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md).

### Resnapshot

What a cache watch resuming from an offset gets when the broker no longer keeps the changes from there: each matching key's current value, then live changes.
See [Caches and watches from a client](../part7/cache-and-watches.md).

### Retained watch

A cache watch that first delivers the current value of every matching key, then live changes.
See [Caches and watches from a client](../part7/cache-and-watches.md).

### Retry class

What a client may do after an error: `retry`, `retry_after`, `redirect`, `outcome_unknown` or `fatal`.
It travels apart from the error code, and a class a client does not know is read as `fatal`.
See [Event and ack frames](../part4/event-and-ack-frames.md).

### Revocation

A cutoff time recorded for a principal.
A token issued at or before it is refused, and every stream it opened ends with `revoked`.
See [Staying authenticated](../part7/staying-authenticated.md).

### Routing key

A value a publisher gives a record, such as a customer or device id.
Felix hashes it to pick the record's shard, so records with one key share one shard and one order.
A publish with no key goes to shard 0.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Run record

The file `run-state` in a data directory's root.
It says whether the last broker there stopped cleanly, whether its run was relaxed, and which boot of the machine it ran in.
See [Storage and copy identity](../part5/storage-and-copy-identity.md).

### RUSTSEC advisory

An entry in the RustSec advisory database naming a crate, its affected versions and any fixed version.
`cargo-deny` fails Felix's CI on one unless `deny.toml` ignores it with a reason.
See [Trusting a release](../part8/trusting-a-release.md).

### Sealed segment

A segment that is no longer written, because the next append would take it past the segment size.
Sealing syncs its data and index, and returns any space reserved ahead of the writes.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Seed

A broker address or `host:port` name a client is configured with.
It is always kept, and a name is resolved again when no broker the client knows answers.
See [The cluster client](../part7/the-cluster-client.md).

### Segment

One file of a shard's log: a 32-byte header, then records back to back.
A shard's log is a directory of numbered segments, each with an index file beside it.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Segment id

The number in a segment's file name, zero-padded to 20 digits so names sort by number.
It is not an offset, and a segment's first offset is read from its header.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Segment index

A file beside each segment that maps offsets to byte positions in it.
It has an entry for the first record, then one every 4 KiB by default.
It is never trusted, and a damaged index is rebuilt from its segment.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Segment version

The number in a segment header that says which record layout follows.
A Raft log writes version 9, and versions 2 to 9 are all still read.
A reader refuses a version it does not know.
See [Segments and the byte format](../part3/segments-and-the-byte-format.md).

### Sequence

An idempotent producer's count of its batches on one shard, from zero.
It is sent with each batch and stored with the batch's records.
See [Idempotent producers](../part4/idempotent-producers.md).

### Server name

The name a client expects in a broker's certificate.
A certificate that does not carry it fails the connect.
See [A connection](../part7/a-connection.md).

### Session

What an MQTT broker remembers about a device between connections.
At 0.8 every session is clean: it ends with the connection.
See [MQTT over the same log](../part6/mqtt.md).

### Shard

One independent, totally ordered log within a stream or a cache, with its own offsets.
Each shard is kept on a few brokers by its own Raft group.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Shard count

The number of shards a stream is created with.
It is fixed at creation, so it has to fit the stream's future load.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Sharded subscription

One subscription per shard of a stream, merged into one channel by the cluster client.
Order holds within a shard and not across shards.
See [Subscribing across brokers](../part7/subscribing-across-brokers.md).

### Share

The number of jobs each tenant is guaranteed in the publish scheduler's queue.
Past its share a tenant may borrow idle space, but never the last share's worth of slots.
See [A publish arrives](../part2/a-publish-arrives.md).

### Simulation seed

The one number a felix-sim run draws every choice from: member count, link delays, faults, client actions and the engine's random draws.
Running a failing seed again repeats the run.
See [Deterministic simulation](../part9/deterministic-simulation.md).

### Snapshot

A member's state as of one log entry, which lets it drop the log below that entry.
A cache shard's is its whole table. A stream shard's holds the floor, the group table and producer state, and no records.
See [Snapshots and catching up](../part5/snapshots-and-catching-up.md).

### Stamp

The time a cache shard's leader writes on each entry, taken from its clock and never earlier than the last stamp in the log.
Every member judges expiry by it, so none reads a clock when it applies an entry.
See [Caches](../part6/caches.md).

### State machine

A value in memory with one way to change it: a function that takes the next committed entry.
Every member of a Raft group runs the same function on the same entries, so all hold the same value.
See [Caches](../part6/caches.md).

### Storage identity

A random 16-byte id a broker keeps in its data directory's root, sent as `storage_id` when it registers.
It names the data, not the node.
A wiped directory, or a machine crash on a relaxed broker, gives a fresh one.
See [Storage and copy identity](../part5/storage-and-copy-identity.md).

### Stream

A named log of records, split into shards, that subscribers read forward from an offset.
A stream belongs to a tenant and a namespace, and order holds only within each shard.
See [One kind of log, many semantics](../part1/one-log.md).

### Subscription id

A number the broker chooses for a subscription and repeats in the first frame of its event stream.
It joins the subscription's two streams.
See [A connection](../part7/a-connection.md).

### Summary metric

A Prometheus metric type that exports quantiles computed in the process, with no buckets.
Felix's exporter renders a histogram this way unless buckets are set for it.
See [Observability](../part10/observability.md).

### Survey

A question the control plane leaves for a broker to poll and answer.
It is how a re-form is planned and applied without the control plane calling a broker.
See [Re-forming a group](../part5/re-forming-a-group.md).

### Tenant

The top level of scope, above namespaces, streams and caches.
A token belongs to one tenant, and the publish scheduler shares the broker fairly between tenants.
See [A publish arrives](../part2/a-publish-arrives.md).

### Tenant quota

A per-broker publish rate for one tenant, in bytes and messages per second, kept as two token buckets that may go into debt.
It is set with the `FELIX_TENANT_PUBLISH_*` settings.
See [Tenant isolation](../part8/tenant-isolation.md).

### Term

A numbered period of Raft time that starts with an election.
At most one leader wins each term, and Felix stores the term in each record as its generation.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Time line

2^14 offsets for each millisecond of the control plane's clock when a restore is planned.
A restored epoch starts at the line plus the offset gap, so it is past every offset an earlier restore gave out.
See [Backup, restore and disaster recovery](../part10/backup-and-restore.md).

### Time to live

How long a cache value lasts, counted from the time the leader stamped on its put.
See [Caches and watches from a client](../part7/cache-and-watches.md).

### TLA+ model

A description of a system as a state machine, with variables, a start state and the actions that change them, written in the TLA+ language.
TLA+ is Leslie Lamport's specification language, built on his [Temporal Logic of Actions](https://lamport.azurewebsites.net/pubs/lamport-actions.pdf).
Felix keeps its models in `docs/formal/`.
See [TLA+ models](../part9/tla-models.md).

### TLC

The TLA+ model checker.
It visits every reachable state within a configuration's bounds, and prints a trace when an invariant breaks.
See [TLA+ models](../part9/tla-models.md).

### Token

A short-lived signed statement from the control plane, naming a tenant, a principal and what it may do.
A client presents one each time a stream authenticates.
See [Staying authenticated](../part7/staying-authenticated.md).

### Token provider

What a client asks for the token to present now.
The usual one replaces its token two thirds of the way through the token's life.
See [Staying authenticated](../part7/staying-authenticated.md).

### Topic filter

An MQTT subscription pattern, in which `+` stands for one level and a trailing `#` for every level from there on.
See [MQTT over the same log](../part6/mqtt.md).

### Torn tail

An unfinished record at the end of a shard's newest segment, left by a crash.
Nothing can have acknowledged it, so recovery cuts it off and the shard opens.
See [Recovery](../part3/recovery.md).

### Tracker

The leader's private state for one consumer group, built from the group table.
It adds what only a leader knows: when each claim lapses, and which records are owed again.
See [Queues: claims and the cursor](../part6/queues.md).

### Turn

A ticket a batch gets with its place in the proposal order.
It lets the batch join delivery only after the batch before it, and it is released however the publish ends.
See [Claiming a place in line](../part2/claiming-a-place-in-line.md).

### Twin configuration

A configuration of a TLA+ model with one rule turned off, declared to break a named property.
It proves the model can see the bug the rule prevents.
See [TLA+ models](../part9/tla-models.md).

### Unknown outcome

The result of a write that fails after it reached the leader.
The record may already be on a majority, so only a refusal before anything was written means it does not exist.
See [The kind of system Felix is](../part1/distributed-systems-primer.md).

### Vendored crate

A dependency Felix copies into `vendor/` and patches, wired in with `[patch.crates-io]`.
`vendor/VENDORED.toml` records its upstream version so that advisories still reach it.
See [Trusting a release](../part8/trusting-a-release.md).

### Visibility timeout

How long a claim stands before its record is owed to the group again, 30 seconds by default.
A worker can choose it for each poll, or extend it.
See [Working a queue](../part7/working-a-queue.md).

### Vote

Which candidate a Raft member voted for in a term, kept in the `ballot` file.
It is synced before the member answers, and only moves forward.
See [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md).

### Watch

A reader of a cache key or key prefix that first delivers the current value, then every write in order.
A watch that falls behind is ended with the offset to resume from.
See [Cache watches](../part6/cache-watches.md).

### Watch hub

The broker's registry of every cache watch it serves, with a bounded queue for each.
A member reports each change to it while it holds the table's lock.
See [Cache watches](../part6/cache-watches.md).

### Watched entry

A cache log entry that changes no key, and makes every member that applies it keep recent changes until ten minutes past the time the leader stamped on it.
The leader appends one about every five minutes while a shard is watched.
See [Cache watches](../part6/cache-watches.md).

### Width

A stream's shard count and its mapping from keys to shards, as a client learned them from a broker.
A keyed batch states the width it was routed by, and a broker refuses a stale one.
See [The cluster client](../part7/the-cluster-client.md).

### Write fence

The broker's record of which shards it may write, and at which term.
It opens when a term's blank entry commits, and closes when the member stops leading that term.
See [Terms, leases and fences](../part5/terms-leases-and-fences.md).

### Writer

The one task in a client that owns a publish stream and writes its frames.
Everything that must stay in order is queued with the same writer.
See [Publishing from a client](../part7/publishing-from-a-client.md).

### Zero-filled tail

The end of a segment where a power cut left blocks of zeros in place of records.
If every byte from the damage to the end of the file is zero, recovery cuts it by default.
See [Recovery](../part3/recovery.md).
