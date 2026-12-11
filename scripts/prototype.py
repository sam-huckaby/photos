#!/usr/bin/env python3
"""Run the PostgreSQL prototype using separate data; never opens legacy SQLite."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import time
import urllib.request
from postgres import ensure
ROOT = Path(__file__).resolve().parents[1]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--port", type=int, default=8088)
    args = parser.parse_args()
    os.chdir(ROOT)
    environment = os.environ | ensure() | {"PHOTOS_DATABASE_SCHEMA":"prototype"}
    if not args.no_build:
        cargo = shutil.which("cargo") or str(Path.home()/".cargo/bin/cargo")
        subprocess.run([cargo,"build"],check=True)
        subprocess.run(["npm","ci","--prefix","web"],check=True)
        subprocess.run(["npm","run","build","--prefix","web"],check=True)
    data = ROOT/"data/prototype"
    data.mkdir(exist_ok=True);data.chmod(0o700)
    access = data/"access.json"
    if access.exists():
        account=json.loads(access.read_text())
    else:
        account={"email":"demo@photos.local","password":secrets.token_urlsafe(24)}
        fd=os.open(access,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"w") as stream:json.dump(account,stream)
    bootstrap=secrets.token_urlsafe(32)
    common=[str(ROOT/"target/debug/photos"),"--data",str(data/"state"),"--originals",str(data/"originals"),"--cache",str(data/"cache"),"--reserve-bytes","1073741824"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
    def api(path,body=None,token=None):
        headers={"Content-Type":"application/json"}
        if token:headers["Authorization"]="Bearer "+token
        req=urllib.request.Request(f"http://127.0.0.1:{port}/api/v1{path}",headers=headers,data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req,timeout=10) as response:return json.load(response)
    log=(data/"setup.log").open("a")
    child=subprocess.Popen(common+["serve","--bind",f"127.0.0.1:{port}"],env=environment|{"PHOTOS_BOOTSTRAP_TOKEN":bootstrap},stdout=log,stderr=log)
    try:
        for _ in range(100):
            if child.poll() is not None:raise RuntimeError("Prototype setup server failed; see data/prototype/setup.log")
            try:health=api("/health");break
            except OSError:time.sleep(.1)
        else:raise RuntimeError("Prototype startup timeout")
        if not health["initialized"]:api("/auth/bootstrap",account|{"name":"Demo","bootstrap_token":bootstrap})
        token=api("/auth/login",account)["token"]
        library=api("/libraries",token=token)[0]["id"]
    finally:
        child.send_signal(signal.SIGINT);child.wait(timeout=10);log.close()
    marker=data/"import.json"
    if marker.exists():inventory=json.loads(marker.read_text())
    else:
        result=subprocess.run(common+["import","inspect",str(ROOT/"demo-media")],env=environment,check=True,text=True,capture_output=True)
        inventory=json.loads(result.stdout);marker.write_text(json.dumps(inventory))
    subprocess.run(common+["import","adopt",inventory["id"],"--library",library,"--retry"],env=environment,check=True,stdout=subprocess.DEVNULL)
    subprocess.run(common+["import","verify",inventory["id"]],env=environment,check=True)
    print(f"PostgreSQL prototype ready. Credentials: {access}")
    if args.serve:
        os.execve(common[0],common+["serve","--bind",f"127.0.0.1:{args.port}"],environment)
if __name__=="__main__":main()
