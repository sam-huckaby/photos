use clap::{Parser, Subcommand};
use photos::db as sqlx;
use photos::{api, importer, media, storage, App, Config};
use serde_json::json;
use sqlx::Row;
use std::{net::SocketAddr, path::PathBuf};

#[derive(Parser)]
#[command(version, about = "Private family photo library")]
struct Cli {
    #[arg(long, env = "PHOTOS_VISUAL_MODEL", global = true)]
    visual_model: Option<PathBuf>,
    #[arg(
        long,
        env = "PHOTOS_VISUAL_PYTHON",
        default_value = "python3",
        global = true
    )]
    visual_python: PathBuf,
    #[arg(
        long,
        env = "PHOTOS_VISUAL_WORKER",
        default_value = "scripts/visual-worker.py",
        global = true
    )]
    visual_worker: PathBuf,
    #[arg(
        long,
        env = "PHOTOS_VISUAL_THREADS",
        default_value = "2",
        global = true
    )]
    visual_threads: u32,
    #[arg(
        long,
        env = "PHOTOS_VISUAL_RSS_MIB",
        default_value = "2048",
        global = true
    )]
    visual_rss_mib: u32,
    #[arg(
        long,
        env = "PHOTOS_INGEST_ROOTS",
        value_delimiter = ':',
        global = true
    )]
    ingest_root: Vec<PathBuf>,
    #[arg(long, env = "PHOTOS_DATABASE_URL", global = true)]
    database_url: Option<String>,
    #[arg(
        long,
        env = "PHOTOS_DATABASE_SCHEMA",
        default_value = "photos",
        global = true
    )]
    database_schema: String,
    #[arg(long, env = "PHOTOS_DATA", default_value = "data/state", global = true)]
    data: PathBuf,
    #[arg(
        long,
        env = "PHOTOS_ORIGINALS",
        default_value = "data/originals",
        global = true
    )]
    originals: PathBuf,
    #[arg(
        long,
        env = "PHOTOS_CACHE",
        default_value = "data/cache",
        global = true
    )]
    cache: PathBuf,
    #[arg(
        long,
        env = "PHOTOS_RESERVE_BYTES",
        default_value = "53687091200",
        global = true
    )]
    reserve_bytes: u64,
    #[arg(
        long,
        env = "PHOTOS_CACHE_LIMIT_BYTES",
        default_value = "10737418240",
        global = true
    )]
    cache_limit_bytes: u64,
    #[arg(long, env = "PHOTOS_REQUIRE_MARKER", global = true)]
    require_marker: bool,
    #[command(subcommand)]
    command: Action,
}
#[derive(Subcommand)]
enum Action {
    Serve {
        #[arg(long, default_value = "127.0.0.1:8088")]
        bind: SocketAddr,
        #[arg(long, default_value = "web/dist")]
        web: PathBuf,
    },
    Import {
        #[command(subcommand)]
        action: Import,
    },
    Libraries,
    Process {
        asset: String,
        #[arg(long, default_value = "1")]
        version: i64,
    },
    Transcode {
        asset: String,
    },
    Retention {
        #[arg(long)]
        execute: bool,
    },
    Backup {
        destination: PathBuf,
        #[arg(long)]
        include_originals: bool,
    },
    VerifyOriginals,
    Doctor,
    RebindSource {
        source: String,
        #[arg(long)]
        execute: bool,
    },
    ResetPassword {
        email: String,
    },
    MonitorToken {
        email: String,
        #[arg(long,default_value="30",value_parser=clap::value_parser!(i64).range(1..=90))]
        days: i64,
    },
    InitStorage,
    Restore {
        source: PathBuf,
        #[arg(long, value_name = "SOURCE_ID=/new/empty/root")]
        source_root: Vec<String>,
        #[arg(long)]
        execute: bool,
    },
}
#[derive(Subcommand)]
enum Import {
    Inspect {
        source: PathBuf,
    },
    Stage {
        id: String,
        #[arg(long)]
        safety_copy: PathBuf,
    },
    Adopt {
        id: String,
        #[arg(long)]
        library: String,
        #[arg(long)]
        move_files: bool,
        #[arg(long)]
        retry: bool,
    },
    Verify {
        id: String,
    },
    Status {
        id: String,
    },
    Pair {
        id: String,
        #[arg(long)]
        still: String,
        #[arg(long)]
        motion: String,
    },
}
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "photos=info,tower_http=info".into()),
        )
        .init();
    let cli = Cli::parse();
    if matches!(cli.command, Action::InitStorage) {
        anyhow::ensure!(
            cli.originals.is_dir(),
            "Create and verify the intended storage mount before initialization"
        );
        let marker = cli.originals.join(".photos-library");
        let file = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(marker)?;
        file.sync_all()?;
        println!("Storage marker created");
        return Ok(());
    }
    // Lock before migrations too: an offline command must not upgrade a live server's schema.
    tokio::fs::create_dir_all(&cli.data).await?;
    let lock = std::fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(cli.data.join("process.lock"))?;
    fs2::FileExt::try_lock_exclusive(&lock).map_err(|_| {
        anyhow::anyhow!("Another photos process is running; stop it before CLI maintenance")
    })?;
    let app = App::open(Config {
        database_url: cli.database_url.ok_or_else(|| {
            anyhow::anyhow!("Set PHOTOS_DATABASE_URL; the server now requires PostgreSQL")
        })?,
        database_schema: cli.database_schema,
        data: cli.data,
        originals: cli.originals,
        cache: cli.cache,
        reserve_bytes: cli.reserve_bytes,
        cache_limit_bytes: cli.cache_limit_bytes,
        require_marker: cli.require_marker,
        bootstrap_token: std::env::var("PHOTOS_BOOTSTRAP_TOKEN").ok(),
        ingest_roots: cli.ingest_root,
        visual: cli.visual_model.map(|model| photos::visual::Config {
            model,
            python: cli.visual_python,
            script: cli.visual_worker,
            threads: cli.visual_threads,
            max_rss_mib: cli.visual_rss_mib,
        }),
    })
    .await?;
    let output = match cli.command {
        Action::Serve { bind, web } => {
            let listener = tokio::net::TcpListener::bind(bind).await?;
            let worker = tokio::spawn(media::worker(app.clone()));
            let indexing = tokio::spawn(photos::sources::worker(app.clone()));
            let visual = tokio::spawn(photos::visual::worker(app.clone()));
            let lifecycle = tokio::spawn(photos::libraries::worker(app.clone()));
            tracing::info!(%bind,"photos ready");
            axum::serve(listener, api::router(app.clone(), web))
                .with_graceful_shutdown(async {
                    #[cfg(unix)]
                    {
                        let mut term = tokio::signal::unix::signal(
                            tokio::signal::unix::SignalKind::terminate(),
                        )
                        .expect("install SIGTERM handler");
                        tokio::select! {_=tokio::signal::ctrl_c()=>(),_=term.recv()=>()}
                    }
                    #[cfg(not(unix))]
                    let _ = tokio::signal::ctrl_c().await;
                })
                .await?;
            worker.abort();
            indexing.abort();
            visual.abort();
            lifecycle.abort();
            json!({"status":"stopped"})
        }
        Action::Import { action } => match action {
            Import::Inspect { source } => importer::inspect(&app, &source).await?,
            Import::Stage { id, safety_copy } => importer::stage(&app, &id, &safety_copy).await?,
            Import::Adopt {
                id,
                library,
                move_files,
                retry,
            } => {
                if retry {
                    importer::retry_errors(&app, &id).await?;
                }
                importer::adopt(&app, &id, &library, move_files).await?
            }
            Import::Verify { id } => importer::verify(&app, &id).await?,
            Import::Status { id } => importer::report(&app, &id).await?,
            Import::Pair { id, still, motion } => {
                importer::pair(&app, &id, &still, &motion).await?
            }
        },
        Action::Doctor => photos::ops::report(&app).await?,
        Action::RebindSource { source, execute } => {
            photos::sources::rebind_identity(&app, &source, execute).await?
        }
        Action::MonitorToken { email, days } => {
            let user: Option<String> =
                sqlx::query_scalar("SELECT id FROM users WHERE lower(email)=lower(?) AND admin=1")
                    .bind(email.trim())
                    .fetch_optional(&app.db)
                    .await?;
            photos::auth::issue(
                &app,
                &user.ok_or_else(|| anyhow::anyhow!("Administrator account required"))?,
                "Operations monitor",
                &["ops".into()],
                None,
                None,
                days * 86400,
            )
            .await
            .map_err(|e| anyhow::anyhow!("{}", e.1))?
        }
        Action::ResetPassword { email } => {
            use std::io::Read;
            let mut password = String::new();
            std::io::stdin().take(259).read_to_string(&mut password)?;
            anyhow::ensure!(password.len() <= 258, "Password input too long");
            photos::auth::reset_password(&app, &email, password.trim_end_matches(['\r', '\n']))
                .await
                .map_err(|e| anyhow::anyhow!("{}", e.1))?
        }
        Action::Libraries => {
            let rows = sqlx::query("SELECT id,name,state FROM libraries WHERE state<>'removed'")
                .fetch_all(&app.db)
                .await?;
            json!(rows
                .iter()
                .map(|r| json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name"),"state":r.get::<String,_>("state")}))
                .collect::<Vec<_>>())
        }
        Action::Process { asset, version } => {
            media::process(&app, &asset, version).await?;
            json!({"status":"done"})
        }
        Action::Transcode { asset } => {
            media::transcode(&app, &asset).await?;
            json!({"status":"done"})
        }
        Action::Retention { execute } => {
            anyhow::ensure!(execute,"Retention permanently removes expired resources. Pass --execute after reviewing backup policy.");
            media::retention(&app).await?
        }
        Action::Backup {
            destination,
            include_originals,
        } => photos::backup::create(&app, &destination, include_originals).await?,
        Action::Restore {
            source,
            source_root,
            execute,
        } => {
            anyhow::ensure!(
                execute,
                "Restore requires an empty PostgreSQL schema and --execute"
            );
            let mut mappings = std::collections::BTreeMap::new();
            for item in source_root {
                let (id, path) = item.split_once('=').ok_or_else(|| {
                    anyhow::anyhow!("Use --source-root SOURCE_ID=/new/empty/root")
                })?;
                anyhow::ensure!(
                    mappings
                        .insert(id.to_string(), PathBuf::from(path))
                        .is_none(),
                    "Duplicate source mapping"
                );
            }
            photos::backup::restore_with_sources(&app, &source, &mappings).await?
        }
        Action::VerifyOriginals => {
            app.check_originals().map_err(|e| anyhow::anyhow!(e.1))?;
            let rows = sqlx::query("SELECT id,path,sha256 FROM resources WHERE status='verified'")
                .fetch_all(&app.db)
                .await?;
            let mut failures = vec![];
            for r in &rows {
                let path: String = r.get("path");
                let valid = storage::sha256(std::path::Path::new(&path))
                    .await
                    .map(|h| h == r.get::<String, _>("sha256"))
                    .unwrap_or(false);
                if !valid {
                    failures.push(r.get::<String, _>("id"));
                }
            }
            json!({"checked":rows.len(),"failed_resources":failures,"verified":failures.is_empty()})
        }
        Action::InitStorage => unreachable!(),
    };
    println!("{}", serde_json::to_string_pretty(&output)?);
    Ok(())
}
