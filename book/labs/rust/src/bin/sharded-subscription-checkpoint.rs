//! Read every shard of a stream, and save one offset per shard to a file.
//! If the file already exists, resume from it.
//!
//! Usage: sharded-subscription-checkpoint TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER CHECKPOINT MAX
//!
//! Stops after MAX records, or when no record has arrived for three seconds.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result};
use felix_client::{
    Client, ClientConfig, ShardEvent, ShardOffsets, StartPosition, quic_client_config,
    root_store_from_pem_file,
};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [tenant, ns, stream, token_file, ca_file, broker, checkpoint, max] = args.as_slice() else {
        anyhow::bail!("usage: TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER CHECKPOINT MAX");
    };
    let broker: SocketAddr = broker.parse().context("broker address")?;
    let max: usize = max.parse().context("MAX")?;
    let roots = root_store_from_pem_file(ca_file)?;
    let mut config =
        ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
    config.auth_tenant_id = Some(tenant.clone());
    config.auth_token = Some(std::fs::read_to_string(token_file)?.trim().to_string());
    // One entry broker. A shard it cannot serve answers with a redirect.
    let client = Arc::new(Client::connect(&[broker], "localhost", config).await?);

    // A shard with no saved offset starts at the beginning of its log.
    let start = Some(StartPosition::Earliest);
    let mut sub = match std::fs::read_to_string(checkpoint) {
        Ok(saved) => {
            let offsets = parse(&saved)?;
            let sub = client
                .resubscribe_sharded(tenant, ns, stream, offsets.clone(), start)
                .await?;
            for shard in 0..sub.shards() {
                match offsets.get(&shard) {
                    Some(last) => println!("resume shard {shard} after offset {last}"),
                    None => println!("resume shard {shard} from earliest, nothing saved"),
                }
            }
            sub
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            let sub = client.subscribe_sharded(tenant, ns, stream, start).await?;
            println!("subscribed to {} shards from earliest", sub.shards());
            sub
        }
        Err(e) => return Err(e.into()),
    };

    let mut read = 0;
    while read < max {
        let Ok(item) = tokio::time::timeout(Duration::from_secs(3), sub.next()).await else {
            break;
        };
        match item.context("every shard's task ended")? {
            ShardEvent::Record { shard, event } => {
                let offset = event.offset.context("a durable stream has offsets")?;
                println!(
                    "shard {shard} offset {offset} {}",
                    String::from_utf8_lossy(&event.payload)
                );
                read += 1;
            }
            // A lost, moved or recovered shard is an item too: show it.
            other => println!("{other:?}"),
        }
    }

    // The positions cover what `next` handed out, so save them after handling.
    let positions = sub.positions();
    let lines: String = positions.iter().map(|(s, o)| format!("{s} {o}\n")).collect();
    std::fs::write(checkpoint, lines)?;
    println!("read {read} records, saved offsets for {} shards", positions.len());
    Ok(())
}

/// One `shard offset` pair per line.
fn parse(saved: &str) -> Result<ShardOffsets> {
    saved
        .lines()
        .map(|line| {
            let (shard, offset) = line.split_once(' ').context("bad checkpoint line")?;
            Ok((shard.parse()?, offset.parse()?))
        })
        .collect()
}
