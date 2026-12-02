# Recovery

> Why is a torn tail repaired but interior corruption fatal?

*Terms used here:* [segment](../appendices/glossary.md#segment), [active segment](../appendices/glossary.md#active-segment), [sealed segment](../appendices/glossary.md#sealed-segment), [header checksum](../appendices/glossary.md#header-checksum), [replication factor](../appendices/glossary.md#replication-factor).

## The short answer

When a broker opens a shard, it scans the newest segment record by record.
If the scan stops at damage, recovery asks one question: could this record have been acknowledged?
A record cut short by the end of the file, with a header that verifies, was never finished.
Nothing can have acknowledged it, so recovery cuts it off and the shard opens.
Damage anywhere else may be a record a client was told is stored.
Recovery will not guess, so the shard refuses to open and the error names the segment and the byte.

## How it works

<div class="in-production">

**In production:** leave `FELIX_DURABLE_REPAIR_CHECKSUM_TAIL` unset, so it stays `false`. When a shard refuses to open, run `felixctl data inspect segments` on its data directory. Do not delete or cut segments by hand, and never empty, move or restore one shard's directory on its own. See [A broker will not start, or will not open a shard](https://docs.getfelix.dev/deployment/diagnosing/#a-broker-will-not-start-or-will-not-open-a-shard) and [Restoring](https://docs.getfelix.dev/deployment/backup-and-restore/#restoring).

**Why:** A torn write and a rotted, acknowledged record can leave the same bytes. Under `on_commit` that record may have been fsynced and acknowledged before it rotted. The setting is defensible with no fsync and not with `on_commit`. Cutting by hand drops records a client was told are stored, without any record of it. A broker keeps its identity in its data directory's root, so a changed shard directory alone is not always noticed.

</div>

### What a crash leaves behind

A broker appends to the end of its newest segment, and nowhere else.
So a crash can leave an unfinished record in only one place: the end of that segment.

What the end looks like depends on what failed.

- **The broker process died** in the middle of an append. The file ends part way through a record. Its header may be complete, or cut short too.
- **The machine lost power.** Unsynced pages are gone. The file's size can also reach the device while its data blocks do not, and those blocks read back as zeros.

Either way, everything before the damage is intact, and nothing after it exists.
That is the shape recovery may repair, and it calls it a **torn tail**.

### The length decides

The scan reads each record's header, checks the header's checksum, then uses its length to read the rest.
[Segments and the byte format](segments-and-the-byte-format.md) showed why the checksum comes first.
It is what lets recovery tell the cases apart.

| What the scan finds | What it means | By default |
| --- | --- | --- |
| The file ends inside a header, or short of a verified header's length | An unfinished write | Cut off |
| A header that fails its checksum | Unknown: the length cannot be trusted | Refused |
| A verified header, and a body that fails its checksum | A complete record that changed on disk | Refused |
| An offset that does not follow the one before | A complete record in the wrong place | Refused |
| A generation lower than the one before | A complete record that was written wrong | Refused |

Only the first row proves a write was unfinished.
A verified header gives the length the writer meant to write.
A file that ends short of it was still being written when the broker stopped.
No append returns before its write is complete, so no publisher heard back about that record.

The second row is the hard one.
A record whose header failed its checksum may be a torn write that happens to be the right length.
It may also be a complete record, fsynced and acknowledged, whose header rotted afterwards.
The bytes cannot say which, so recovery refuses to choose.
The two proofs in the next section can still allow a cut in the last four rows.

```mermaid
flowchart TD
    D["the scan stops at a record"] --> T{"the file ends inside the header,<br/>or short of a verified length?"}
    T -->|"yes"| C["cut off: it was never finished"]
    T -->|"no"| M{"past the durable mark?"}
    M -->|"yes"| C
    M -->|"no"| Z{"only zeros<br/>from here to the end?"}
    Z -->|"yes"| C
    Z -->|"no"| R["refuse, naming the segment and the byte"]
```

<p class="figure-caption">How recovery judges damage in the newest segment, under the default policy. Every way to a cut proves that no acknowledged record is lost.</p>

### Two more proofs

Two other shapes also prove that nothing was acknowledged, so they are cut by default too.

**A zero-filled tail.**
After a power cut, the file can end in blocks of zeros where records were being written.
If every byte from the damaged record to the end of the file is zero, no later record exists.
The zeros may also start at a 512-byte boundary inside the damaged record.
An fsync that covered a later record would have covered these bytes too.
Zeros with anything after them are not this case, and stay fatal.

**Bytes past the durable mark.**
Each shard keeps a small file, `durable.mark`, saying how far its newest segment had been synced.
Bytes past that point were never reported durable, so any damage there is an unfinished write.
Before the mark, the strict rules above still apply.

Recovery also repairs what an interrupted rollover leaves.
A new segment that never got its header is removed.
So is an empty one left between two others.
A retired segment whose seal a power cut interrupted can be cut back like a torn tail.
Each of these repairs is limited by the durable mark, so none can cut below what was synced.

### Why interior damage is fatal

Damage with intact records after it cannot be a crash.
The broker only ever appends, so it finished writing every byte before those later records.
The damage happened after that: a failing disk, a volume restored from an inconsistent snapshot, or something else writing into the directory.

Cutting at the damage would drop every record after it too, and those were acknowledged.
A broker that did that would start cleanly, with no sign that records were gone.
Felix prefers a broker that refuses to start, with an error that says where to look:

```text
corruption detected: record checksum mismatch (expected 0x1c2b9e04, found 0x9d0e71aa) (shard=acme/default/orders/3, segment=1, position=50331712)
```

Either the broker exits at startup, or it runs with that shard marked failed.
On a replicated shard, the other copies still hold those records.

### When a shard refuses to open

A refusal is where recovery stops and an operator starts.
The first step is to find out what is damaged, without changing anything.

**Inspect the directory.**
`felixctl data inspect segments` runs recovery's planning step, described in [Plan, then apply](#plan-then-apply), and nothing else.
It binds no port, reads no configuration and writes nothing, so it is safe on a live volume.
Give it the data directory:

```sh
felixctl data inspect segments /var/lib/felix/data
```

It prints one line per shard, with the verdict startup would reach:

```text
STORE   SHARD                                   SEGMENTS  RECORDS  BYTES      STARTUP
stream  acme_default_orders_0-0d3aed4b998d2798  5         1048576  268697912  clean
stream  acme_default_orders_3-5c1f0e2a9b7d4410  3         271041   136501248  refuse: segment 1 at byte 50331712: record checksum mismatch (expected 0x1c2b9e04, found 0x9d0e71aa)
```

| Verdict | What startup does | What to do |
| --- | --- | --- |
| `clean` | Opens the shard as it is | Nothing |
| `repair: ...` | Cuts or removes something no client was told is stored | Start the broker. It makes exactly the repair shown. |
| `refuse: ...` | Refuses to open the shard | Keep the directory as it is, for diagnosis |

The exit status says the same for scripts: 0 for clean, 6 for a repair, 7 for a refusal.
The verdict depends on three broker settings.
Pass `--repair-checksum-tail`, `--index-spacing` and `--verify-all-on-open` to match the broker.

To see the records around the damage, `felixctl data inspect records` decodes them one by one.
`--damage` reads the shard from its start and centres the view on the first record that fails:

```sh
felixctl data inspect records /var/lib/felix/data acme/default/orders/3 --damage --around 3
```

**Keep the shard serving on its other copies.**
A refusal on one broker is not a lost shard while a majority of the shard's copies are healthy.
The group keeps serving on them, with one fewer broker it can lose.

**Rebuild the broker's copy.**
The damaged copy is replaced by rebuilding everything the broker holds, not the one shard.
Stop the broker, replace its whole data directory with an empty one, and start it.
Each of its shard copies comes back under a new [copy id](../appendices/glossary.md#copy-id).
A copy with a new id has never voted, so it joins its group as a [learner](../appendices/glossary.md#learner): a member that receives records but does not vote.
It catches up from the leader, and the group then changes its membership to count the new copy and drop the old one.
This costs one full copy of every shard the broker holds, and it works only while each of those shards has a healthy majority elsewhere.
[Rebuilding one broker's copy](https://docs.getfelix.dev/deployment/backup-and-restore/#rebuilding-one-brokers-copy) has the steps.

Never empty, move or restore one shard's directory on its own.
The broker keeps its identity, and what it has promised its peers, in the data directory's root.
A shard directory changed underneath it is not always detected.

A shard with one copy has no other copy to serve from.
Its records are only as safe as that disk.

### What startup checks

<div class="in-production">

**In production:** leave `FELIX_DURABLE_VERIFY_ALL_ON_OPEN` off. See the [environment variable reference](https://docs.getfelix.dev/reference/environment-variables/).

**Why:** Turning it on costs one full pass over all data on disk at every startup. The active segment is always scanned in full regardless. Every read verifies the records it returns, so rot in cold data is still caught, when it is read rather than at boot.

</div>

Checking every record of every segment would take time in proportion to the bytes on disk.
For a large shard that takes minutes, long enough to turn a rolling restart into an outage.
So startup does less, and each part is bounded:

- The **active** segment is scanned in full. It is the only one that can have a torn tail, and its size is bounded by the segment size.
- Each **sealed** segment gets its header checked, and its records after its index's last entry. That is about one index interval, 4 KiB by default.
- Segments must meet: each one's base offset must be the offset after the previous one's last record. A missing segment in the middle is a gap, and fatal. The one jump allowed is the one a segment's header names with `FOLLOWS_GAP`, from [Segments and the byte format](segments-and-the-byte-format.md#the-segment-header).

### Plan, then apply

Recovery decides everything before it writes anything.
It reads the directory and returns a plan.
The plan lists the files to remove, the indexes to rebuild and the tail to cut, and ends with either where to resume appending or the reason to refuse.
Only then does startup make those writes, in order.

Two things follow from this.
`felixctl data inspect segments` runs only the plan, so it reports the verdict startup would reach without changing the directory.
Recovery is also **idempotent**: a second open of a recovered log finds nothing left to repair.
A crash during recovery is therefore safe, because the next open plans the same repair again.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.

Publish five records to `orders`, so the shard's active segment has something to damage:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/publish.txt}}
```

Remember the second one, `order-2`.
You will change it later.

Copy the broker's data directory into the current directory, and ask what startup would do with it.
The broker keeps running, and these commands only read its directory.
All the damage that follows happens in copies.
The `sleep` gives the broker time to sync your records: by default it syncs every 250 ms, and only then moves the [durable mark](#two-more-proofs).

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:copy}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/copy.txt}}
```

There is one line for each shard: the stream `orders` and the cache `users`.
Both are `clean`.
This is the plan from [Plan, then apply](#plan-then-apply), run without applying it.
The last line shows that the stream's durable mark covers its whole segment.
That matters later: past the mark, startup cuts any damage.
Names, counts and byte totals can differ in your run.

Decode the stream shard's records:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:records}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/records.txt}}
```

The last five rows are your publishes, 7 payload bytes each.
The rows before them were there already: records the shard wrote for itself, and the probe that `felix-cluster` published.
The `BYTE` column says where each record starts in the segment.

Now make a torn tail.
Copy the clean copy, cut 3 bytes off the end of its active segment, and inspect it:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:tear}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/tear.txt}}
```

The verdict is `repair`, and the exit status is 6.
The last record's header is intact and says the record is 43 bytes long, but only 40 are there.
Startup would cut those 40 bytes.
The cache shard is untouched and still `clean`.

Look at the damage itself:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:tear-records}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/tear-records.txt}}
```

The last row is `TORN`.
Every record before it reads `ok`, and nothing comes after it.

Next, damage a record in the middle.
In a fresh copy, find the payload `order-2`, overwrite its first byte with `X`, and inspect again:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:flip}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/flip.txt}}
```

The verdict is `refuse`, and the exit status is 7.
The error names the segment and the byte where the damaged record starts.
The file has the same length as before the change.
The `RECORDS` count of 0 does not mean the records are gone: the report gives no count for a damaged segment.

Centre the view on the record that fails:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:flip-records}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/flip-records.txt}}
```

The row marked `FAIL` is the record that held `order-2`.
Its header still verifies, but its body no longer matches its checksum.
The read stops there, although three more publishes follow it in the file.

Ask what a broker with `FELIX_DURABLE_REPAIR_CHECKSUM_TAIL` turned on would do:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:opt-in}}
```

You should see something like:

```text
{{#include ../../labs/3.2-inspect-a-damaged-tail/sample/opt-in.txt}}
```

It still refuses.
The opt-in only covers a damaged record that reaches the end of the file, and this one does not.

Remove the three copies:

```sh
{{#include ../../labs/3.2-inspect-a-damaged-tail/steps.sh:remove}}
```

You damaged the same log twice and got two different answers.
The 3 missing bytes left a record that was never finished, the first row of the table in [The length decides](#the-length-decides), while the changed byte left a complete record with intact records after it, which cutting would have thrown away.
`inspect` only plans.
This lab does not start a broker on a damaged copy, so it does not show startup making the repair, and it does not show the zero-filled tail or the durable-mark cases.

## The code

### The repair rules

This is the body of `is_repairable_tail`, in `crates/server/felix-storage/src/segment/scan.rs`:

<!-- expect-end: _ => false, -->
<!-- expect: match kind { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/scan.rs:468:502}}
```

Listing: Which kinds of damage at the end of a segment may be cut.

What to notice:

- `Truncated` is `true` with no conditions. The comments explain why: the header verified, so the length is the one the writer intended.
- Every other kind needs `repair_checksum_tail`, the operator's opt-in. Without it, they are all refused.
- Even with the opt-in, the damaged record must reach the end of the file. Interior damage is refused whatever the setting.
- An impossible length under a verified header, `RecordTooLarge`, is treated like the other ambiguous kinds.
- Any kind not listed falls to `_ => false`. A new kind of damage is refused until someone decides otherwise. A generation that fell is one of these.

### Trying each proof in turn

This is the start of `ScanState::finish_or_fail`, in the same file.
The scan calls it when a record fails to decode:

<!-- expect-end: .at_position(position), -->
<!-- expect: // Past the durable mark nothing was ever reported synced, so any -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/scan.rs:147:173}}
```

Listing: The durable mark, the repair rules, then the zero-fill rule, before anything is refused.

What to notice:

- Each `return Ok(self.torn(...))` is a proof that no acknowledged record is lost. The scan reports the cut, and the caller makes it.
- `damaged_end` uses the claimed length when the header verified, and only the header's length otherwise. A length that failed its checksum is never used to measure anything.
- The error carries the shard, the segment and the byte position. That is what makes a refusal something an operator can act on.

The scan never changes the file.
It returns where the valid bytes end, and the caller truncates there when it reopens the segment for appends.

## What goes wrong if you get this wrong

**Cutting rot as if it were a torn write.**
A record whose body rotted after it was acknowledged would be cut, along with everything after it.
The broker would start, and the records would be gone with only a log line to show it.

**Refusing every torn tail.**
The opposite mistake is as bad in practice.
Every crash and every power cut would need an operator before the broker could start.
A torn tail is the ordinary result of a crash, and it is repaired with no one involved.

**Trusting a length that failed its checksum.**
A rotted length could point past the end of the file and look like a torn write.
That is the misreading the header checksum prevents, and the break-it exercise in [Segments and the byte format](segments-and-the-byte-format.md) shows it.

## Proving it

The scan's tests are in `crates/server/felix-storage/src/segment/scan/tests.rs`, and recovery's are in `crates/server/felix-storage/src/disk_log/recovery/tests.rs`:

```sh
cargo test -p felix-storage --lib segment::scan::
cargo test -p felix-storage --lib disk_log::recovery::
```

`truncation_at_every_byte_of_a_trailing_record_recovers` cuts the active segment at every byte inside its last record.
After each cut, the log must recover, and a second open must find nothing left to repair.
`interior_payload_corruption_is_a_hard_error` flips one byte in the first record of four, and checks that the scan refuses and names the place.

**Try breaking it.**
In `is_repairable_tail`, make a checksum failure or an offset gap repairable anywhere, with no opt-in:

```rust,broken
CorruptionKind::RecordChecksum { .. } | CorruptionKind::OffsetOutOfOrder { .. } => true,
```

Before you run it, predict what the scan returns for damage in the middle of a segment, now that it no longer refuses.
Run the whole crate's tests:

```sh
cargo test -p felix-storage --lib
```

Twelve tests fail, in the scan, in recovery's plan, and in `felixctl data inspect`.
`interior_payload_corruption_is_a_hard_error` fails because the scan now returns a repair instead of an error.
Its output ends with the cut the broker would have made:

```text
torn_tail: Some(TornTail { position: 32, discarded_bytes: 148, cause: RecordChecksum { ... } })
```

Position 32 is the end of the segment header.
The broker would have cut all four records, three of them intact, and started as if the shard were empty.
Revert the change when you are done.

**What an operator would see.** The same as for a real torn tail: a warning in the broker's log, and `felix_storage_recovery_truncated_bytes` rising. A real torn tail is part of one record.
This cut would be most of a segment.

## Further reading

- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Recovery": the properties, a failed fsync, and the power-loss tests.
- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md), "What recovery may repair": every repairable shape, in full.
- [A broker will not start, or will not open a shard](https://docs.getfelix.dev/deployment/diagnosing/#a-broker-will-not-start-or-will-not-open-a-shard): reading `felixctl data inspect`, and what to do.

## What comes next

Recovery rebuilt the active segment's index from its scan, and any sealed index that did not match.
[Indexes and the read path](indexes-and-the-read-path.md), the next chapter, shows how a read uses an index, and why one can always be thrown away and rebuilt.
