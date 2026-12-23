#!/usr/bin/env python
"""Start a throwaway local PostgreSQL server for development (no Docker needed).

This is an optional convenience for reviewers/solvers on machines without a
PostgreSQL service.  It uses the `pgserver` package (pip install -r
requirements-dev.txt), which bundles the PostgreSQL 16 server binaries and
stores its data in `<repo>/.pgdata`.

Usage:
    eval "$(python scripts/dev_postgres.py --export)"   # set PG* env vars
    python scripts/dev_postgres.py --start              # human readable info
    python scripts/dev_postgres.py --stop               # stop + delete .pgdata

The server listens on a unix-domain socket (no TCP port, no password).  The
helper also creates the `refundflow` database if it does not exist yet.
"""
from __future__ import annotations

import argparse
import os
import shlex
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PGDATA = ROOT / ".pgdata"
DEFAULT_DB = "refundflow"


def _connect(host: str, port: int, user: str, dbname: str):
    import psycopg

    return psycopg.connect(host=host, port=port, user=user, dbname=dbname, autocommit=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", action="store_true", help="start the server and print details")
    parser.add_argument("--export", action="store_true", help="print shell export lines for PG* variables")
    parser.add_argument("--stop", action="store_true", help="stop the server and delete its data directory")
    parser.add_argument("--pgdata", default=str(DEFAULT_PGDATA))
    parser.add_argument("--database", default=DEFAULT_DB)
    args = parser.parse_args()

    try:
        import pgserver
    except ImportError:
        print("pgserver is not installed. Run: pip install -r requirements-dev.txt", file=sys.stderr)
        return 2

    if args.stop:
        server = pgserver.get_server(args.pgdata, cleanup_mode=None)
        server.cleanup()
        print(f"stopped and removed {args.pgdata}")
        return 0

    server = pgserver.get_server(args.pgdata, cleanup_mode=None)
    uri = server.get_uri()
    parsed = urlparse(uri)
    host = parse_qs(parsed.query).get("host", [""])[0]
    info = server.get_postmaster_info()
    port = int(getattr(info, "port", 5432) or 5432)
    user = parsed.username or "postgres"

    # Make sure the application database exists.
    with _connect(host, port, user, "postgres") as conn:
        row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (args.database,)).fetchone()
        if row is None:
            conn.execute("CREATE DATABASE " + args.database)

    exports = {
        "PGHOST": host,
        "PGPORT": str(port),
        "PGUSER": user,
        "PGPASSWORD": "",
        "PGDATABASE": args.database,
    }
    if args.export:
        for key, value in exports.items():
            print(f"export {key}={shlex.quote(value)}")
        return 0

    print("RefundFlow dev PostgreSQL is running.")
    print(f"  data directory: {args.pgdata}")
    print(f"  socket host:    {host}")
    print(f"  port:           {port}")
    print(f"  user:           {user}")
    print(f"  database:       {args.database}")
    print()
    print("Activate the environment with:")
    print("  eval \"$(python scripts/dev_postgres.py --export)\"")
    print("  python manage.py migrate && python manage.py seed_demo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
