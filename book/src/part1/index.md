# Part 1: The model

Before the code, a way to think about Felix.
This part says what Felix is for, and the kind of distributed system it is.
It then shows the idea the rest of the book returns to: one kind of log, read in many ways.
It then gives a map of the code, so that later parts can point at a crate and you know where you are.
It ends with the design rules the rest of the book applies.

Read this part first.
The later parts assume its vocabulary: shards, terms, majorities, leases and projections.
If you already know Raft and quorum systems, skim chapter 1.2 for how Felix uses them, and read the rest.

| Chapter | The question it answers |
| --- | --- |
| [1.1 What Felix is for](what-felix-is-for.md) | What problem does Felix solve, and what does a running cluster look like? |
| [1.2 The kind of system Felix is](distributed-systems-primer.md) | What kind of distributed system is Felix, and which ideas from the field does the book lean on? |
| [1.3 Keys and shards](keys-and-shards.md) | How does a record find its shard, and how can a stream grow without moving most of its keys? |
| [1.4 One kind of log, many semantics](one-log.md) | How can a stream, a cache and a queue all be built from the same kind of log? |
| [1.5 A map of the code](code-map.md) | Which crate owns which behaviour, and why is the broker logic separate from the process? |
| [1.6 The design rules](design-rules.md) | Which few rules does Felix's design keep coming back to? |
