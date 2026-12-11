#!/usr/bin/env python3
"""Manage only this project's loopback PostgreSQL cluster; never a system service."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import urllib.parse
ROOT = Path(__file__).resolve().parents[1]
def connection_environment(url):
    parsed=urllib.parse.urlsplit(url)
    return {"PGHOST":parsed.hostname or "127.0.0.1","PGPORT":str(parsed.port or 5432),
        "PGUSER":urllib.parse.unquote(parsed.username or ""),"PGPASSWORD":urllib.parse.unquote(parsed.password or ""),
        "PGDATABASE":parsed.path.lstrip("/")}

def binaries():
    configured = os.environ.get("PHOTOS_PG_BIN")
    candidates = [Path(configured)] if configured else [
        Path("/opt/homebrew/opt/postgresql@18/bin"), Path("/usr/lib/postgresql/18/bin"),
        Path("/usr/lib/postgresql/17/bin")]
    if shutil.which("pg_ctl"):
        candidates.insert(0, Path(shutil.which("pg_ctl")).parent)
    for candidate in candidates:
        if (candidate / "pg_ctl").exists():
            return candidate
    raise RuntimeError("Install PostgreSQL 18 and pgvector, or set PHOTOS_PG_BIN")

def ensure():
    directory = ROOT / "data/postgres"
    directory.mkdir(parents=True, exist_ok=True); directory.chmod(0o700)
    bin_dir = binaries()
    connection = directory / "connection.json"
    if connection.exists():
        config = json.loads(connection.read_text())
    else:
        config = {"password": secrets.token_urlsafe(32), "port": 54329, "user": "photosdev"}
        fd = os.open(connection, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(config, stream)
    cluster = directory / "cluster"
    password_file = directory / "bootstrap-password"
    if not (cluster / "PG_VERSION").exists():
        fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(config["password"])
        try:
            subprocess.run([str(bin_dir / "initdb"), "-D", str(cluster), "--encoding=UTF8", "--locale=C",
                "--username", config["user"], "--auth-local=trust", "--auth-host=scram-sha-256",
                "--pwfile", str(password_file)], check=True, stdout=subprocess.DEVNULL)
        finally:
            password_file.unlink()
        with (cluster / "postgresql.conf").open("a") as stream:
            stream.write(f"\nlisten_addresses='127.0.0.1'\nport={config['port']}\n"
                f"unix_socket_directories='{directory}'\nshared_buffers='64MB'\nwork_mem='2MB'\nmax_connections=60\n")
    running = subprocess.run([str(bin_dir / "pg_ctl"), "-D", str(cluster), "status"], capture_output=True).returncode == 0
    if not running:
        subprocess.run([str(bin_dir / "pg_ctl"), "-D", str(cluster), "-l", str(directory / "postgres.log"),
            "-w", "-t", "30", "start"], check=True, stdout=subprocess.DEVNULL)
    url = f"postgresql://{config['user']}:{urllib.parse.quote(config['password'])}@127.0.0.1:{config['port']}/postgres"
    env = os.environ | {"PGDATABASE": "postgres","PGHOST":"127.0.0.1","PGPORT":str(config["port"]),
        "PGUSER":config["user"],"PGPASSWORD":config["password"]}
    subprocess.run([str(bin_dir / "psql"), "-X", "-v", "ON_ERROR_STOP=1", "-c",
        "CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public"], env=env, check=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return {"PHOTOS_DATABASE_URL": url, "PHOTOS_TEST_DATABASE_URL": url, "PHOTOS_PG_BIN": str(bin_dir)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop"])
    args = parser.parse_args()
    if args.action == "start":
        ensure(); print("Project PostgreSQL ready on loopback port 54329. Credentials stay under ignored data/postgres/.")
    else:
        subprocess.run([str(binaries() / "pg_ctl"), "-D", str(ROOT / "data/postgres/cluster"),
            "-m", "fast", "-w", "stop"], check=True)
if __name__ == "__main__":
    main()
