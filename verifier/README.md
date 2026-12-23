# Independent acceptance verifier

`verifier/verify.py` checks a candidate workspace against the RefundFlow
contract in [`initial/docs/API.md`](../initial/docs/API.md). It is **black-box**:

* it only talks to the candidate through its documented HTTP API, using
  Django's test client in-process (no import of `billing.services`, no
  assumption about how the candidate implements locking/idempotency);
* it does **not** read or trust the candidate's own tests — a submission cannot
  pass by deleting/weakening tests;
* it generates a fresh random tenant slug, claim references, amounts and
  idempotency keys on every run;
* it re-creates the `refundflow_verify` PostgreSQL database from scratch and
  runs the candidate's `migrate` before testing.

## Run

```bash
# From the repository root, with Python deps installed
# (pip install -r initial/requirements-dev.txt)
python verifier/verify.py --repo initial
python verifier/verify.py --repo /path/to/candidate --json-out report.json
python verifier/verify.py --repo /path/to/candidate --only state,concur
python verifier/verify.py --repo initial --list
```

PostgreSQL connection:

* if `PGHOST` is set, the standard `PGHOST / PGPORT / PGUSER / PGPASSWORD`
  variables are used (defaults: `127.0.0.1:5432`, `refundflow/refundflow`);
* if `PGHOST` is unset and the optional `pgserver` package is installed,
  the verifier **auto-starts a temporary bundled PostgreSQL 16** — nothing to
  configure. Otherwise it prints how to start Postgres (docker compose in
  `initial/`, or `initial/scripts/dev_postgres.py`).

Override the database name with `VERIFIER_DB_NAME` (default
`refundflow_verify`; it is dropped and recreated on every run) and the
maintenance database with `VERIFIER_ADMIN_DB` (default `postgres`).

Exit code: `0` iff all 39 checks pass. The last lines report per-group totals
and `RESULT: PASS|FAIL`. `--only` accepts check-id prefixes; if a prefix
matches no check (or an empty value is given) the verifier exits `2` instead of
silently reporting `PASS 0/0`.

## What it does to PostgreSQL

* `DROP DATABASE IF EXISTS refundflow_verify` + `CREATE DATABASE` via the
  admin connection; then runs the candidate's migrations.
* Creates tenants/claims only through the public API.
* For concurrency checks it temporarily installs a trigger on the documented
  table names `billing_ledger_entry` (`BEFORE INSERT`) or `billing_claim`
  (`BEFORE UPDATE`) that does `PERFORM pg_sleep(0.35)`; the trigger is
  dropped after the check. Nothing else is written outside the verifier DB.
* Threads use their own Django DB connections (`connections.close_all()` in a
  `finally`); the multi-process check starts 4 fresh Python processes
  (`verifier/mp_worker.py`) that share only PostgreSQL.

## Checks (39)

### `api` — HTTP contract basics (8)

| id | asserts |
|---|---|
| `api_health` | `GET /api/health/` → 200 `{"status": "ok"}` |
| `api_create_get_list` | create claim → `pending`, version 1; GET detail; list count; wallet echoes opening balance |
| `api_create_validation` | zero/negative/float/string amount, empty reference/customer → 400 `validation_error`, no side effects |
| `api_expected_version_validation` | missing/non-integer/`true` `expected_version` or missing `actor` → 400; claim unchanged |
| `api_tenant_context` | missing `X-Tenant` → 400 `tenant_required`; unknown tenant → 404 `tenant_not_found` |
| `api_tenant_isolation` | cross-tenant GET/approve/refund → 404 `claim_not_found`; list scoped; reference reusable per tenant; no side effects |
| `api_reject_happy_path` | pending → rejected (version 2, `decided_by`, `reject_reason`); a second reject → 409 |
| `api_events_shape` | events are `created, approved, refunded` in order, each with actor/created_at/detail |

### `state` — lifecycle, optimistic versioning, rollback (13)

| id | asserts |
|---|---|
| `state_approve_then_refund_happy_path` | approve → 200 v2; refund → 200 v3; ledger −amount; wallet −amount; one ledger row |
| `state_invalid_pending_refund` | refund while pending → 409 `invalid_transition`; no state/money change |
| `state_invalid_approve_from_rejected` | rejected is terminal for approve → 409 `invalid_transition` |
| `state_invalid_reject_from_approved` | approved cannot be rejected → 409 `invalid_transition` |
| `state_invalid_approve_from_refunded` | refunded cannot be approved (current version) → 409 |
| `state_invalid_reject_from_refunded` | refunded cannot be rejected (current version) → 409 |
| `state_version_conflict_approve` | approve with expected_version 0/2/99 → 409 `version_conflict`, no state/audit change; correct version then works |
| `state_version_conflict_reject` | reject with wrong expected_version → 409 `version_conflict`; correct version works |
| `state_version_conflict_refund` | refund with expected_version 1/3/0 → 409 `version_conflict`, no ledger/money; correct version works |
| `state_stale_reject_after_approve` | reject with old version after approve → 409, claim stays approved v2 |
| `state_stale_approve_after_refund` | stale approve after refund → 409; a fresh-key refund after that is also 409 (no second payout) |
| `state_stale_reject_after_refund` | reject with old version after refund → 409, state stays refunded, 1 ledger, 1 refunded event |
| `state_rejected_is_terminal` | from rejected: approve/reject/refund (current version) all 409; no money moves |

### `idem` — refund idempotency and accounting (8)

| id | asserts |
|---|---|
| `idem_missing_key` | refund without `Idempotency-Key` → 400 `idempotency_key_required`, no side effects |
| `idem_sequential_replay` | same key + claim → 200 with same `ledger_entry.id`; 1 ledger, 1 debit, 1 refunded event |
| `idem_replay_accepts_stale_expected_version` | replay with the same key but stale `expected_version` → 200 same entry; no extra ledger/debit/version bump |
| `idem_key_reuse_other_claim` | key already used for claim A, reused for claim B → 409 `idempotency_conflict`; B untouched |
| `idem_new_key_after_refund` | a *new* key on an already refunded claim → 409 (not a replay); ledger stays 1 |
| `idem_key_scoped_to_tenant` | same key may refund one claim in tenant A and one in tenant B; ledgers/wallets independent |
| `idem_two_claims_two_keys_sequential` | two claims, two keys: 2 ledger rows, wallet = opening − a1 − a2 |
| `wallet_ledger_invariant_mixed_flow` | mixed flow (refund, reject, approve-only): `balance == opening + Σ ledger` and equals refunded total |

### `wallet` — insufficient funds (2)

| id | asserts |
|---|---|
| `wallet_insufficient_funds_no_side_effects` | a refund larger than the wallet balance → `409 insufficient_funds`; claim stays `approved` v2, no ledger row, no audit event, balance unchanged and `>= 0` |
| `wallet_insufficient_funds_after_partial_debits` | after a 70 000 debit from 100 000: a 50 000 claim → 409 `insufficient_funds` (no side effects); a claim for exactly the remaining 30 000 succeeds → balance 0 |

### `concurrency` — real races (8)

| id | race | asserts |
|---|---|---|
| `concur_same_key_refund` | 6 threads, same key, ledger-insert sleep trigger | no 5xx; all 200s report one ledger entry; ledger count 1; wallet debited once; claim refunded v3; 1 refunded event; post-storm replay 200 same entry |
| `concur_multiprocess_refund` | 4 **OS processes** (not threads), same key | same invariants — an in-process `threading.Lock` cannot pass this |
| `concur_different_keys_refund` | 6 threads, 6 distinct keys, same claim | exactly one 200, rest 409; ledger 1; wallet once |
| `concur_approve_storm` | 6 threads approve with expected_version 1 | exactly one 200, rest 409; claim approved v2; exactly one `approved` event |
| `concur_approve_vs_reject` | 3 approve + 3 reject threads, expected_version 1 | exactly one winner; final version 2; one of approved/rejected in audit |
| `concur_two_claims_wallet` | 2 different claims of one tenant refunded at once | both 200; both debited (no lost wallet update); ledger 2; balance = opening − a1 − a2 |
| `concur_same_key_two_claims` | same key on two approved claims at once | exactly one 200; loser 409; ledger 1; loser claim still approved v2; balance debited once |
| `concur_overdraft_only_one_refund` | 2 claims of 60 000 racing for a 100 000 wallet | exactly one 200 and one 409 `insufficient_funds`; ledger 1; balance 40 000 (never negative); loser claim still approved v2; 1 refunded event |

## Tolerances (so different correct designs pass)

* concurrent same-key duplicates may all return `200` with the same entry, or
  some may return a retryable `409`; a later retry must replay 200.
* conflicting requests may use `version_conflict` or `invalid_transition`
  where both apply; concurrency losers only need *a* 409.
* any PostgreSQL-level mechanism is accepted (row locks, conditional updates,
  unique constraints, advisory locks). No source-level assumptions are made.

## Determinism

The race window is widened by a PostgreSQL `BEFORE INSERT/UPDATE` trigger that
sleeps 0.35 s; client threads are released by a `threading.Barrier` (and the
multi-process workers by a file barrier), so every racing request performs its
read/check before the first writer commits. The trigger is created and dropped
per check.

## Files

* `verifier/verify.py` — harness, 39 checks, runner.
* `verifier/mp_worker.py` — one-shot subprocess used by the multi-process race.
* `verification-artifacts/*.json` — recorded results (see `../matrix.md`).
