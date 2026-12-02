//! Resume a prefix watch of a one-shard cache, and print each change.
//!
//! Usage: watch-a-prefix CACHE PREFIX FROM COUNT
//!
//! FROM is the first offset not yet seen. The program stops after COUNT
//! changes.
//!
//! The connection comes from three files in the current directory: lab.conf
//! (tenant, namespace and the broker addresses, one per line), token.jwt and
//! brokers.pem.

use std::net::SocketAddr;
use std::sync::Arc;

use anyhow::{Context, Result, bail};
use felix_client::{CacheWatchFilter, CacheWatchItem, Client, ClientConfig, quic_client_config, root_store_from_pem_file};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [cache, prefix, from, count] = args.as_slice() else {
        bail!("usage: CACHE PREFIX FROM COUNT");
    };
    let from: u64 = from.parse().context("FROM")?;
    let count: usize = count.parse().context("COUNT")?;

    let conf = std::fs::read_to_string("lab.conf").context("read lab.conf")?;
    let mut lines = conf.lines();
    let tenant = lines.next().context("lab.conf: tenant")?.to_string();
    let namespace = lines.next().context("lab.conf: namespace")?.to_string();
    let brokers = lines
        .map(|line| line.parse::<SocketAddr>().context("broker address"))
        .collect::<Result<Vec<_>>>()?;
    let token = std::fs::read_to_string("token.jwt")?.trim().to_string();
    let roots = root_store_from_pem_file("brokers.pem")?;

    let mut config = ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
    config.auth_tenant_id = Some(tenant.clone());
    config.auth_token = Some(token);
    let client = Arc::new(Client::connect(&brokers, "localhost", config).await?);

    let filter = CacheWatchFilter::Prefix(prefix.clone());
    let mut watch = client
        .watch_cache(&tenant, &namespace, cache, filter, Some(from))
        .await?;
    println!("resumed from {from}, resnapshot: {}", watch.resnapshot());

    for _ in 0..count {
        match watch.recv().await.context("the watch ended")? {
            CacheWatchItem::Change(change) => {
                let value = match &change.value {
                    Some(value) => String::from_utf8_lossy(value).into_owned(),
                    None => "(deleted)".to_string(),
                };
                println!("offset {}\t{}\t{value}", change.offset, change.key);
            }
            other => bail!("the broker ended the watch: {other:?}"),
        }
    }
    Ok(())
}
