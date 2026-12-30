"""Check the MCP servers' tool definitions against mcp.lock.json, and approve changes.

    uv run python scripts/mcp_tools.py check   [--server NAME]          # make check-tools
    uv run python scripts/mcp_tools.py approve [--server NAME] [--yes]  # make approve-tools

Both fetch what each server in MCP_SERVERS (environment or .env) serves now and compare it with
what MCP_TOOLS_LOCK approves. check prints the differences and exits 1 if there are any, for CI.
approve shows the same review, asks, then records what's served. Commit the lock afterwards:
its diff is the second review.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from semantic_agent.settings import get_settings
from semantic_agent.tools import mcp, pinning


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check or approve MCP tool definitions.")
    parser.add_argument("command", choices=["check", "approve"])
    parser.add_argument(
        "--server", action="append", metavar="NAME", help="only this server (repeatable)"
    )
    parser.add_argument("--yes", action="store_true", help="approve without asking")
    return parser.parse_args(argv)


async def run(command: str, only: list[str] | None, yes: bool) -> int:
    settings = get_settings()
    servers = settings.mcp_servers
    if unknown := sorted(set(only or ()) - set(servers)):
        print(f"Not in MCP_SERVERS: {', '.join(unknown)}", file=sys.stderr)
        return 2
    names = only or list(servers)
    if not names:
        print("MCP_SERVERS is empty: there's nothing to check.", file=sys.stderr)
        return 2
    path = settings.mcp_tools_lock
    try:
        approved = pinning.read_lock(path)
    except pinning.LockError as exc:
        print(f"Can't read the lock: {exc}", file=sys.stderr)
        return 2

    drifts: list[pinning.Drift] = []
    unreachable = False
    for name in names:
        try:
            served = await mcp.fetch(servers[name])
        except Exception as exc:
            print(f"{name}: can't fetch its tools from {servers[name].url}: {exc}")
            unreachable = True
            continue
        drift = pinning.Drift(name, served, approved.get(name))
        if drift:
            drifts.append(drift)
            print(pinning.review(drift))
        else:
            print(f"{name}: matches {path} ({len(served.tools)} tools)")

    if command == "check":
        if drifts:
            print(f"\nThis differs from {path}. If it's expected, run `make approve-tools`.")
        return 1 if drifts or unreachable else 0
    return approve(drifts, approved, path, yes=yes, unreachable=unreachable)


def approve(
    drifts: list[pinning.Drift],
    approved: dict[str, pinning.Snapshot],
    path: Path,
    *,
    yes: bool,
    unreachable: bool,
) -> int:
    refused = [drift.server for drift in drifts if drift.served.duplicates]
    if refused:
        print(f"\nNot approving {', '.join(refused)}: a tool name is served twice.")
    drifts = [drift for drift in drifts if not drift.served.duplicates]
    if not drifts:
        if not refused:
            print("\nNothing to approve.")
        return 1 if refused or unreachable else 0
    listed = ", ".join(drift.server for drift in drifts)
    if not yes and not confirm(f"\nApprove what {listed} serves now, into {path}? [y/N] "):
        print("Nothing written.")
        return 1
    for drift in drifts:
        approved[drift.server] = drift.served
    pinning.write_lock(path, approved)
    print(f"Approved {listed} in {path}. Commit it with the change that needs it.")
    return 1 if refused or unreachable else 0


def confirm(question: str) -> bool:
    try:
        return input(question).strip().lower() in {"y", "yes"}
    except EOFError:  # no one there to answer
        return False


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return asyncio.run(run(args.command, args.server, args.yes))


if __name__ == "__main__":
    sys.exit(main())
