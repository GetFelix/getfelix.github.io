# Part 10: Running it

The earlier parts explained mechanisms, but when you run a cluster you start from the other end, with a task you have to get done.
So this part is written for operators, and each chapter takes one of their tasks and ties every step to the chapter that explains why it works.
Between them they cover how a broker starts and stops, what it reports, how to find out what is wrong, how to upgrade, how to add and remove brokers, how to back up and restore, and how to size a cluster.

For the commands and settings themselves, the reference is Felix's [deployment docs](https://docs.getfelix.dev/deployment/production/), and what you will find here is what those commands rest on.
Each chapter stands on its own, so you can read just the one for the task in hand.
If you won't be running a cluster, you can skip this part.

| Chapter | The question it answers |
| --- | --- |
| [10.1 Configuration, startup and shutdown](configuration-and-lifecycle.md) | What does a broker need to start, and how does it stop without losing anything? |
| [10.2 Observability](observability.md) | Which metrics tell you the rules in this book are holding? |
| [10.3 Diagnosing and inspecting](diagnosing.md) | How do you find out what is wrong with a broker or a shard? |
| [10.4 Upgrades and fleet features](upgrades.md) | How does a cluster move to a new release, and what can never be rolled back? |
| [10.5 Scaling and moving shards](scaling-and-moving-shards.md) | How do you add, drain and remove brokers, and move a shard by hand? |
| [10.6 Backup, restore and disaster recovery](backup-and-restore.md) | How do you take a backup of a cluster, and bring it back? |
| [10.7 Sizing and capacity](sizing.md) | How big should a broker be, and how many shards can it hold? |
