# Part 3: The storage engine

Every log in Felix is kept by one storage engine: a log-structured segment store with no separate write-ahead log.
This part goes down to the bytes on disk, and to the rules that let a broker trust them after a crash.

Each shard of a durable stream keeps its Raft log in this same store, so everything here applies to every durable stream.
Read chapter 3.1 first, because the others refer to its layout. The rest can be read in any order.

| Chapter | The question it answers |
| --- | --- |
| [3.1 Segments and the byte format](segments-and-the-byte-format.md) | What exactly is on disk, byte by byte? |
| [3.2 Recovery](recovery.md) | Why is a torn tail repaired but interior corruption fatal? |
| [3.3 Indexes and the read path](indexes-and-the-read-path.md) | How does a read find a record, and why is it safe never to trust an index file? |
| [3.4 Retention and trimming](retention-and-trimming.md) | How do old records go away without breaking readers? |
| [3.5 When a flush fails](when-a-flush-fails.md) | Why does one failed fsync stop a log for good? |
