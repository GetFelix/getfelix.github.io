# Keys and shards

> How does a record find its shard, and why must the mapping from key to shard be chosen when a stream is created?

*Terms used here:* [shard](../appendices/glossary.md#shard), [shard count](../appendices/glossary.md#shard-count), [stream](../appendices/glossary.md#stream), [routing key](../appendices/glossary.md#routing-key), [leader](../appendices/glossary.md#leader), [fleet feature](../appendices/glossary.md#fleet-feature), [finalize](../appendices/glossary.md#finalize).

## The short answer

A record's routing key is hashed, and the hash picks one of the stream's shards.
The hash is defined once, in the wire protocol crate, so every broker and client agrees on it.
A stream's shard count is fixed at this release, and so is its mapping, the rule that turns the hash into a shard.
The mapping is recorded when the stream is created and can never change, because changing it would move keys.
Taking the hash modulo the shard count would move almost every key if the count ever grew.
So new streams use jump consistent hashing, which would move only the keys a new shard takes.

## How it works

### From a key to a shard

[The kind of system Felix is](distributed-systems-primer.md) introduced shards: a stream is split into independent logs, each with its own order.
A publish says which shard it belongs to only through its **routing key**, such as a device id.
Felix hashes the key's bytes with FNV-1a, then mixes the result with a finalizer so that similar keys spread apart.
The stream's mapping then turns that hash into a shard number.

Two rules make this safe to rely on.

- **The same key always lands on the same shard.** The hash is written out by hand, so a new Rust toolchain cannot change it. A client that routes its own publishes reaches the same answer as the broker.
- **No key means shard 0.** With nothing to hash there is nothing to spread. A stream published to without keys runs on one shard.

The **mapping** is the rule that turns the hash into a shard number.
Felix has two: **modulo** and **jump hashing**.

Which one a new stream gets depends on a **fleet feature**.
A fleet feature is a capability a cluster turns on only once every broker runs a release that has it.
Turning it on is called **finalizing**, and it cannot be undone.
A cache's keys always use modulo.

### Choosing for a count that may change: jump hashing

<div class="in-production">

**In production:** leave new streams on jump hashing. Every 0.8 cluster starts as a new cluster, and turns it on by itself by finalizing the `jump_hash_routing` fleet feature when its first broker registers. See [Upgrades](https://docs.getfelix.dev/deployment/upgrades/).

**Why:** A stream's mapping is fixed when it is created. Jump hashing keeps most keys in place should a stream's shard count ever grow. Finalizing is one-way, so it waits until every broker can compute the mapping.

</div>

Taking the hash modulo the shard count works until the shard count changes.
A key with hash `h` lives on shard `h mod n`.
With one more shard it lives on `h mod (n + 1)`, and for most keys that is a different number.
Going from 8 shards to 9 moves about eight keys in nine, and nearly all of them move between shards that already existed.

A key that moves splits its history.
Its old records are in one log with one leader, and its new records are in another.
Every moved key is a key whose order and data would have to be carried across the change.
So a good mapping moves as few keys as possible when the count changes.

**Jump consistent hashing**, from Lamping and Veach, or jump hashing for short, moves the fewest a balanced mapping can.
When the shard count grows from `n` to `n + 1`, about one key in `n + 1` moves.
Every key that moves goes to the new shard, and no key moves between old shards.
The new shard takes its fair share, and nothing else changes.

```mermaid
flowchart LR
    m0["0"] --> m1["1"]
    m1 --> m2["2"]
    m2 --> m3["3"]
    m3 --> m0
    m1 --> m4["4, new"]
    m3 --> m4
```

<p class="figure-caption">Modulo, growing from 4 to 5 shards. Each arrow is a group of keys changing shard: 4 keys in 5 move, many of them between old shards. Only some of the moves are drawn.</p>

```mermaid
flowchart LR
    j0["0"] --> j4["4, new"]
    j1["1"] --> j4
    j2["2"] --> j4
    j3["3"] --> j4
```

<p class="figure-caption">Jump hashing, growing from 4 to 5 shards: 1 key in 5 moves, and every move is to the new shard.</p>

The idea is easiest to see one step at a time.
Imagine the shard count growing from 1, one shard at a time.
Each time it grows to `b + 1`, each key either stays put or jumps to the new shard.
It jumps with probability `1 / (b + 1)`.
A random number generator seeded with the key's hash makes that choice, so it is the same choice on every machine.
At every size the shards stay even, and the only keys that ever move are the ones the newest shard takes.

Walking every step would take `n` iterations.
The algorithm instead computes, from the random sequence, the next shard count at which the key would jump, and skips straight there.
That takes about `ln n` iterations, a handful of multiplications, with no table and no memory.
The one constraint is that shards are numbered from 0, and can only be added or removed at the end.
Felix numbers shards that way anyway.

In Felix, the mapping is part of a stream and is recorded when the stream is created.
It never changes afterwards, because changing it would move keys just as resizing does.
A new stream gets jump hashing once the `jump_hash_routing` fleet feature is finalized, which says that every broker in the cluster can compute it.
Every 0.8 cluster finalizes it by itself; only if the control plane logged that it gave up do new streams use modulo, refusing a create request that asks for jump hashing, until an operator finalizes it ([Upgrades and fleet features](../part10/upgrades.md#what-a-new-cluster-finalizes-by-itself)).
Afterwards a create request can still ask for modulo explicitly.

At this release Felix cannot change a stream's shard count after creation, so no stream moves keys yet.
The mapping is still the one choice that cannot wait: a stream created on modulo stays on modulo, whatever Felix later allows.

## Try it

Start a cluster and point `felixctl` at it as [Running the labs](../introduction.md#running-the-labs) shows, with one change: ask for four shards.

```sh
felix-cluster up --nodes 1 --shards 4
```

Ask what `orders` looks like now:

```sh
{{#include ../../labs/1.3-keys-to-shards/steps.sh:info}}
```

You should see something like:

```text
{{#include ../../labs/1.3-keys-to-shards/sample/info.txt}}
```

`orders` has four shards, so there are four logs for a key to choose from.
Ask which mapping it uses:

```sh
{{#include ../../labs/1.3-keys-to-shards/steps.sh:mapping}}
```

You should see something like:

```text
{{#include ../../labs/1.3-keys-to-shards/sample/mapping.txt}}
```

`felix-cluster` made this stream with modulo, which is the mapping `felixctl stream create` uses unless you pass `--routing`.
Both mappings send one key to one shard, which is what this lab shows.
It cannot show jump hashing's advantage: no stream can change its shard count yet.

Publish two records for each of six device ids.
`--key` sets the routing key, the part of a publish that [the chapter](#from-a-key-to-a-shard) hashes.
The payload repeats the key, so you can tell the records apart when you read them back:

```sh
{{#include ../../labs/1.3-keys-to-shards/steps.sh:publish-keyed}}
```

You should see something like:

```text
{{#include ../../labs/1.3-keys-to-shards/sample/publish-keyed.txt}}
```

The acknowledgements name offsets, not shards.
Your offsets may differ from these.
The shard shows up when you read the records back.

Now publish two records with no key:

```sh
{{#include ../../labs/1.3-keys-to-shards/steps.sh:publish-unkeyed}}
```

You should see something like:

```text
{{#include ../../labs/1.3-keys-to-shards/sample/publish-unkeyed.txt}}
```

Read every shard from the start.
The subscriber prints each record's shard, its offset and its payload.
Records from different shards arrive in no fixed order, so the command sorts them by payload.
That puts each key's two records on neighbouring lines:

```sh
{{#include ../../labs/1.3-keys-to-shards/steps.sh:read}}
```

You should see something like:

```text
{{#include ../../labs/1.3-keys-to-shards/sample/read.txt}}
```

Look at the first column.
Both records of a device id are on the same shard, and the six ids spread across the four.
Your ids land on the same shards as in the sample, because the hash is fixed.
The two records with no key are on shard 0, and so is `harness-probe`, the record `felix-cluster` wrote while it started.

This is the rule from the chapter at work.
The broker hashed each key and the stream's mapping turned the hash into a shard, so a key always reached the same log.
With no key there was nothing to hash, so the record went to shard 0.

## The code

### Picking a shard

This is the modulo mapping, from `crates/protocol/felix-wire/src/routing.rs`:

<!-- expect-end: None => 0, -->
<!-- expect: pub fn shard_for(shards: u32, routing_key: Option<&[u8]>) -> u32 { -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/src/routing.rs:54:65}}
```

Listing: `shard_for`: a routing key hashed to a shard.

What to notice:

- It lives in `felix-wire`, the protocol crate, not in the broker. A client that routes its own publishes must reach the same answer as the broker, and one shared definition cannot drift.
- The hash is FNV-1a, written out by hand. A hasher from the standard library could change between Rust versions, and every key would move to a different shard.
- A key-less publish returns `0`, the rule described in [How it works](#how-it-works).

A stream on jump hashing hashes the key the same way.
It then hands the hash to this function, instead of taking it modulo the shard count:

<!-- expect-end: bucket as u32 -->
<!-- expect: fn jump_hash(mut key: u64, buckets: u32) -> u32 { -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/src/routing.rs:102:111}}
```

Listing: Jump hashing: the hash to a shard, without the modulo.

What to notice:

- `key` is reused as the state of a linear congruential generator. Each multiply-and-add draws the next pseudo-random number in the key's own sequence.
- `bucket` is where the key lives so far, and `next` is the next shard count at which it would jump. The expression for `next` is the skip described in [How it works](#how-it-works).
- The loop ends once the next jump would land beyond `buckets`, so `bucket` is the key's shard for the real shard count.
- The constants and the floating-point arithmetic are the paper's exactly, as the function's doc comment says. Any correct implementation, in any language, gives the same shard for the same key.

## What goes wrong if you get this wrong

**A hash that changes between builds.**
If the hash came from a library that changed with the toolchain, every key would move at an upgrade.
Records with one key would sit in two shards, with no order between them.
That is why the hash is written out by hand, and why tests check it against fixed expected values.

**Modulo on a stream whose count might change.**
Going from 8 shards to 9 under modulo moves about eight keys in nine.
Each moved key splits its history between two logs, with two leaders and no order between them.
A mapping is fixed for the life of a stream, so this cannot be repaired later: the choice is made at creation.

**A key that does not spread.**
The hash spreads keys evenly, but not load.
As [the operating note in chapter 1.2](distributed-systems-primer.md#choosing-a-routing-key-and-a-shard-count) says, a key spreads load only as well as its busiest value.

## Proving it

The routing tests are in `crates/protocol/felix-wire/src/routing/tests.rs`:

```sh
cargo test -p felix-wire --lib routing::
```

`jump_hash_moves_only_the_keys_a_new_shard_takes` places 10,000 keys on 8 shards and then on 9.
It expects about a ninth of them to move, every moved key to land on the new shard, and modulo to move more than 8,000.

**Try breaking it.**
`shard_for_routing`, in the same file, picks the function for a stream's mapping.
In it, make the jump-hash arm take the hash modulo the shard count instead:

```rust,broken
(finalize(fnv1a(key)) % u64::from(shards)) as u32
```

Before you run the routing tests again, predict how many of the 10,000 keys will move from 8 shards to 9.
Four tests fail, and the headline one reports `jump hash moved 8930 of 10000`, where it expects about 1,111.
That is the cost of resizing a modulo stream, measured.
Revert the change when you are done.

## Further reading

- [Sharding](https://docs.getfelix.dev/features/sharding/): choosing a key and a shard count, and the two mappings.
- [A Fast, Minimal Memory, Consistent Hash Algorithm](https://arxiv.org/abs/1406.2294): the jump hashing paper, by Lamping and Veach.

## What comes next

Shards spread one stream across many logs.
[One kind of log, many semantics](one-log.md) returns to Felix's premise, and shows how a stream, a cache and a queue are each built from the same kind of log.
