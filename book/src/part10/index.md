# Part 10: Running it

The earlier parts explained mechanisms. This part is for the person who runs them.
Each chapter takes one operator's task and ties each step to the chapter that explains why it works.
It covers how a broker starts and stops, what it reports, how to find out what is wrong, how to upgrade, how to add and remove brokers, how to back up and restore, and how to size a cluster.

Felix's [deployment docs](https://docs.getfelix.dev/deployment/production/) are the reference for commands and settings.
These chapters say what the commands rest on.

Each chapter stands on its own, so read the one for the task in hand.
A reader who will not run a cluster can skip this part.

| Chapter | The question it answers |
| --- | --- |
| [10.1 Configuration, startup and shutdown](configuration-and-lifecycle.md) | What does a broker need to start, and how does it stop without losing anything? |
| [10.2 Observability](observability.md) | Which metrics tell you the rules in this book are holding? |
| [10.3 Diagnosing and inspecting](diagnosing.md) | How do you find out what is wrong with a broker or a shard? |
| [10.4 Upgrades and fleet features](upgrades.md) | How does a cluster move to a new release, and what can never be rolled back? |
| [10.5 Scaling and moving shards](scaling-and-moving-shards.md) | How do you add, drain and remove brokers, and move a shard by hand? |
| [10.6 Backup, restore and disaster recovery](backup-and-restore.md) | How do you take a backup of a cluster, and bring it back? |
| [10.7 Sizing and capacity](sizing.md) | How big should a broker be, and how many shards can it hold? |
