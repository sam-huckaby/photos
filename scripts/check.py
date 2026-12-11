#!/usr/bin/env python3
"""Run real PostgreSQL tests against isolated per-test schemas."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from postgres import ensure,connection_environment
import secrets
import urllib.parse
root = Path(__file__).resolve().parents[1]
cargo = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")
base=ensure()
database="photos_test_"+secrets.token_hex(12)
psql=str(Path(base["PHOTOS_PG_BIN"])/"psql")
admin=os.environ|connection_environment(base["PHOTOS_DATABASE_URL"])
subprocess.run([psql,"-X","-v","ON_ERROR_STOP=1","-c",f'CREATE DATABASE "{database}"'],env=admin,check=True,stdout=subprocess.DEVNULL)
parsed=urllib.parse.urlsplit(base["PHOTOS_DATABASE_URL"])
test_url=urllib.parse.urlunsplit(parsed._replace(path="/"+database))
environment=os.environ|base|{"RUST_TEST_THREADS":"4","PHOTOS_TEST_DATABASE_URL":test_url}
try:
    subprocess.run([psql,"-X","-v","ON_ERROR_STOP=1","-c","CREATE EXTENSION vector"],env=admin|{"PGDATABASE":database},check=True,stdout=subprocess.DEVNULL)
    result=subprocess.call([cargo,"test",*sys.argv[1:]],cwd=root,env=environment)
finally:
    subprocess.run([psql,"-X","-c",f'DROP DATABASE "{database}" WITH (FORCE)'],env=admin,check=True,stdout=subprocess.DEVNULL)
raise SystemExit(result)
