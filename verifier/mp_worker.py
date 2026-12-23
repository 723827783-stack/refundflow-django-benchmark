#!/usr/bin/env python3
"""Subprocess worker for the multi-process refund concurrency check.

Started by verify.py (one process per racing request) so that the race is
between separate OS processes sharing only PostgreSQL -- an in-process
threading.Lock cannot make this pass.

argv: <repo> <barrier_dir> <n_workers> <index> <spec_json_path> <out_json_path>
"""
import json
import os
import pathlib
import sys
import time


def main() -> int:
    repo, barrier_dir, n_raw, idx_raw, spec_path, out_path = sys.argv[1:7]
    barrier_dir = pathlib.Path(barrier_dir)
    n = int(n_raw)
    idx = int(idx_raw)

    sys.path.insert(0, repo)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "refundflow.settings")

    import django

    django.setup()

    from django.db import connections

    connections.close_all()

    spec = json.loads(pathlib.Path(spec_path).read_text(encoding="utf-8"))
    (barrier_dir / ("ready-%d" % idx)).write_text("1", encoding="utf-8")
    deadline = time.time() + 90
    while time.time() < deadline:
        if len(list(barrier_dir.glob("ready-*"))) >= n:
            break
        time.sleep(0.01)

    from django.test import Client

    try:
        client = Client()
        resp = client.post(
            spec["path"],
            data=json.dumps(spec["body"]),
            content_type="application/json",
            headers={"X-Tenant": spec["tenant"], "Idempotency-Key": spec["idem"]},
        )
        try:
            payload = resp.json()
        except Exception:
            payload = None
        out = {"status": resp.status_code, "json": payload, "error": None}
    except Exception as exc:  # surface an unhandled view exception
        out = {"status": None, "json": None, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        try:
            connections.close_all()
        except Exception:
            pass

    pathlib.Path(out_path).write_text(json.dumps(out), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
