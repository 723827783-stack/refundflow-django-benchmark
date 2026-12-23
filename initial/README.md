# RefundFlow — starter workspace

RefundFlow is a small multi-tenant refund-approval service: tenants submit
refund claims, approvers approve or reject them, and finance refunds approved
claims from a pre-funded tenant wallet, recording every movement in an
append-only ledger.

This is the **starter** (buggy) workspace for a benchmark task.  See the
repository-level `TASK.md` for the assignment and `docs/API.md` for the
normative HTTP contract.

## Stack

* Python 3.11+ (3.12 tested)
* Django 5.2
* PostgreSQL 16 + psycopg 3
* No other runtime dependencies

## Quick start (PostgreSQL in Docker)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

docker compose up -d          # postgres:16 on 127.0.0.1:5432 (db/user/pass: refundflow)
export PGHOST=127.0.0.1 PGPORT=5432 PGUSER=refundflow PGPASSWORD=refundflow PGDATABASE=refundflow

python manage.py migrate
python manage.py seed_demo
python manage.py runserver 127.0.0.1:8000
```

## Quick start without Docker (pgserver, this is how the reference run was made)

`pgserver` bundles PostgreSQL 16 binaries and stores data in `.pgdata/`:

```bash
pip install -r requirements-dev.txt
eval "$(python scripts/dev_postgres.py --export)"   # exports PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE
python manage.py migrate
python manage.py seed_demo
python manage.py runserver 127.0.0.1:8000
```

`scripts/dev_postgres.py --start` prints the connection facts; `--stop` stops
the server and removes `.pgdata/`.

## Try the API

```bash
curl -s -H 'X-Tenant: acme' http://127.0.0.1:8000/api/claims/ | head
curl -s -X POST -H 'Content-Type: application/json' -H 'X-Tenant: acme' \
     -d '{"reference":"ACME-1004","customer_name":"F. Example","amount_cents":12500}' \
     http://127.0.0.1:8000/api/claims/
```

## Tests

```bash
python manage.py test billing
```

The test suite includes reproductions of the two reported incidents
(`billing/tests/test_reported_bugs.py`) which fail on this starter code, plus
functional tests (`billing/tests/test_api.py`) that pass today and must keep
passing.

## Layout

```
manage.py
refundflow/            Django project (settings, urls)
billing/
  models.py            Tenant, Wallet, Claim, LedgerEntry, AuditEvent
  services.py          claim lifecycle: create / approve / reject / refund
  views.py             JSON endpoints
  urls.py
  migrations/
  management/commands/ seed_tenant.py, seed_demo.py
  tests/               visible tests (functional + reported-bug reproductions)
scripts/dev_postgres.py
docs/API.md            normative API contract and concurrency requirements
```

## Env variables

| variable | default |
|---|---|
| `PGHOST` | `127.0.0.1` |
| `PGPORT` | `5432` |
| `PGUSER` | `refundflow` |
| `PGPASSWORD` | `refundflow` |
| `PGDATABASE` | `refundflow` |
| `DJANGO_SECRET_KEY` | dev-only default |
| `DJANGO_DEBUG` | `1` |
