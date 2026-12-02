//! Connect the cluster client to every broker you name, publish keyed records,
//! and print each one's shard and that shard's leader.
//!
//! Usage: cluster-client-routes TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE SEED...

use std::net::SocketAddr;

use anyhow::{Context, Result};
use felix_client::{AckMode, Client, ClientConfig, ShardKind, quic_client_config, root_store_from_pem_file};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [tenant, ns, stream, token_file, ca_file, seeds @ ..] = args.as_slice() else {
        anyhow::bail!("usage: TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE SEED...");
    };
    let seeds: Vec<SocketAddr> = seeds.iter().map(|s| s.parse().context("seed")).collect::<Result<_>>()?;
    let roots = root_store_from_pem_file(ca_file)?;
    let mut config = ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
    config.auth_tenant_id = Some(tenant.clone());
    config.auth_token = Some(std::fs::read_to_string(token_file)?.trim().to_string());

    // Connect to whichever seed answers; the client then asks it for the rest.
    let client = Client::connect(&seeds, "localhost", config).await?;
    println!("seeds {}, endpoints {}", seeds.len(), client.endpoints().await.len());

    // Which broker leads each shard, as the entry broker reports it.
    let entry = client.client().await;
    let owners = entry.shard_owners(tenant, ns, stream, ShardKind::Stream).await?;

    for n in 1..=6 {
        let key = format!("device-{n}");
        let record = (key.clone().into_bytes().into(), format!("{key} reading").into_bytes());
        let report = client.publish_records(tenant, ns, stream, vec![record], AckMode::PerMessage).await;
        let piece = &report.shards[0];
        piece.outcome.as_ref().map_err(|e| anyhow::anyhow!("{key}: {e:#}"))?;
        let leader = &owners[piece.shard as usize];
        println!(
            "{key} -> shard {}, leader {} at {}",
            piece.shard,
            leader.node_id.as_deref().unwrap_or("?"),
            leader.addr.as_deref().unwrap_or("?")
        );
    }
    println!("connections to {} brokers", client.connections_per_node().await.len());
    Ok(())
}
