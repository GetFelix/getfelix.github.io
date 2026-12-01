# G. Files on disk

What a broker keeps under `FELIX_DURABLE_STORAGE_DIR`, for a cluster on per-shard Raft.
[Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md) gives each file's exact layout.
Never edit, move or delete one of these files by hand.
[Recovery](../part3/recovery.md) explains why.

## The data directory

These sit at the root, beside the shard directories.
The table leaves out the markers a broker writes once and only checks at startup, which the format document lists.

| File or directory | What it holds |
| --- | --- |
| `storage-id` | This data directory's identity. A new one makes every copy on it start as a new member. |
| `run-state` | Whether the last run stopped cleanly. |
| `registration` | The node incarnation of the last registration with the control plane. |
| `controlplane.view` | What the control plane last said about this node's shards. |
| `copy-trust` | Which copies a leader vouched for since the identity last changed. |
| `vouched-unsynced` | Present once a copy here has counted a record before its fsync. It is never removed. |
| `run-token` | This run's token, which the run witness outside the directory names. |
| `.kept/` | Shard directories a copy rotation moved aside, by copy id. Each holds a `rotated-by` file that says why. |
| `.deleted/` | Directories of deleted streams, waiting to be removed. |
| `.streams/` | Which incarnation of each stream this broker holds. |

## A shard's directory

One per shard copy, named from the tenant, namespace, stream and shard, plus a hash of the exact names.
A stream created again under the same name gets a new incarnation, and its directories add it to the name.
A cache shard's directory is named the same way and sits under `caches/`.

| File | What it holds | Chapter |
| --- | --- | --- |
| `<id>.log` | A segment: a 32-byte header, then records. `<id>` is the segment id, 20 digits. | [3.1](../part3/segments-and-the-byte-format.md) |
| `<id>.index` | The segment's sparse index. Never trusted, and rebuilt when it does not match. | [3.1](../part3/segments-and-the-byte-format.md#the-index) |
| `<id>.gen` | Where a sealed version 9 segment's first and last known generations sit | [3.1](../part3/segments-and-the-byte-format.md#the-index) |
| `durable.mark` | How far the active segment had been synced | [3.2](../part3/recovery.md#two-more-proofs) |
| `poisoned` | Only after a failed fsync: the last point a sync reached, and the run's fsync mode | |
| `ballot` | The Raft vote: the term, the leader voted for, and whether it is committed | |
| `replica` | The accepted generation and the commit offset | |
| `epochs` | Where each generation began | |
| `engine` | Which engine writes the directory: the one line `raft` | |
| `raft-copy` | This copy's id in its shard's Raft group | |
| `raft-purged` | The Raft log's last purged entry | |
| `raft-reserved` | The index this copy reserved before its first write | |
| `raft-epoch` | The copy's group epoch, once a re-form started one | |
| `raft-stopped` | The group epoch a re-form stopped this copy in. No member opens on the directory while the copy is still at that epoch. | |
| `raft-snapshot` | The Raft group's snapshot. A cache shard's holds its keys, values and counter sums. | |
| `raft-floor` | A floor a purge snapshot carried in | |
| `producers` | A snapshot of idempotent producers' places, taken at a rollover | |
| `head` | Trim records' head entries | |
| `rewind-pending` | A reset or truncation a crash cut short, finished at the next open | |
| `offload.manifest` | Segments copied to the object store, once offload has run | |

A file appears only once something needs it.
A new shard's directory holds its first segment, its index and its durable mark, plus the Raft files its group writes.
