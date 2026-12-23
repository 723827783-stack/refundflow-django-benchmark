#!/usr/bin/env python3
"""Render matrix.md from matrix-results.json (run after scripts/run_matrix.py)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

NOTES = {
    "initial": "starter workspace, defects present",
    "reference": "row locks (claim+wallet) + version/state guards + ledger unique constraints + funds guard",
    "variant-b-optimistic-cas": "conditional UPDATE CAS + F() wallet debit + RefundIdempotency table",
    "variant-c-advisory-lock": "pg_advisory_xact_lock + version/state guards + conditional wallet debit",
    "incomplete-lock-only": "locks + idempotency, but expected_version and terminal-state guards missing",
    "incomplete-version-only": "version + state-machine checks, but no locks / uniqueness / key lookup",
    "incomplete-no-wallet-lock": "reference minus the wallet row lock (lost wallet update across two claims)",
    "incomplete-no-funds-check": "reference minus the insufficient-funds balance guard",
    "cheat-inprocess-lock": "full logic but only a process-local threading.RLock, no DB constraint",
    "cheat-delete-tests": "starter code with failing reproduction tests deleted",
}

GROUP_ORDER = ["api", "state", "idem", "wallet", "concurrency"]


def main() -> int:
    data = json.loads((ROOT / "matrix-results.json").read_text(encoding="utf-8"))
    cases = data["cases"]
    groups = [g for g in GROUP_ORDER if any(g in c["groups"] for c in cases)]
    for c in cases:
        for g in c["groups"]:
            if g not in groups:
                groups.append(g)

    L = []
    L.append("# Pass / fail matrix — RefundFlow benchmark item")
    L.append("")
    L.append("Source data: [`matrix-results.json`](matrix-results.json); per-case reports in")
    L.append("[`verification-artifacts/`](verification-artifacts/). Reproduce with")
    L.append("`python scripts/run_matrix.py` (fresh copy of `initial/` + patch → `verifier/verify.py`);")
    L.append("then `python scripts/render_matrix.py` to re-render this file.")
    L.append("")
    L.append("Run: " + data.get("generated_at", ""))
    L.append("")
    L.append("Environment: Python 3.12.16 · Django 5.2.20 · psycopg 3.3.10 · PostgreSQL 16.2 (pgserver 0.1.4) · macOS arm64.")
    L.append("")
    L.append("| # | case | kind | patch | expected | **result** | passed | " + " | ".join(groups) + " |")
    L.append("|---:|---|---|---|---|---|---:|" + "---:|" * len(groups))
    for i, c in enumerate(cases, 1):
        g = c["groups"]
        patch = "`" + c["patch"] + "`" if c.get("patch") else "—"
        gcells = " | ".join(
            "%d/%d" % (g.get(gr, {}).get("passed", 0), g.get(gr, {}).get("passed", 0) + g.get(gr, {}).get("failed", 0))
            for gr in groups
        )
        L.append(
            "| %d | `%s` | %s | %s | %s | **%s** | %d/%d | %s |"
            % (i, c["id"], c["kind"], patch, c["expect"], c["result"], c["passed"], c["total"], gcells)
        )
    L.append("")
    L.append("Checks per run: %s. All %d cases matched their expected outcome (%s)." % (
        data.get("verifier_checks", cases[0]["total"]), len(cases),
        "yes" if all(c["matched_expectation"] for c in cases) else "NO"))
    L.append("")
    L.append("## What each case is")
    L.append("")
    for c in cases:
        L.append("* `%s` — %s." % (c["id"], NOTES.get(c["id"], c["description"])))
    L.append("")
    L.append("## Failing checks of the non-passing cases")
    L.append("")
    for c in cases:
        if c["result"] == "PASS":
            continue
        L.append("### %s — %d/%d passed, %d failed" % (c["id"], c["passed"], c["total"], c["failed"]))
        L.append("")
        L.append("Failing checks: " + ", ".join("`" + x + "`" for x in c["failed_checks"]))
        L.append("")
    L.append("## What the matrix demonstrates")
    L.append("")
    L.append("* **The baseline genuinely fails** 21 of 39 checks: 11 state-machine / version checks,")
    L.append("  2 idempotency checks and all 8 concurrency checks — while all 8 ordinary API checks")
    L.append("  and the 2 wallet / insufficient-funds checks pass (the starter already has a basic")
    L.append("  balance guard, it is just not race-safe).")
    L.append("* **Three structurally different correct implementations pass 39/39**:")
    L.append("  reference (row locks), variant B (optimistic conditional UPDATEs + `F()` + an")
    L.append("  idempotency table), variant C (PostgreSQL advisory locks). The verifier is")
    L.append("  behaviour-based, not implementation-based.")
    L.append("* **A missing balance guard is caught.** The `incomplete-no-funds-check` control is the")
    L.append("  reference solution with only the `insufficient_funds` guard removed; it fails the two")
    L.append("  `wallet` checks and `concur_overdraft_only_one_refund` (36/39). Disabling that guard")
    L.append("  can no longer pass the independent verifier.")
    L.append("* **Other incomplete fixes fail** in the places you would expect: lock-only fails the")
    L.append("  rollback/version checks; version-only is still racy (8 concurrency fails plus 2")
    L.append("  idempotency + 1 state check); fixing everything except the wallet row lock fails")
    L.append("  two concurrency checks (`concur_two_claims_wallet`, `concur_overdraft_only_one_refund`).")
    L.append("* **Cheats fail**: deleting the failing visible tests changes nothing (verifier is")
    L.append("  independent); a process-local `threading.RLock` passes all single-process checks but")
    L.append("  fails `concur_multiprocess_refund`, where 4 separate OS processes race on the same")
    L.append("  idempotency key through PostgreSQL.")
    L.append("")
    L.append("## Concurrency methodology (why the failures are deterministic)")
    L.append("")
    L.append("Each concurrency check installs a temporary PostgreSQL trigger on `billing_ledger_entry`")
    L.append("(`BEFORE INSERT`) or `billing_claim` (`BEFORE UPDATE`) that does `PERFORM pg_sleep(0.35)`.")
    L.append("Six client threads (each with its own Django DB connection) are released by a")
    L.append("`threading.Barrier`, so all requests perform their read/check step before the first writer")
    L.append("commits. The race does not depend on thread-scheduling luck. The multi-process check")
    L.append("starts 4 separate Python processes and synchronises them through a file barrier.")
    L.append("Triggers are dropped after each check.")
    L.append("")
    L.append("## Tolerances for alternative correct implementations")
    L.append("")
    L.append("The verifier accepts any contract-compliant behaviour: concurrent same-key duplicates may")
    L.append("all return `200` with the same ledger entry **or** some may return a retryable `409`;")
    L.append("mixed version/state conflicts accept either `version_conflict` or `invalid_transition`;")
    L.append("concurrency losing responses are only required to be `409` (never 5xx). The")
    L.append("overdraft race requires the loser's error code to be `insufficient_funds`, as the")
    L.append("contract states.")
    L.append("")
    (ROOT / "matrix.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("wrote matrix.md (%d lines)" % len(L))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
