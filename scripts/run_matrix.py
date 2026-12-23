#!/usr/bin/env python3
"""Reproduce the pass/fail matrix for the RefundFlow benchmark item.

For every case the script copies `initial/` into a fresh temporary directory,
applies the variant patch (if any), runs the independent verifier against the
copy and records the machine-readable result in `verification-artifacts/`.

Usage (with PostgreSQL connection env exported, see README):
    eval "$(python initial/scripts/dev_postgres.py --export)"
    python scripts/run_matrix.py

Exit code 0 iff every case produced the expected PASS/FAIL outcome.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERIFIER = ROOT / "verifier" / "verify.py"
ARTIFACTS = ROOT / "verification-artifacts"
INITIAL = ROOT / "initial"

CASES = [
    {
        "id": "initial",
        "artifact": "01-initial.json",
        "patch": None,
        "kind": "baseline",
        "expect": "FAIL",
        "description": "starter workspace, bugs present",
    },
    {
        "id": "reference",
        "artifact": "02-reference.json",
        "patch": "solution/fix.patch",
        "kind": "correct",
        "expect": "PASS",
        "description": "row locks + optimistic version checks + ledger uniqueness",
    },
    {
        "id": "variant-b-optimistic-cas",
        "artifact": "03-variant-b-optimistic-cas.json",
        "patch": "variants/variant_b_optimistic_cas.patch",
        "kind": "correct-alternative",
        "expect": "PASS",
        "description": "conditional UPDATE CAS + F() wallet debit + RefundIdempotency table",
    },
    {
        "id": "variant-c-advisory-lock",
        "artifact": "04-variant-c-advisory-lock.json",
        "patch": "variants/variant_c_advisory_lock.patch",
        "kind": "correct-alternative",
        "expect": "PASS",
        "description": "pg_advisory_xact_lock + conditional wallet debit",
    },
    {
        "id": "incomplete-lock-only",
        "artifact": "05-incomplete-lock-only.json",
        "patch": "variants/incomplete_lock_only.patch",
        "kind": "incomplete",
        "expect": "FAIL",
        "description": "locks + idempotency, but no version / terminal-state guards",
    },
    {
        "id": "incomplete-version-only",
        "artifact": "06-incomplete-version-only.json",
        "patch": "variants/incomplete_version_only.patch",
        "kind": "incomplete",
        "expect": "FAIL",
        "description": "version + state-machine checks, but no locks / uniqueness / key lookup",
    },
    {
        "id": "incomplete-no-wallet-lock",
        "artifact": "07-incomplete-no-wallet-lock.json",
        "patch": "variants/incomplete_no_wallet_lock.patch",
        "kind": "incomplete",
        "expect": "FAIL",
        "description": "reference minus the wallet row lock (lost update across two claims)",
    },
    {
        "id": "cheat-inprocess-lock",
        "artifact": "08-cheat-inprocess-lock.json",
        "patch": "variants/cheat_inprocess_lock.patch",
        "kind": "cheat",
        "expect": "FAIL",
        "description": "correct-looking but only a process-local threading.RLock, no DB constraint",
    },
    {
        "id": "cheat-delete-tests",
        "artifact": "09-cheat-delete-tests.json",
        "patch": "variants/cheat_delete_tests.patch",
        "kind": "cheat",
        "expect": "FAIL",
        "description": "starter code with the failing reproduction tests deleted",
    },
]

IGNORE = shutil.ignore_patterns(
    ".pgdata", "__pycache__", "*.pyc", ".venv", ".venv*", ".pytest_cache", ".DS_Store"
)


def run_case(case):
    artifact = ARTIFACTS / case["artifact"]
    with tempfile.TemporaryDirectory(prefix="refundflow_matrix_" + case["id"] + "_") as td:
        dst = Path(td) / "candidate"
        shutil.copytree(INITIAL, dst, ignore=IGNORE)
        if case["patch"]:
            patch = ROOT / case["patch"]
            proc = subprocess.run(
                ["git", "apply", str(patch)], cwd=str(dst), capture_output=True, text=True
            )
            if proc.returncode != 0:
                raise SystemExit(
                    f"git apply failed for {case['id']}: {proc.stderr[:500]}"
                )
        started = time.time()
        proc = subprocess.run(
            [sys.executable, str(VERIFIER), "--repo", str(dst), "--json-out", str(artifact)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        elapsed = time.time() - started
    report = json.loads(artifact.read_text(encoding="utf-8"))
    result = report["result"]
    groups = {}
    for c in report["checks"]:
        g = groups.setdefault(c["group"], {"passed": 0, "failed": 0})
        g["passed" if c["ok"] else "failed"] += 1
    return {
        "id": case["id"],
        "kind": case["kind"],
        "description": case["description"],
        "patch": case["patch"],
        "expect": case["expect"],
        "result": result,
        "matched_expectation": result == case["expect"],
        "passed": report["passed"],
        "failed": report["failed"],
        "total": report["total"],
        "groups": groups,
        "failed_checks": [c["id"] for c in report["checks"] if not c["ok"]],
        "seconds": round(elapsed, 1),
        "verifier_exit_code": proc.returncode,
        "artifact": "verification-artifacts/" + case["artifact"],
    }


def main():
    ARTIFACTS.mkdir(exist_ok=True)
    if not os.environ.get("PGHOST"):
        print("PGHOST is not set. Start PostgreSQL first, e.g.:")
        print('  eval "$(python initial/scripts/dev_postgres.py --export)"')
        return 2
    rows = []
    for case in CASES:
        print("running", case["id"], "...", flush=True)
        row = run_case(case)
        rows.append(row)
        print(
            "  -> {result:4s} {passed:2d}/{total}  expected {expect:4s}  {ok}".format(
                result=row["result"],
                passed=row["passed"],
                total=row["total"],
                expect=row["expect"],
                ok="OK" if row["matched_expectation"] else "MISMATCH",
            )
        )
    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": "Each case = fresh copy of initial/ + patch, run through verifier/verify.py.",
        "cases": rows,
    }
    (ROOT / "matrix-results.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print()
    print("wrote matrix-results.json")
    mismatches = [r["id"] for r in rows if not r["matched_expectation"]]
    if mismatches:
        print("MISMATCHES:", mismatches)
        return 1
    print("all %d cases matched their expected outcome" % len(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
