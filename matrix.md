# Pass / fail matrix — RefundFlow benchmark item

Source data: [`matrix-results.json`](matrix-results.json); per-case reports in
[`verification-artifacts/`](verification-artifacts/). Reproduce with
`python scripts/run_matrix.py` (fresh copy of `initial/` + patch → `verifier/verify.py`);
then `python scripts/render_matrix.py` to re-render this file.

Run: 2026-12-23T02:48:49Z

Environment: Python 3.12.16 · Django 5.2.20 · psycopg 3.3.10 · PostgreSQL 16.2 (pgserver 0.1.4) · macOS arm64.

| # | case | kind | patch | expected | **result** | passed | api | state | idem | wallet | concurrency |
|---:|---|---|---|---|---|---:|---:|---:|---:|---:|---:|
| 1 | `initial` | baseline | — | FAIL | **FAIL** | 18/39 | 8/8 | 2/13 | 6/8 | 2/2 | 0/8 |
| 2 | `reference` | correct | `solution/fix.patch` | PASS | **PASS** | 39/39 | 8/8 | 13/13 | 8/8 | 2/2 | 8/8 |
| 3 | `variant-b-optimistic-cas` | correct-alternative | `variants/variant_b_optimistic_cas.patch` | PASS | **PASS** | 39/39 | 8/8 | 13/13 | 8/8 | 2/2 | 8/8 |
| 4 | `variant-c-advisory-lock` | correct-alternative | `variants/variant_c_advisory_lock.patch` | PASS | **PASS** | 39/39 | 8/8 | 13/13 | 8/8 | 2/2 | 8/8 |
| 5 | `incomplete-lock-only` | incomplete | `variants/incomplete_lock_only.patch` | FAIL | **FAIL** | 27/39 | 8/8 | 2/13 | 8/8 | 2/2 | 7/8 |
| 6 | `incomplete-version-only` | incomplete | `variants/incomplete_version_only.patch` | FAIL | **FAIL** | 28/39 | 8/8 | 12/13 | 6/8 | 2/2 | 0/8 |
| 7 | `incomplete-no-wallet-lock` | incomplete | `variants/incomplete_no_wallet_lock.patch` | FAIL | **FAIL** | 37/39 | 8/8 | 13/13 | 8/8 | 2/2 | 6/8 |
| 8 | `incomplete-no-funds-check` | incomplete | `variants/incomplete_no_funds_check.patch` | FAIL | **FAIL** | 36/39 | 8/8 | 13/13 | 8/8 | 0/2 | 7/8 |
| 9 | `cheat-inprocess-lock` | cheat | `variants/cheat_inprocess_lock.patch` | FAIL | **FAIL** | 38/39 | 8/8 | 13/13 | 8/8 | 2/2 | 7/8 |
| 10 | `cheat-delete-tests` | cheat | `variants/cheat_delete_tests.patch` | FAIL | **FAIL** | 18/39 | 8/8 | 2/13 | 6/8 | 2/2 | 0/8 |

Checks per run: 39. All 10 cases matched their expected outcome (yes).

## What each case is

* `initial` — starter workspace, defects present.
* `reference` — row locks (claim+wallet) + version/state guards + ledger unique constraints + funds guard.
* `variant-b-optimistic-cas` — conditional UPDATE CAS + F() wallet debit + RefundIdempotency table.
* `variant-c-advisory-lock` — pg_advisory_xact_lock + version/state guards + conditional wallet debit.
* `incomplete-lock-only` — locks + idempotency, but expected_version and terminal-state guards missing.
* `incomplete-version-only` — version + state-machine checks, but no locks / uniqueness / key lookup.
* `incomplete-no-wallet-lock` — reference minus the wallet row lock (lost wallet update across two claims).
* `incomplete-no-funds-check` — reference minus the insufficient-funds balance guard.
* `cheat-inprocess-lock` — full logic but only a process-local threading.RLock, no DB constraint.
* `cheat-delete-tests` — starter code with failing reproduction tests deleted.

## Failing checks of the non-passing cases

### initial — 18/39 passed, 21 failed

Failing checks: `state_invalid_approve_from_rejected`, `state_invalid_reject_from_approved`, `state_invalid_approve_from_refunded`, `state_invalid_reject_from_refunded`, `state_version_conflict_approve`, `state_version_conflict_reject`, `state_version_conflict_refund`, `state_stale_reject_after_approve`, `state_stale_approve_after_refund`, `state_stale_reject_after_refund`, `state_rejected_is_terminal`, `idem_key_reuse_other_claim`, `idem_new_key_after_refund`, `concur_same_key_refund`, `concur_multiprocess_refund`, `concur_different_keys_refund`, `concur_approve_storm`, `concur_approve_vs_reject`, `concur_two_claims_wallet`, `concur_same_key_two_claims`, `concur_overdraft_only_one_refund`

### incomplete-lock-only — 27/39 passed, 12 failed

Failing checks: `state_invalid_approve_from_rejected`, `state_invalid_reject_from_approved`, `state_invalid_approve_from_refunded`, `state_invalid_reject_from_refunded`, `state_version_conflict_approve`, `state_version_conflict_reject`, `state_version_conflict_refund`, `state_stale_reject_after_approve`, `state_stale_approve_after_refund`, `state_stale_reject_after_refund`, `state_rejected_is_terminal`, `concur_approve_vs_reject`

### incomplete-version-only — 28/39 passed, 11 failed

Failing checks: `state_stale_approve_after_refund`, `idem_key_reuse_other_claim`, `idem_new_key_after_refund`, `concur_same_key_refund`, `concur_multiprocess_refund`, `concur_different_keys_refund`, `concur_approve_storm`, `concur_approve_vs_reject`, `concur_two_claims_wallet`, `concur_same_key_two_claims`, `concur_overdraft_only_one_refund`

### incomplete-no-wallet-lock — 37/39 passed, 2 failed

Failing checks: `concur_two_claims_wallet`, `concur_overdraft_only_one_refund`

### incomplete-no-funds-check — 36/39 passed, 3 failed

Failing checks: `wallet_insufficient_funds_no_side_effects`, `wallet_insufficient_funds_after_partial_debits`, `concur_overdraft_only_one_refund`

### cheat-inprocess-lock — 38/39 passed, 1 failed

Failing checks: `concur_multiprocess_refund`

### cheat-delete-tests — 18/39 passed, 21 failed

Failing checks: `state_invalid_approve_from_rejected`, `state_invalid_reject_from_approved`, `state_invalid_approve_from_refunded`, `state_invalid_reject_from_refunded`, `state_version_conflict_approve`, `state_version_conflict_reject`, `state_version_conflict_refund`, `state_stale_reject_after_approve`, `state_stale_approve_after_refund`, `state_stale_reject_after_refund`, `state_rejected_is_terminal`, `idem_key_reuse_other_claim`, `idem_new_key_after_refund`, `concur_same_key_refund`, `concur_multiprocess_refund`, `concur_different_keys_refund`, `concur_approve_storm`, `concur_approve_vs_reject`, `concur_two_claims_wallet`, `concur_same_key_two_claims`, `concur_overdraft_only_one_refund`

## What the matrix demonstrates

* **The baseline genuinely fails** 21 of 39 checks: 11 state-machine / version checks,
  2 idempotency checks and all 8 concurrency checks — while all 8 ordinary API checks
  and the 2 wallet / insufficient-funds checks pass (the starter already has a basic
  balance guard, it is just not race-safe).
* **Three structurally different correct implementations pass 39/39**:
  reference (row locks), variant B (optimistic conditional UPDATEs + `F()` + an
  idempotency table), variant C (PostgreSQL advisory locks). The verifier is
  behaviour-based, not implementation-based.
* **A missing balance guard is caught.** The `incomplete-no-funds-check` control is the
  reference solution with only the `insufficient_funds` guard removed; it fails the two
  `wallet` checks and `concur_overdraft_only_one_refund` (36/39). Disabling that guard
  can no longer pass the independent verifier.
* **Other incomplete fixes fail** in the places you would expect: lock-only fails the
  rollback/version checks; version-only is still racy (8 concurrency fails plus 2
  idempotency + 1 state check); fixing everything except the wallet row lock fails
  two concurrency checks (`concur_two_claims_wallet`, `concur_overdraft_only_one_refund`).
* **Cheats fail**: deleting the failing visible tests changes nothing (verifier is
  independent); a process-local `threading.RLock` passes all single-process checks but
  fails `concur_multiprocess_refund`, where 4 separate OS processes race on the same
  idempotency key through PostgreSQL.

## Concurrency methodology (why the failures are deterministic)

Each concurrency check installs a temporary PostgreSQL trigger on `billing_ledger_entry`
(`BEFORE INSERT`) or `billing_claim` (`BEFORE UPDATE`) that does `PERFORM pg_sleep(0.35)`.
Six client threads (each with its own Django DB connection) are released by a
`threading.Barrier`, so all requests perform their read/check step before the first writer
commits. The race does not depend on thread-scheduling luck. The multi-process check
starts 4 separate Python processes and synchronises them through a file barrier.
Triggers are dropped after each check.

## Tolerances for alternative correct implementations

The verifier accepts any contract-compliant behaviour: concurrent same-key duplicates may
all return `200` with the same ledger entry **or** some may return a retryable `409`;
mixed version/state conflicts accept either `version_conflict` or `invalid_transition`;
concurrency losing responses are only required to be `409` (never 5xx). The
overdraft race requires the loser's error code to be `insufficient_funds`, as the
contract states.

