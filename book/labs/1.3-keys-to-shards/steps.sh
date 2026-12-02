# Lab for chapter 1.3, Keys and shards.
# Run after "Running the labs" in the book's introduction, with the cluster
# started as `felix-cluster up --nodes 1 --shards 4`: `orders` has four shards.

# ANCHOR: info
felixctl stream info orders
# ANCHOR_END: info

# ANCHOR: mapping
felixctl topology orders | head -n 1
# ANCHOR_END: mapping

# ANCHOR: publish-keyed
for key in device-1 device-2 device-3 device-4 device-5 device-6; do
  felixctl pub orders --key "$key" "$key first"
  felixctl pub orders --key "$key" "$key second"
done
# ANCHOR_END: publish-keyed

# ANCHOR: publish-unkeyed
felixctl pub orders 'no key one'
felixctl pub orders 'no key two'
# ANCHOR_END: publish-unkeyed

# ANCHOR: read
felixctl sub orders --from earliest --format offsets --count 15 | sort -t "$(printf '\t')" -k3
# ANCHOR_END: read
