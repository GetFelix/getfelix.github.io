# Part 7: Clients

An application reaches Felix through a client, and the client does more than send frames.
It finds the broker that leads each shard, keeps publishes in order, and resumes a subscription after a failure.
It also tells the application when an outcome is unknown.
The earlier parts recommended the cluster client many times. This part is what it does.

The chapters describe the Rust client, `felix-client`, which is the one implementation.
The last chapter shows how the Python, Node.js, C and C# clients are built over it.

Read chapters 7.1 and 7.2 first, because the others build on the connection and on routing.
After that, go to the one you need: publishing in 7.3 and 7.4, reading in 7.5 to 7.8.

This part refers to Part 5 for what happens inside a Raft group, and to Part 6 for what happens inside a queue or a cache.

| Chapter | The question it answers |
| --- | --- |
| [7.1 A connection](a-connection.md) | What does a client hold open to one broker, and what happens on it? |
| [7.2 The cluster client](the-cluster-client.md) | How does a client find the right broker for every shard? |
| [7.3 Publishing from a client](publishing-from-a-client.md) | What happens between a publish call and the frame on the wire? |
| [7.4 Unknown outcomes and retries](unknown-outcomes.md) | What should a client do with a publish it never heard back about? |
| [7.5 Subscribing across brokers](subscribing-across-brokers.md) | Where does a subscription go, and how does it survive a leader change? |
| [7.6 Slow consumers](slow-consumers.md) | What happens to a subscription when the application reads slower than records arrive? |
| [7.7 Working a queue](working-a-queue.md) | How does a worker take records from a consumer group, and what happens to them when it fails? |
| [7.8 Caches and watches from a client](cache-and-watches.md) | How does a client read, write and follow a cache that is spread over many brokers? |
| [7.9 Staying authenticated](staying-authenticated.md) | How does a client that runs for weeks keep working when its token lasts fifteen minutes? |
| [7.10 One implementation, several bindings](bindings.md) | How do the Python, Node.js, C and C# clients get the same behaviour as the Rust one? |
