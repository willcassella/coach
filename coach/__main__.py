"""Command line: coach {sync-activities|sync-check|profile|mcp}"""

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
    p = argparse.ArgumentParser(prog="coach")
    sub = p.add_subparsers(dest="cmd", required=True)
    sa = sub.add_parser("sync-activities", help="Sync day/activity notes in Trilium (pull from Garmin with --pull-garmin, then re-render)")
    sa.add_argument("--pull-garmin", action="store_true",
                    help="Download Garmin's data for the range and store it on the notes (creating them as "
                         "needed). Without it, nothing is sent to Garmin.")
    sa.add_argument("--force-pull", action="store_true",
                    help="With a pull flag: re-download every activity file and rewrite stored summaries "
                         "that differ from Garmin's")
    sa.add_argument("--force-render", action="store_true",
                    help="Re-render every note in the range, whatever its render stamp")
    sa.add_argument("--days", type=int, help="The last N days, ending today or at --end")
    sa.add_argument("--start", help="First date (YYYY-MM-DD); give --start or --days")
    sa.add_argument("--end", help="Last date (YYYY-MM-DD, default today)")
    sub.add_parser("sync-check", help="Check Trilium + Garmin credentials and the configured notes (no writes)")
    sub.add_parser("profile", help="Print the athlete profile as the coach will see it")
    sub.add_parser("mcp", help="Run the MCP server on stdio (used by Claude Desktop)")
    args = p.parse_args()

    if args.cmd == "sync-activities":
        if not (args.days or args.start):
            sa.error("give a range: --days N or --start YYYY-MM-DD")
        if args.force_pull and not args.pull_garmin:
            sa.error("--force-pull needs a pull flag (--pull-garmin)")
        from datetime import date
        from .sync import sync_activities
        print(json.dumps(sync_activities(settings, start=date.fromisoformat(args.start) if args.start else None,
                                         end=date.fromisoformat(args.end) if args.end else None,
                                         days=args.days, pull_garmin=args.pull_garmin,
                                         force_pull=args.force_pull, force_render=args.force_render),
                         indent=2))
    elif args.cmd == "sync-check":
        from .sync import check
        print(json.dumps(check(settings), indent=2))
    elif args.cmd == "profile":
        from .trilium.profile import load_profile
        res = load_profile(settings)
        print(f"source: {res['source']} ({res.get('title')})", file=sys.stderr)
        if res.get("warning"):
            print(f"warning: {res['warning']}", file=sys.stderr)
        print(res["text"] or "")
    elif args.cmd == "mcp":
        logging.getLogger().setLevel(logging.WARNING)
        from .mcp_server import main as run
        run()


if __name__ == "__main__":
    main()
