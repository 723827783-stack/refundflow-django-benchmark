# Reference solution

[`fix.patch`](fix.patch) applies to a fresh copy of `initial/` with `git apply`:
```bash
cp -R initial /tmp/refundflow-fixed
git -C /tmp/refundflow-fixed apply "$PWD/solution/fix.patch"
python verifier/verify.py --repo /tmp/refundflow-fixed     # 36/36 PASS
```

## What it changes

**`billing/models.py` + new migration `0002_...`** — make the idempotency rule a
database invariant:

* `UniqueConstraint(tenant, idempotency_key)` where `idempotency_key <> ''`
  (one ledger entry per key per tenant);
* `UniqueConstraint(claim)` where `kind = 'refund'` (at most one refund
  ledger entry per claim, ever).

**`billing/services.py`** — rewrite the three transitions:

1. **`approve_claim` / `reject_claim`**: wrap in `transaction.atomic()`, take a
   row lock with `Claim.objects.select_for_update(of=("self",)).get(...)`,
   then `_require_version(claim, expected_version)` (→ 409 `version_conflict`)
   and require `status == pending` (→ 409 `invalid_transition`). The row lock
   makes the read-check-write atomic across transactions/processes.
2. **`refund_claim`**:
   * lock the claim row with `SELECT ... FOR UPDATE`;
   * look up `LedgerEntry(tenant, idempotency_key)` **before** the version
     check — a matching entry for the same claim is a replay (200, same
     `ledger_entry`, no changes); an entry for a different claim is
     `409 idempotency_conflict`;
   * then `_require_version` and require `status == approved`;
   * lock the **wallet row** too (`Wallet.objects.select_for_update()`) so two
     different claims cannot lose a wallet update, check sufficient funds and
     debit;
   * insert the ledger entry, bump claim version, append the audit event;
   * catch `IntegrityError` (a concurrent same-key insert on a *different*
     claim won the unique constraint) → after rollback, re-read by key and
     either replay (same claim) or return `409 idempotency_conflict`.
3. `create_claim`, validation, serialization and the views are unchanged.

## Why this fixes both incidents

* **Duplicate ledger entries / double debits**: claim row lock serialises all
  transitions for one claim; the unique (tenant, key) constraint makes the key
  identity database-enforced; the idempotency lookup runs under the lock, so
  retries replay the winner; the wallet row lock prevents lost updates when two
  claims are refunded at once; the wallet is only touched inside the same
  atomic block as the state change.
* **State rollback**: the version check plus the strict state machine (only
  `pending → approved/rejected`, `approved → refunded`, terminals frozen)
  means a stale request gets `409` and changes nothing; the version can only
  advance by +1 per committed transition.

Verified: 36/36 verifier checks, 17/17 visible tests, 4.4 s on the reference
run (see `../verification-log.txt`, `../verification-artifacts/02-reference.json`).
