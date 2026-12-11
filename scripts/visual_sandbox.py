#!/usr/bin/env python3
"""Linux offline inference namespace launcher; root-owned, non-secret config.

The persistent worker can read only its runtime, model and preview cache, not
the database/state, originals, source trees, parent /proc or the network.
Actual namespace/runtime acceptance must run on Linux.
"""
import json
import os
from pathlib import Path
import sys


def command(arguments, config):
    if len(arguments)<4 or arguments[0]!="-u":
        raise ValueError("Expected the supervised visual-worker invocation")
    worker=Path(arguments[1]).resolve()
    if worker.name!="visual-worker.py" or not worker.is_file():
        raise ValueError("Invalid worker script")
    args=list(arguments[2:])
    model=Path(args[args.index("--model")+1])
    model=model.resolve()
    runtime=Path(config["python"])
    venv=runtime.parent.parent
    cache=Path(config["cache"])
    if not runtime.is_absolute() or not runtime.is_file() or runtime.parent.name!="bin" or not (venv/"pyvenv.cfg").is_file():
        raise ValueError("Use an isolated Python virtual environment")
    if venv.resolve()!=venv or cache.resolve()!=cache or not cache.is_dir():
        raise ValueError("Use canonical runtime/cache paths")
    if not (model/"visual-model.json").is_file():
        raise ValueError("Verified model artifact missing")
    for a,b in [(venv,cache),(venv,model),(cache,model)]:
        if a.is_relative_to(b) or b.is_relative_to(a):raise ValueError("Sandbox mounts must not overlap")
    if any(p in [Path("/"),Path("/etc"),Path("/var"),Path("/opt")] for p in [venv,cache,model]):
        raise ValueError("Do not mount broad host directories")
    args[args.index("--model")+1]=str(model)
    result=["/usr/bin/bwrap","--unshare-all","--die-with-parent","--new-session",
            "--cap-drop","ALL","--clearenv","--setenv","PATH","/usr/bin:/bin",
            "--setenv","HOME","/tmp","--setenv","HF_HUB_OFFLINE","1",
            "--setenv","TRANSFORMERS_OFFLINE","1","--setenv","HF_HUB_DISABLE_TELEMETRY","1",
            "--ro-bind","/usr","/usr","--proc","/proc","--dev","/dev","--tmpfs","/tmp"]
    for library in ["/lib","/lib64","/etc/ld.so.cache","/etc/passwd","/etc/group"]:
        if Path(library).exists():result+=["--ro-bind",library,library]
    for root in [venv,model,cache]:result+=["--ro-bind",str(root),str(root)]
    result+=["--ro-bind",str(worker),"/app/visual-worker.py","--",
             str(runtime),"-u","/app/visual-worker.py",*args]
    return result


if __name__=="__main__":
    try:
        config=json.loads(Path("/etc/photos-visual-sandbox.json").read_text())
        argv=command(sys.argv[1:],config)
        os.execv(argv[0],argv)
    except (OSError,ValueError,KeyError,IndexError):
        print("Visual sandbox unavailable or configuration refused; no unsandboxed fallback",file=sys.stderr)
        sys.exit(78)
