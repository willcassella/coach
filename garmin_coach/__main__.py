"""Command line: garmin-coach {serve|sync|check|status|publish|publish-serve|publish-check|profile|mcp}"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import settings


def main() -> None:
    # Logs go to stderr: stdout is reserved for the MCP protocol.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="garmin-coach")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="Sync now, then every GARMIN_SYNC_INTERVAL_HOURS (container default)")
    s = sub.add_parser("sync", help="Run one sync and exit")
    s.add_argument("--days", type=int, help="Only (re)sync the last N days")
    sub.add_parser("check", help="Verify the API key can obtain an access token")
    sub.add_parser("status", help="Show what's in the database")
    pub = sub.add_parser("publish", help="Publish Garmin data to Trilium once and exit")
    pub.add_argument("--days", type=int, help="Publish the last N days (default: resume from the newest day note)")
    pub.add_argument("--start", help="First date (YYYY-MM-DD)")
    pub.add_argument("--end", help="Last date (YYYY-MM-DD, default today)")
    sub.add_parser("publish-serve", help="Publish now, then every PUBLISH_INTERVAL_MINUTES (garmin-sync container)")
    sub.add_parser("publish-check", help="Check Trilium + Garmin credentials and the configured notes (no writes)")
    sub.add_parser("profile", help="Print the athlete profile as the coach will see it")
    sub.add_parser("mcp", help="Run the MCP server on stdio (used by Claude Desktop)")
    args = p.parse_args()

    if args.cmd == "serve":
        from .sync import sync_forever
        sync_forever(settings)
    elif args.cmd == "sync":
        from .sync import sync_once
        print(json.dumps(sync_once(settings, args.days), indent=2))
    elif args.cmd == "check":
        from .api import GarminPersonalApi
        GarminPersonalApi(settings.api_key(), settings.base_url).check()
        print("OK - Garmin accepted the API key.")
    elif args.cmd == "status":
        from . import db, queries
        conn = db.connect(settings.db_path)
        print(json.dumps(queries.data_status(conn), indent=2))
    elif args.cmd == "publish":
        from datetime import date
        from .publish import publish_once
        res = publish_once(settings, date.fromisoformat(args.start) if args.start else None,
                           date.fromisoformat(args.end) if args.end else None, args.days)
        print(json.dumps(res, indent=2))
    elif args.cmd == "publish-serve":
        from .publish import serve
        serve(settings)
    elif args.cmd == "publish-check":
        from .publish import check
        print(json.dumps(check(settings), indent=2))
    elif args.cmd == "profile":
        from .profile_source import load_profile
        res = load_profile(settings.profile_url_file, settings.profile_path)
        print(f"source: {res['source']}", file=sys.stderr)
        if res.get("warning"):
            print(f"warning: {res['warning']}", file=sys.stderr)
        print(res["text"] or "")
    elif args.cmd == "mcp":
        logging.getLogger().setLevel(logging.WARNING)
        from .mcp_server import main as run
        run()


if __name__ == "__main__":
    main()
