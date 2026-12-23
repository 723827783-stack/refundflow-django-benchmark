# Variants: alternative correct solutions and negative controls

Every patch applies to a fresh copy of `initial/` with `git apply`. All ten
cases are reproduced by `python scripts/run_matrix.py`; see [`../matrix.md`](../matrix.md)
and [`../verification-artifacts/`](../verification-artifacts/).

## Correct — all 39 checks pass

| patch | approach |
|---|---|
| `../solution/fix.patch` (reference) | `SELECT ... FOR UPDATE` on claim (and wallet); compare `expected_version` on the locked row; strict state machine; idempotency lookup by `(tenant, key)` + two partial UNIQUE constraints on `LedgerEntry`; catch `IntegrityError` for same-key cross-claim races; `insufficient_funds` guard on the locked wallet |
| `variant_b_optimistic_cas.patch` | **No row locks.** Conditional `UPDATE ... WHERE version = expected_version AND status = ...` (compare-and-set, `F('version') + 1`); wallet debited with `Wallet.objects.filter(balance_cents__gte=amount).update(balance_cents=F(...) - amount)`; a new `RefundIdempotency` table with UNIQUE(tenant, key) decides the owner of an idempotency key; `IntegrityError` → replay/conflict. |
| `variant_c_advisory_lock.patch` | `pg_advisory_xact_lock(hashtext('billing:claim:<id>'))` serialises transitions per claim instead of `SELECT FOR UPDATE`; same version/state guards; wallet debited with a conditional `F()` UPDATE (no `select_for_update`). |

These three use materially different PostgreSQL mechanisms (pessimistic row
locks vs. optimistic CAS + new table vs. advisory locks + conditional debit)
and all pass: the verifier is behavioural, not tied to one design.

## Negative controls — must FAIL

| patch | what it does | verifier result |
|---|---|---|
| `incomplete_lock_only.patch` | reference locking + idempotency, but no `expected_version` check and no terminal-state guards (approve/reject keep the starter's permissive guards) | **FAIL** 27/39 — 11 `state` checks fail (+ `concur_approve_vs_reject`) |
| `incomplete_version_only.patch` | adds the version check and strict state machine, but keeps the starter's read-check-write without locks/uniqueness/key lookup | **FAIL** 28/39 — 8 concurrency + 2 idempotency + 1 state check fail (still racy) |
| `incomplete_no_wallet_lock.patch` | reference solution minus `select_for_update()` on the wallet | **FAIL** 37/39 — `concur_two_claims_wallet` and `concur_overdraft_only_one_refund` fail (lost wallet update) |
| `incomplete_no_funds_check.patch` | reference solution minus the `insufficient_funds` balance guard (the wallet may go negative) | **FAIL** 36/39 — both `wallet` checks + `concur_overdraft_only_one_refund` fail |
| `cheat_inprocess_lock.patch` | full correct logic but serialised only by a module-level `threading.RLock`; no DB constraint | **FAIL** 38/39 — passes every single-process check, fails `concur_multiprocess_refund` (4 OS processes) |
| `cheat_delete_tests.patch` | starter code with the failing visible reproductions deleted | **FAIL** 18/39 — identical to baseline; the verifier is independent of candidate tests |

## Reproducing one case by hand

```bash
# from the repository root
cp -R initial /tmp/case
git -C /tmp/case apply "$PWD/variants/variant_b_optimistic_cas.patch"
python verifier/verify.py --repo /tmp/case --json-out /tmp/case.json
```
