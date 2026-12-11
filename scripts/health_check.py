#!/usr/bin/env python3
"""Read-only monitor; no tokens in argv/URLs/logs and no redirects with credentials."""
import argparse
import json
from pathlib import Path
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def problems(report, max_backup_age, now=None):
    issues=[]
    if not report.get("ok"):
        issues.append("Storage, cache, source availability or background jobs need attention")
    completed=report.get("last_full_snapshot_at")
    if completed is None or (now or time.time())-completed>max_backup_age:
        issues.append("No recent full application snapshot recorded")
    return issues


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url",required=True)
    parser.add_argument("--token-file",type=Path,required=True)
    parser.add_argument("--max-backup-age-hours",type=float,default=36)
    args=parser.parse_args()
    url=urllib.parse.urlsplit(args.url)
    if url.username or url.password or url.query or url.fragment:
        parser.error("Use an origin URL, with no credentials/query/fragment")
    if url.scheme!="https" and not (url.scheme=="http" and url.hostname in ["127.0.0.1","::1","localhost"]):
        parser.error("HTTPS is required except on loopback")
    info=args.token_file.stat()
    if info.st_mode & (stat.S_IRWXG|stat.S_IRWXO):
        parser.error("Token file must be private (chmod 600)")
    token=args.token_file.read_text().strip()
    opener=urllib.request.build_opener(NoRedirect())
    try:
        base=args.url.rstrip("/")
        for path,authenticated in [("/api/v1/ready",False),("/api/v1/ops",True)]:
            request=urllib.request.Request(base+path,headers={"Authorization":"Bearer "+token} if authenticated else {})
            with opener.open(request,timeout=10) as response:
                report=json.load(response)
        issues=problems(report,args.max_backup_age_hours*3600)
        print(json.dumps({"ok":not issues,"issues":issues,"independent_backup_verified":False}))
        return 1 if issues else 0
    except (OSError,ValueError,urllib.error.HTTPError):
        print(json.dumps({"ok":False,"issues":["Service readiness/operations check failed; verify connectivity and credentials"]}))
        return 2


if __name__=="__main__":
    sys.exit(main())
