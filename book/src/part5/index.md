# Part 5: Many brokers

One broker is a log engine with a network in front of it.
Many brokers need agreement: where each shard's copies live, which copy leads, and what happens when a broker or a disk is lost.
Felix runs one Raft group per shard, and this part builds that group up from the storage engine of Part 3.

It starts with the control plane, which says where copies live and little else.
Chapters 5.2 to 5.5 are the group at work: its log, who may write, who may read, and how a member that fell behind catches up.
Chapters 5.6 and 5.7 are what happens when a copy, or a majority of copies, can no longer be trusted.
Chapter 5.8 is the changes a healthy group makes, and 5.9 is how a broker affords thousands of groups.
The last chapter says why Felix is built this way.

Read 5.1 to 5.3 in order.
After that the chapters stand more on their own, and each links the ones it relies on.

| Chapter | The question it answers |
| --- | --- |
| [5.1 The control plane](the-control-plane.md) | What does the control plane decide, and what does it leave to each shard's group? |
| [5.2 A Raft group on the segment store](a-raft-group-on-the-segment-store.md) | How does openraft sit on top of a Felix log? |
| [5.3 Terms, leases and fences](terms-leases-and-fences.md) | How does Felix make sure two brokers never both accept writes for a shard? |
| [5.4 Reading safely](reading-safely.md) | How far may a broker read, and how does it know its answer is not stale? |
| [5.5 Snapshots and catching up](snapshots-and-catching-up.md) | How does a member that is far behind, or brand new, get the log it missed? |
| [5.6 Storage and copy identity](storage-and-copy-identity.md) | Why does a copy that may have lost data come back as a new member? |
| [5.7 Re-forming a group](re-forming-a-group.md) | What can be done for a shard whose Raft group has lost its majority for good? |
| [5.8 Leadership, membership and moves](leadership-membership-and-moves.md) | How does a shard change leader, or move to another broker? |
| [5.9 Thousands of groups per broker](thousands-of-groups.md) | How does a broker run a Raft group for every shard it holds without drowning in timers? |
| [5.10 Why per-shard Raft](why-per-shard-raft.md) | Why does each shard get its own Raft group? |
