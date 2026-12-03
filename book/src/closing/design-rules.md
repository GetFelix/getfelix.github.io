# Epilogue: The design rules

> Which few rules does Felix's design keep coming back to?

*Terms used here:* [frame](../appendices/glossary.md#frame), [extension word](../appendices/glossary.md#extension-word), [segment](../appendices/glossary.md#segment), [torn tail](../appendices/glossary.md#torn-tail), [header checksum](../appendices/glossary.md#header-checksum), [segment index](../appendices/glossary.md#segment-index), [copy id](../appendices/glossary.md#copy-id), [re-form](../appendices/glossary.md#re-form), [unknown outcome](../appendices/glossary.md#unknown-outcome), [group commit](../appendices/glossary.md#group-commit), [turn](../appendices/glossary.md#turn), [watch](../appendices/glossary.md#watch), [cluster client](../appendices/glossary.md#cluster-client), [node ticker](../appendices/glossary.md#node-ticker), [frame shape](../appendices/glossary.md#frame-shape).

## The short answer

[Sizing and capacity](../part10/sizing.md) was the last of the mechanisms, and there every resource a broker needs followed from a rule an earlier chapter had explained.
If you look back over the whole book, you see us making the same few choices again and again, in very different places.
With each one we trade a little speed or convenience for a guarantee that is easy to state and test.
Here are seven of them, with the places where you have already seen each one at work.

## The rules

### 1. Refuse what you cannot interpret

Skipping something unfamiliar looks harmless, but a reader that skips a part it does not know can misread everything after it, and not know that it has.
So when a reader in Felix meets something it does not understand, it stops and says so.

- A frame that sets `FLAG_EXTENDED` where no extension was agreed, or carries an extension bit the broker does not know, is refused, because those bits move the fields behind them. See [Frames and flags](../part4/frames-and-flags.md#why-an-unknown-flag-is-refused).
- A segment with an unknown version, or a segment flag the reader does not know, is refused for the same reason. See [Segments and the byte format](../part3/segments-and-the-byte-format.md#versions).
- Every fuzz target asserts that what a decoder cannot interpret is refused, not read as something else. See [Fuzzing and conformance](../part9/fuzzing-and-conformance.md).
- The Kafka listener refuses consumer groups and transactions with an error the client prints. See [Kafka over the same log](../part6/kafka.md).

### 2. Never guess about acknowledged data

Sometimes the bytes cannot say whether a record was acknowledged, and a wrong guess could drop a record that a client was told is stored.
We would rather Felix stop than do that, so in doubt it assumes the record was acknowledged.

- Recovery cuts only a torn tail, one it can prove was never finished, and refuses everything else. See [Recovery](../part3/recovery.md).
- The header checksum exists so that recovery never has to guess what a length means. See [Segments and the byte format](../part3/segments-and-the-byte-format.md#why-two-checksums).
- A copy that may have lost counted entries comes back under a new identity, and never votes with them. See [Storage and copy identity](../part5/storage-and-copy-identity.md).
- A re-form plan that could drop acknowledged records says so, and is applied only when the operator names the shard. See [Re-forming a group](../part5/re-forming-a-group.md).
- A client never sends again a request the broker may have applied. It reports an unknown outcome, and the application decides. See [Unknown outcomes and retries](../part7/unknown-outcomes.md).

### 3. Decide and hand over in one step

Many ordering bugs come from a gap between two steps that look like one, and the natural order of those steps is often the wrong one.
Subscribing showed a past defect that came from exactly that.
Felix closes the gap by doing both steps under one lock, or in one turn.

- A publish takes its place in line and hands it over together, so no later publish can overtake it. See [Claiming a place in line](../part2/claiming-a-place-in-line.md).
- A new subscriber copies the backlog and registers under the same lock that every publish takes. See [Subscribing](../part2/subscribing.md#register-first-then-read).
- A watch registers first and reads second, under the lock its cache's table is changed under, so the values it is handed and the changes it is sent meet exactly. See [Cache watches](../part6/cache-watches.md).
- An atomic commit's event and the state it changes are one record, made visible in one step. See [Atomic commits and keyed state](../part6/atomic-commits-and-keyed-state.md).

### 4. Derived state is never trusted

State that can be rebuilt from the log is also state that might not match it.
We treat all of it as a hint, which is checked before it is used and rebuilt when it does not match.

- An index entry only tells a read where to start scanning, and the scan checks every record. See [Segments and the byte format](../part3/segments-and-the-byte-format.md#the-index).
- A cache's table, a queue's cursor and a counter are all rebuilt from their logs. See [One kind of log, many semantics](../part1/one-log.md).
- The cluster client's map of shards and leaders is only a cache over a path that already works, which means a wrong answer costs you a hop, never a record. See [The cluster client](../part7/the-cluster-client.md).
- When you are diagnosing a problem, ask the brokers rather than the control plane, because placement says what is intended and only the brokers know what their groups and disks are doing. See [Diagnosing and inspecting](../part10/diagnosing.md).

Because the log is the only truth, it is also the only thing that needs a durability and recovery path.

### 5. A slow party pays for itself

When one client, tenant or shard cannot keep up, somebody has to pay for that.
We put the cost on the slow one so that everyone else doesn't carry it.

- A full subscriber queue drops records for that subscriber alone, by default. See [Fanout](../part2/fanout.md).
- The publish queue keeps room for every tenant's share, so a flood cannot shut a quiet tenant out. See [A publish arrives](../part2/a-publish-arrives.md).
- Each shard has its own Raft group, so a shard whose disk fills or whose majority is lost does not slow any other. See [Why per-shard Raft](../part5/why-per-shard-raft.md).
- Every wait a slow reader can cause is private to its own subscription. See [Slow consumers](../part7/slow-consumers.md).

We also keep that cost visible, so a drop is counted, and on a durable stream the subscriber is told.

### 6. Share the expensive step

When many callers need the same costly thing and each of them does it separately, you pay for it many times over.
We have one of them do it for all.

- One fsync covers every append written before it. See [Making it durable](../part2/making-it-durable.md#group-commit).
- One batch is encoded once per frame shape, however many subscribers get it. See [Fanout](../part2/fanout.md).
- One node ticker per broker replaces every group's own timers, and the heartbeats of every group bound for one broker travel as one message. See [Thousands of groups per broker](../part5/thousands-of-groups.md).

Sharing is what makes the safe settings affordable: without group commit, fsync on every commit would cost too much for us to recommend.

### 7. Test the rule, not only the outcome

You can break some of these rules and still get correct answers, only slowly or wastefully, and a test that checks only the answer will never notice.
So in Felix's tests we count what the rule promises: flushes issued, frames encoded, waiters woken.

- Removing group commit's wake-up passes every correctness test, and fails one that checks who took the lock. See [Making it durable](../part2/making-it-durable.md#proving-it).
- Encoding a frame per subscriber delivers every record correctly, and fails the tests that compare bytes by identity. See [Fanout](../part2/fanout.md#proving-it).
- A TLA+ model's twin turns one rule off and must fail with a named property, which proves the model can see the bug the rule prevents. See [TLA+ models](../part9/tla-models.md).
- For costs too small for a clock to see, a gate counts the instructions the broker executes per message. See [Measuring performance honestly](../part9/measuring-performance.md).

## Proving it

Every rule above has a test that fails when it breaks, and you will find it in the chapter the rule links to.
Most of those chapters also end with an exercise where you break the rule on purpose.
[The whole path](../part2/the-whole-path.md) lists the tests for the publish path in one table.

## The end of the book

That is Felix, from one record to a running cluster, and the rules that hold it together.
When you read Felix's code or change it, turn these rules into questions and ask them of each change.
The [appendices](../appendices/index.md), before this epilogue, are for looking things up: the glossary, the settings, metrics and error codes, the files on disk, and every test and listing the book cites.
