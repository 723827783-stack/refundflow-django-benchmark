# RefundFlow — Django + PostgreSQL bug-fix benchmark item

A complete, reproducible **Django 5.2 + PostgreSQL 16** bug-fix benchmark item:
a multi-tenant refund-approval service with **duplicate refund ledger entries
under concurrency/retries** and **terminal-state rollbacks from stale
requests**. Built for ClawHunt problem **#19464**.

**Repository:** https://github.com/723827783-stack/refundflow-django-benchmark

| What | Where |
|---|---|
| Problem statement, acceptance criteria | [`TASK.md`](TASK.md) |
| Starter workspace (buggy baseline) | [`initial/`](initial/) — starts with `initial/README.md` |
| Normative API contract | [`initial/docs/API.md`](initial/docs/API.md) |
| Reference solution patch | [`solution/fix.patch`](solution/fix.patch) |
| Independent acceptance verifier | [`verifier/verify.py`](verifier/verify.py) — 39 checks |
| Pass/fail matrix | [`matrix.md`](matrix.md) · [`matrix-results.json`](matrix-results.json) · [`verification-artifacts/`](verification-artifacts/) |
| Raw command log | [`verification-log.txt`](verification-log.txt) |
| Provenance, licenses, source manifest | [`justification.md`](justification.md) · [`LICENSE`](LICENSE) · [`source-manifest.json`](source-manifest.json) |
| Source integrity checker | [`verify_sources.py`](verify_sources.py) |
| Alternate solutions & negative controls | [`variants/`](variants/) |
| Reproduce the whole matrix | [`scripts/run_matrix.py`](scripts/run_matrix.py) |

## The task in one paragraph

RefundFlow lets a tenant's support agent create a refund claim
(`pending`), an approver approve or reject it, and finance refund an
`approved` claim from a pre-funded tenant wallet. The starter code passes its
happy-path tests but: (1) concurrent or retried refunds create **multiple
ledger entries / wallet debits** for one claim, an `Idempotency-Key` can be
reused on another claim, and concurrent refunds of two different claims lose a
wallet update; (2) `expected_version` is never enforced and terminal states
are not guarded, so a **stale request can roll a `refunded` claim back** to
`approved`/`rejected` and trigger a second payout. The solver must make the
service satisfy the contract in [`initial/docs/API.md`](initial/docs/API.md)
under real parallelism (PostgreSQL-level, multi-process safe), while keeping
the API and existing behavior intact.

Difficulty: **medium** — the code is small (one Django app, ~600 lines), but a
correct fix needs several coordinated mechanisms (atomic version-checked
transitions, idempotency keyed in the database, wallet update that cannot be
lost) and must not break tenant isolation or the existing state machine.

## Verify it yourself (≈2 minutes)

```bash
# 1. Python deps (Django 5.2, psycopg 3, optional pgserver for an embedded Postgres 16)
python3 -m venv .venv && source .venv/bin/activate
pip install -r initial/requirements-dev.txt

# 2. Either use Docker Postgres ...
#    (cd initial && docker compose up -d; export PGHOST=127.0.0.1 PGPORT=5432 PGUSER=refundflow PGPASSWORD=refundflow PGDATABASE=refundflow)
#    ... or let the verifier auto-start the bundled pgserver (it does this when PGHOST is unset)

# 3. Baseline must FAIL
python verifier/verify.py --repo initial
#    -> TOTAL 39 PASS 18 FAIL 21 ; RESULT: FAIL ; exit 1

# 4. Reference fix must PASS (work on a copy)
cp -R initial /tmp/refundflow-fixed
git -C /tmp/refundflow-fixed apply "$PWD/solution/fix.patch"
python verifier/verify.py --repo /tmp/refundflow-fixed
#    -> TOTAL 39 PASS 39 FAIL 0 ; RESULT: PASS ; exit 0

# 5. Whole matrix (10 cases: 3 correct implementations, 4 incomplete, 2 cheat, baseline)
python scripts/run_matrix.py
```

`verifier/verify.py` accepts `--json-out report.json` and `--only <id-prefix>`.
If `PGHOST` is unset it tries to start a temporary PostgreSQL 16 via
`pgserver` (installed by `requirements-dev.txt`); otherwise it uses the
standard `PGHOST/PGPORT/PGUSER/PGPASSWORD` env vars. The verifier recreates the
`refundflow_verify` database, runs the candidate's migrations and never touches
the `refundflow` dev database. See [`verifier/README.md`](verifier/README.md).

## Repo map

```
TASK.md                         problem statement + acceptance criteria
initial/                        starter workspace (buggy) — a standalone Django project
  manage.py  refundflow/  billing/{models,services,views,urls}.py
  docs/API.md                   normative contract
  billing/tests/                visible tests (13 pass / 4 fail on starter)
  scripts/dev_postgres.py       optional pgserver helper (no Docker needed)
  docker-compose.yml            postgres:16-alpine
solution/fix.patch              reference solution (git apply against initial/)
verifier/verify.py              39 black-box acceptance checks incl. real concurrency
verifier/mp_worker.py           subprocess worker for the multi-process race check
variants/*.patch                2 alternative correct solutions + 6 negative controls
verification-artifacts/*.json   per-case verifier reports (machine readable)
verification-log.txt            raw transcript of the commands that produced it all
matrix.md / matrix-results.json pass/fail matrix and its source data
scripts/run_matrix.py           applies every patch to a fresh copy and re-runs the verifier
source-manifest.json            sha256 of every authored file
verify_sources.py               recompute + check the manifest, license and secret scan
justification.md                origin/source statement, licensing, data-synthesis notes
LICENSE                         MIT
```

## Verification summary

39 verifier checks in five groups — `api` (8), `state` (13), `idem` (8),
`wallet` (2), `concurrency` (8). The concurrency checks fire 6 real parallel
HTTP requests (or 4 separate OS processes for the multi-process check) against
the candidate and use temporary PostgreSQL `BEFORE INSERT/UPDATE`
`pg_sleep(0.35)` triggers to widen the race window deterministically (the race
does not depend on scheduling luck). See [`matrix.md`](matrix.md) for the full
table; summary:

| case | result |
|---|---|
| `initial` (buggy baseline) | **FAIL** 18/39 |
| `reference` (row locks + version checks + ledger uniqueness) | **PASS** 39/39 |
| `variant-b` (optimistic CAS + `F()` debit + idempotency table) | **PASS** 39/39 |
| `variant-c` (`pg_advisory_xact_lock` + conditional wallet debit) | **PASS** 39/39 |
| `incomplete-lock-only` | FAIL 27/39 |
| `incomplete-version-only` | FAIL 28/39 |
| `incomplete-no-wallet-lock` | FAIL 37/39 |
| `incomplete-no-funds-check` (balance guard removed) | FAIL 36/39 |
| `cheat-inprocess-lock` (threading.RLock only, no DB constraint) | FAIL 38/39 |
| `cheat-delete-tests` | FAIL 18/39 |

Reproduced from a clean copy on 2026-12-23 (see `verification-log.txt`):
Python 3.12.16, Django 5.2.20, psycopg 3.3.10, PostgreSQL 16.2 (pgserver
0.1.4), macOS arm64 (Darwin 27.2.0).

## Provenance and license

Everything in this repository is **original synthetic work** written from
scratch for this benchmark item: code, tests, docs and the demo data
(fictional tenant/customer names and amounts). No real production data,
personal data, credentials or third-party content is included. It is released
under the **MIT License** (see [`LICENSE`](LICENSE)), which permits use,
modification, redistribution, AI-model training and evaluation. Details, the
dependency license list and the source-manifest method are in
[`justification.md`](justification.md); `python verify_sources.py` recomputes
the SHA-256 of every authored file.
