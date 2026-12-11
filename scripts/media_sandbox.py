#!/usr/bin/env python3
"""Linux bubblewrap adapter: only one read-only input and an optional cache output.

Selected via PATH wrappers in the service example. Fails closed if bwrap fails;
there is no unsandboxed fallback. Linux acceptance is a separate server gate.
"""
import os
from pathlib import Path
import sys


def command(tool, arguments, environment):
    if tool not in ["ffmpeg","ffprobe"]:
        raise ValueError("Unsupported parser")
    args=list(arguments)
    result=["/usr/bin/bwrap","--unshare-all","--die-with-parent","--new-session",
            "--cap-drop","ALL","--clearenv","--setenv","PATH","/usr/bin:/bin",
            "--setenv","HOME","/tmp","--ro-bind","/usr","/usr",
            "--proc","/proc","--dev","/dev","--tmpfs","/tmp"]
    for library in ["/lib","/lib64","/etc/ld.so.cache"]:
        if Path(library).exists():
            result+=["--ro-bind",library,library]
    if args!=["-version"]:
        position=len(args)-1 if tool=="ffprobe" else args.index("-i")+1
        source=Path(args[position])
        if not source.is_absolute() or source.resolve()!=source or not source.is_file():
            raise ValueError("Expected a canonical input file")
        approved=[environment.get("PHOTOS_ORIGINALS",""),environment.get("PHOTOS_CACHE","")]
        approved+=environment.get("PHOTOS_INGEST_ROOTS","").split(":")
        if not any(source.is_relative_to(Path(root).resolve()) for root in approved if root):
            raise ValueError("Input outside approved storage")
        result+=["--ro-bind",str(source),"/input/media"]
        args[position]="/input/media"
        if tool=="ffmpeg" and args[-1]!="pipe:1":
            target=Path(args[-1])
            cache=environment.get("PHOTOS_CACHE")
            if not cache or not target.is_absolute() or target.parent.resolve()!=target.parent or not target.is_relative_to(Path(cache).resolve()):
                raise ValueError("Output outside canonical cache")
            if target.is_symlink():
                raise ValueError("Symlinked output refused")
            result+=["--bind",str(target.parent),"/output"]
            args[-1]="/output/"+target.name
    return result+["--","/usr/bin/"+tool,*args]


if __name__=="__main__":
    try:
        argv=command(sys.argv[1],sys.argv[2:],os.environ)
        os.execv(argv[0],argv)
    except (OSError,ValueError,IndexError):
        print("Media sandbox unavailable or request refused; no unsandboxed fallback",file=sys.stderr)
        sys.exit(78)
