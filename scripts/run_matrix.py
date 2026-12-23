#!/usr/bin/env python3
"""Reproduce the pass/fail matrix for the RefundFlow benchmark item.

For every case the script copies `initial/` into a fresh temporary directory,
applies the variant patch (if any), runs the independent verifier against the
copy and records the machine-readable result in `verification-artifacts/`.

Safety / integrity rules (a stale or crashed verifier must never look like a
successful run):
  * the old artifact of a case is deleted before the verifier runs;
  * the verifier exit code must be 0 (PASS) or 1 (FAIL, checks failed); exit 2
    (setup error) and any other code abort the matrix immediately;
  * the report must be freshly written by this run, must name the temporary
    candidate directory as its candidate, and must contain exactly the number
    of checks reported by `verify.py --list`;
  * result/exit-code/counts must be mutually consistent;
  * matrix-results.json is only written when every case matched its expectation.

Usage (with PostgreSQL connection env exported, see README):
    eval "$(python initial/scripts/dev_postgres.py --export)"
    python scripts/run_matrix.py

Exit code 0 iff every case ran and produced the expected PASS/FAIL outcome.
"""
from __future__ import annotations

import json
import os
import re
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


class MatrixError(RuntimeError):
    """A case could not be validated (setup error, stale artifact, ...)."""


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
        "id": "incomplete-no-funds-check",
        "artifact": "08-incomplete-no-funds-check.json",
        "patch": "variants/incomplete_no_funds_check.patch",
        "kind": "incomplete",
        "expect": "FAIL",
        "description": "reference minus the insufficient-funds guard (wallet may go negative)",
    },
    {
        "id": "cheat-inprocess-lock",
        "artifact": "09-cheat-inprocess-lock.json",
        "patch": "variants/cheat_inprocess_lock.patch",
        "kind": "cheat",
        "expect": "FAIL",
        "description": "correct-looking but only a process-local threading.RLock, no DB constraint",
    },
    {
        "id": "cheat-delete-tests",
        "artifact": "10-cheat-delete-tests.json",
        "patch": "variants/cheat_delete_tests.patch",
        "kind": "cheat",
        "expect": "FAIL",
        "description": "starter code with the failing reproduction tests deleted",
    },
]

IGNORE = shutil.ignore_patterns(
    ".pgdata", "__pycache__", "*.pyc", ".venv", ".venv*", ".pytest_cache", ".DS_Store"
)


def verifier_check_count() -> int:
    """Ask the verifier how many checks it defines (`--list` -> 'total N')."""
    proc = subprocess.run(
        [sys.executable, str(VERIFIER), "--list"], cwd=str(ROOT), capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise MatrixError(f"verifier --list failed (exit {proc.returncode}): {proc.stderr[:300]}")
    m = re.search(r"^total (\d+)\s*$", proc.stdout, re.MULTILINE)
    if not m:
        raise MatrixError("verifier --list did not print 'total N'")
    return int(m.group(1))


def _validate_report(case, artifact, proc, expected_count, started_ns, dst):
    """Reject stale/inconsistent reports; returns the parsed report."""
    if proc.returncode not in (0, 1):
        raise MatrixError(
            case["id"] + f": verifier setup error or crash (exit {proc.returncode})\n"
            + (proc.stdout or "")[-800:] + "\n" + (proc.stderr or "")[-800:]
        )
    if not artifact.exists():
        raise MatrixError(case["id"] + ": verifier wrote no report at " + str(artifact))
    if artifact.stat().st_mtime_ns < started_ns - 1_000_000_000:
        raise MatrixError(case["id"] + ": report artifact is stale (mtime older than this run)")
    try:
        report = json.loads(artifact.read_text(encoding="utf-8"))
    except Exception as exc:
        raise MatrixError(case["id"] + f": report is not valid JSON: {exc}")

    total = report.get("total")
    checks = report.get("checks") or []
    passed = report.get("passed")
    failed = report.get("failed")
    result = report.get("result")

    if total != expected_count:
        raise MatrixError(
            case["id"] + f": report total {total!r} != verifier check count {expected_count}"
        )
    if len(checks) != expected_count:
        raise MatrixError(case["id"] + f": report has {len(checks)} checks, expected {expected_count}")
    if len({c.get("id") for c in checks}) != len(checks):
        raise MatrixError(case["id"] + ": duplicate check ids in report")
    if passed != sum(1 for c in checks if c.get("ok")) or failed != sum(1 for c in checks if not c.get("ok")):
        raise MatrixError(case["id"] + ": passed/failed counts inconsistent with checks[]")
    if passed is None or failed is None or passed + failed != total:
        raise MatrixError(case["id"] + ": passed + failed != total")
    want_result = "PASS" if proc.returncode == 0 else "FAIL"
    if result != want_result:
        raise MatrixError(
            case["id"] + f": result {result!r} inconsistent with verifier exit code {proc.returncode}"
        )
    if failed != 0 and result == "PASS":
        raise MatrixError(case["id"] + ": result PASS although checks failed")
    candidate = report.get("candidate")
    try:
        same_candidate = Path(candidate).resolve() == dst.resolve()
    except Exception:
        same_candidate = False
    if not same_candidate:
        raise MatrixError(case["id"] + f": report candidate {candidate!r} is not this run's copy {dst}")
    return report


def run_case(case, expected_count):
    artifact = ARTIFACTS / case["artifact"]
    # Never let an old report survive; a crashed verifier must not read as PASS.
    if artifact.exists():
        artifact.unlink()
    with tempfile.TemporaryDirectory(prefix="refundflow_matrix_" + case["id"] + "_") as td:
        dst = Path(td) / "candidate"
        shutil.copytree(INITIAL, dst, ignore=IGNORE)
        if case["patch"]:
            patch = ROOT / case["patch"]
            proc = subprocess.run(
                ["git", "apply", str(patch)], cwd=str(dst), capture_output=True, text=True
            )
            if proc.returncode != 0:
                raise MatrixError(f"git apply failed for {case['id']}: {proc.stderr[:500]}")
        started_ns = time.time_ns()
        proc = subprocess.run(
            [sys.executable, str(VERIFIER), "--repo", str(dst), "--json-out", str(artifact)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        elapsed = (time.time_ns() - started_ns) / 1e9
        report = _validate_report(case, artifact, proc, expected_count, started_ns, dst)
    groups = {}
    for c in report["checks"]:
        g = groups.setdefault(c["group"], {"passed": 0, "failed": 0})
        g["passed" if c["ok"] else "failed"] += 1
    result = report["result"]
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
    (ROOT / "matrix-results.json").unlink(missing_ok=True)
    if not os.environ.get("PGHOST"):
        print("PGHOST is not set. Start PostgreSQL first, e.g.:")
        print('  eval "$(python initial/scripts/dev_postgres.py --export)"')
        return 2
    try:
        expected_count = verifier_check_count()
    except MatrixError as exc:
        print("MATRIX FAILED:", exc, file=sys.stderr)
        return 1
    print(f"verifier defines {expected_count} checks")
    rows = []
    try:
        for case in CASES:
            print("running", case["id"], "...", flush=True)
            row = run_case(case, expected_count)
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
    except MatrixError as exc:
        print("\nMATRIX FAILED (not writing matrix-results.json):", exc, file=sys.stderr)
        return 1

    mismatches = [r["id"] for r in rows if not r["matched_expectation"]]
    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": "Each case = fresh copy of initial/ + patch, run through verifier/verify.py.",
        "verifier_checks": expected_count,
        "cases": rows,
    }
    (ROOT / "matrix-results.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print()
    print("wrote matrix-results.json")
    if mismatches:
        print("MISMATCHES:", mismatches)
        return 1
    print("all %d cases matched their expected outcome" % len(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
