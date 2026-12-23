# RefundFlow — duplicate refund ledger entries and terminal-state rollbacks

| | |
|---|---|
| **Stack** | Python 3.12 · Django 5.2 · PostgreSQL 16 · psycopg 3 |
| **Type** | bug fix in a multi-tenant refund-approval service |
| **Difficulty** | medium |
| **Starter workspace** | [`initial/`](initial/) |
| **Reference solution** | [`solution/fix.patch`](solution/fix.patch) (applies to `initial/` with `git apply`) |
| **Independent verifier** | [`verifier/verify.py`](verifier/verify.py) — 39 checks, black-box HTTP + real concurrency |
| **Result matrix** | [`matrix.md`](matrix.md) |
| **Repository** | https://github.com/723827783-stack/refundflow-django-benchmark |

## Context

**RefundFlow** is a small multi-tenant refund-approval service. Each tenant has a
pre-funded wallet. A support agent creates a **refund claim**; an approver
approves or rejects it; finance **refunds** an approved claim. A refund debits
the tenant wallet, appends a row to the append-only ledger and records an
audit event.

The claim lifecycle is:

```
pending --approve--> approved --refund--> refunded
pending --reject---> rejected
```

`rejected` and `refunded` are terminal. Every mutating request carries an
`expected_version` (optimistic concurrency). Refunds carry an
`Idempotency-Key` header.

The starter workspace in [`initial/`](initial/) implements the happy path and
passes its functional tests, but production incidents exposed two families of
defects. The normative API contract (including the concurrency and idempotency
requirements) is [`initial/docs/API.md`](initial/docs/API.md).

## Incident report

### Incident A — duplicate ledger entries and double debits

Finance ran a refund batch. Clients retried timed-out requests with the same
`Idempotency-Key`, and two operators clicked "issue refund" on the same claim
at the same time. The ledger received **several `refund` entries for one
claim**, and the wallet was debited more than once.

Follow-up findings:

* reusing an `Idempotency-Key` that had already refunded one claim refunded a
  **different** claim instead of returning `409 idempotency_conflict`;
* a refund with a **fresh** key after a claim was already refunded was treated
  as a replay and returned `200` instead of a conflict;
* two different claims of the same tenant refunded at the exact same moment
  produced two ledger entries but the wallet balance only reflected **one** of
  the debits (lost update);
* during concurrent requests, more than one `approved` transition and more
  than one `approved`/`refunded` audit event could be recorded for the same
  claim.

### Incident B — terminal claims roll back

A browser tab opened while a claim was still `pending` sent its `reject`
(or `approve`) request after the claim had already been refunded. The claim
moved from `refunded` **back to `rejected` / `approved`**, the version
counter was bumped again, and the audit trail recorded the impossible
transition.

In one case the reopened claim was refunded again with a new
`Idempotency-Key` — a second payout for the same claim.

The `expected_version` field is parsed by the API layer but the service does
not seem to enforce it: requests that should be `409 version_conflict` are
accepted with `200`. Transitions that the lifecycle forbids
(e.g. `rejected → approved`, `approved → rejected`,
`refunded → approved`) are also accepted.

## Your task

Fix the implementation so that the service upholds
[`initial/docs/API.md`](initial/docs/API.md) under retries, concurrency and
stale clients.

The visible reproductions in
[`initial/billing/tests/test_reported_bugs.py`](initial/billing/tests/test_reported_bugs.py)
fail on the starter workspace; the functional tests in
[`initial/billing/tests/test_api.py`](initial/billing/tests/test_api.py) pass
and must keep passing.

### Acceptance criteria

The reviewer's independent verifier is
[`verifier/verify.py`](verifier/verify.py); all of the following are checked
through the public HTTP API only.

**A. Lifecycle and optimistic concurrency**

1. Only these transitions are legal: `pending → approved` (approve),
   `pending → rejected` (reject), `approved → refunded` (refund).
   `rejected` and `refunded` are terminal; anything else is
   `409 invalid_transition` and must not change the claim.
2. Every `approve` / `reject` / `refund` request carries an integer
   `expected_version`. A transition may be committed only if
   `expected_version` equals the claim's current `version`; otherwise
   `409 version_conflict` with **no side effects** (no state change, no
   version bump, no ledger entry, no wallet change, no audit event).
   If `expected_version` is stale **and** the current status forbids the
   action, either `409 version_conflict` or `409 invalid_transition` is
   acceptable (the same rule as `initial/docs/API.md`).
3. A successful transition bumps `version` by exactly 1. When several
   requests with the same `expected_version` race, at most one may succeed.
4. A stale request can never move a terminal claim back to an earlier state.
   `refunded` / `rejected` can never become `approved` / `rejected` again,
   and no second payout can be produced by replaying an old action.

**B. Refund idempotency**

5. `Idempotency-Key` is required and scoped to the tenant. Repeating the
   refund with the same key for the same claim returns `200` with the **same**
   `ledger_entry` and changes nothing (no new ledger row, no wallet debit, no
   audit event, no version change). A replay is recognised even when the
   retried body's `expected_version` is stale.
6. Reusing a key for a **different** claim returns
   `409 idempotency_conflict` and moves no money.
7. After a claim is refunded, a refund with a **new** key is a conflict
   (`409`), not a replay.
8. Concurrent duplicates (same key, same claim) must yield exactly one ledger
   entry, one debit and one `refunded` audit event. Concurrent duplicates may
   return the same `200` replay or a retryable `409`; a later retry must
   replay `200` with the winning entry. No request may return a 5xx.
9. Concurrent requests with different keys for the same claim: exactly one may
   succeed, all others get `409`. Concurrent use of one key on two different
   claims: at most one may succeed.

**C. Wallet, ledger and audit invariants**

10. Each refunded claim has exactly one `refund` ledger entry with
    `amount_cents == -claim.amount_cents`; the wallet is debited exactly once
    per refunded claim.
11. Two approved claims of the same tenant refunded concurrently must both be
    debited: final `wallet.balance_cents == opening_balance_cents − Σ refunded`.
    `wallet.balance_cents == opening_balance_cents + SUM(ledger.amount_cents)`
    and `wallet.balance_cents >= 0` always hold.
12. A refund whose amount exceeds the wallet balance must be rejected with
    `409 insufficient_funds` and **no side effects** (claim stays `approved`,
    version unchanged, no ledger entry, no audit event, balance unchanged).
    The same holds after earlier debits; a balance exactly equal to the
    amount is allowed. Two simultaneous refunds for which the wallet can
    cover either refund alone, but not both, must let exactly one through
    (the other gets `409 insufficient_funds`) and must never make
    `wallet.balance_cents` negative.
13. Each successful transition appends exactly one audit event
    (`approved` / `rejected` / `refunded`); failed requests and replays append
    none. `GET /api/claims/{id}/events/` lists them in order.
14. Tenant isolation is preserved: another tenant's claim is `404`, lists and
    money endpoints are tenant-scoped.
15. All existing API shapes, error codes, model/field names and table names
    stay as documented; schema changes need a migration.

**D. General**

16. No 5xx responses under any of the above races; no deadlocks.
17. The fix must live in the application/database layer — several application
    workers share one PostgreSQL database (a process-local lock is not
    sufficient). Any mechanism is accepted: row locks, conditional updates,
    advisory locks, unique constraints, or a combination.
18. Existing functional behavior (creation, validation, reject flow,
    insufficient-funds handling, tenant isolation, ledger/events endpoints)
    keeps working.

## Environment and commands

The starter workspace lives in `initial/`. Work on a copy of it.

**Every block below starts at the repository root** — the directory that
contains `initial/`, `solution/` and `verifier/` (replace
`<repository-root>` with its path). If a previous block left you inside
`initial/`, `cd <repository-root>` first: the `cp -R initial ...` commands
below are relative to the repository root, not to `initial/`.

### 1) Set up the starter workspace

```bash
cd <repository-root>
cd initial
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt            # pinned Django, psycopg, pgserver

# PostgreSQL — choose ONE:
docker compose up -d                           # (a) postgres:16 on 127.0.0.1:5432
export PGHOST=127.0.0.1 PGPORT=5432 PGUSER=refundflow PGPASSWORD=refundflow PGDATABASE=refundflow
# OR
eval "$(python scripts/dev_postgres.py --export)"   # (b) bundled pgserver, no Docker

python manage.py migrate
python manage.py seed_demo                      # optional demo data
python manage.py test billing                  # visible tests: 13 pass, 4 fail on starter
cd <repository-root>                           # back to the repository root
```

### 2) Try the reference solution on a fresh copy

```bash
cd <repository-root>
cp -R initial /tmp/refundflow-fixed
git -C /tmp/refundflow-fixed apply "$PWD/solution/fix.patch"
python verifier/verify.py --repo /tmp/refundflow-fixed    # -> PASS 39/39
```

### 3) Run the independent acceptance verifier

```bash
cd <repository-root>
python verifier/verify.py --repo initial                      # -> FAIL 18/39
python verifier/verify.py --repo <your-fixed-workspace>       # -> PASS 39/39 when solved
python scripts/run_matrix.py                                  # all 10 cases, see matrix.md
```

The verifier needs PostgreSQL. With `PGHOST` unset it starts a temporary
bundled pgserver (installed by `requirements-dev.txt`); otherwise it uses the
standard `PGHOST/PGPORT/PGUSER/PGPASSWORD` variables. `VERIFIER_DB_NAME`
defaults to `refundflow_verify` and is dropped/recreated on every run.

## Deliverable

A modified copy of `initial/` (the full workspace) whose diff you can also
express as a patch against `initial/`. State the approach briefly.

* Keep the URL contract, error codes, model/field names and `db_table` names.
* Add a Django migration for any schema change.
* Do not weaken, skip or delete the visible tests; the verifier does not read
  your tests and runs against a fresh copy of your workspace.
* No new runtime dependencies are required (Django + psycopg only).

## Hints / where to look

* `billing/services.py` — `approve_claim`, `reject_claim`, `refund_claim`,
  and the helpers they use.
* `billing/models.py` — `Claim.version`, `LedgerEntry.idempotency_key`
  (note the non-unique index), `Wallet.balance_cents`.
* `initial/docs/API.md` — normative contract for versions, idempotency and
  concurrency.
* PostgreSQL specifics that help: `SELECT ... FOR UPDATE`, conditional
  `UPDATE ... WHERE` with `F()` expressions, partial unique constraints,
  `pg_advisory_xact_lock()`.
