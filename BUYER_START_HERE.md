# Buyer start here — ClawHunt #19464 · RefundFlow

**What this is.** A complete, original, synthetic **Django 5.2 + PostgreSQL 16
bug-fix** benchmark item: a multi-tenant refund-approval service with duplicate
refund ledger entries under concurrency/retries and terminal-state rollbacks
from stale requests. Repository:
https://github.com/723827783-stack/refundflow-django-benchmark

**Current code / verifier commit:** `a0550499ddddb728bc67ff15ad3223dca93afd31`
(`git rev-parse HEAD`; this `BUYER_START_HERE.md` was added by a later
docs-only commit — `git log -1 -- BUYER_START_HERE.md`).

> **Note on versions.** The ClawHunt delivery record / `delivery_check` was
> recorded at first submission against `01d4669…`. The corrected delivery
> message points at `a055049…` (= current HEAD). Changes between the two are
> listed in [What changed after submission](#what-changed-after-submission).

## The 5 acceptance criteria → where to look

| # | Criterion | Evidence (current commit) |
|---|---|---|
| 1 | 完整题包：任务说明、初始 workspace、参考解、verifier 齐全 | `TASK.md` (task + full acceptance criteria), `initial/` (runnable buggy Django project), `solution/fix.patch`, `verifier/verify.py` |
| 2 | 环境能独立启动并稳定复现 | `initial/requirements*.txt` pinned; `initial/scripts/dev_postgres.py` / `docker-compose.yml`; verifier auto-starts a bundled PostgreSQL 16 (`pgserver 0.1.4`) when `PGHOST` is unset; `initial/` is deterministic seed_demo; `matrix.md` 10 cases; `verification-artifacts/01–10`; `verification-log.txt` |
| 3 | verifier 独立设计复核，覆盖功能与回归，含正确性检查，适用时含性能/交互 | 39 black-box checks: `api` 8, `state` 13, `idem` 8, `wallet` 2, `concurrency` 8 (real parallel HTTP + a 4-process race, DB `pg_sleep` triggers). **Honest caveat:** there is no separate named-human-engineer review record; QA/review fixes are recorded in commits `88d0c19` / `a055049` and the authors executed the evidence. |
| 4 | 不完整实现与规避测试不通过；不同正确实现均通过 | `matrix.md` / `matrix-results.json` (10/10 as expected): `initial` **FAIL 18/39**; `reference` **PASS 39/39**; `variant-b-optimistic-cas` **PASS**; `variant-c-advisory-lock` **PASS**; 4 incomplete **FAIL** (27, 28, 37, 36 of 39); `cheat-inprocess-lock` **FAIL 38/39**; `cheat-delete-tests` **FAIL 18/39** |
| 5 | 附来源与授权说明 | `LICENSE` (MIT), `justification.md`, `source-manifest.json` (SHA-256 of every authored file), `verify_sources.py`, all data synthetic |

Read first if you only have two minutes: **`matrix.md`** (one table),
**`verification-artifacts/02-reference.json`** (reference PASS 39/39),
**`verification-log.txt`** (raw evidence).

## Reproduce in 3 commands (clean clone; Python 3.12, network for pip)

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r initial/requirements-dev.txt
python verifier/verify.py --repo initial
cp -R initial /tmp/refundflow-fixed && git -C /tmp/refundflow-fixed apply "$PWD/solution/fix.patch" && python verifier/verify.py --repo /tmp/refundflow-fixed
```

- Starter expected: `TOTAL 39 PASS 18 FAIL 21 ; RESULT: FAIL`.
- Reference expected: `TOTAL 39 PASS 39 FAIL 0 ; RESULT: PASS`.
- If `PGHOST` is unset the verifier starts a throwaway PostgreSQL 16 via
  `pgserver` itself; it creates its own `refundflow_verify` database. Full
  matrix (10 cases, 4 correct + 4 incomplete + 2 cheat + baseline):
  `python scripts/run_matrix.py`.
- `python verify_sources.py` → manifest hashes, MIT license and secret scan OK.

## What changed after submission

`01d4669` (first delivery) → **`a055049`**:

- `45ed646` fix `requirements-dev.txt`: pin `pgserver==0.1.4` (the previous
  `>=0.2.6` does not exist on PyPI) and regenerate the manifest.
- `88d0c19` address review: add **funds/overdraft checks**, harden the matrix
  runner and log.
- `7f7da61` / `910ee25` remove a superseded artifact path after renaming to 09/10.
- `a055049` tighten criterion 12 wording; clear stale matrix summary before
  running.

The full per-case matrix and 39 checks are unchanged in spirit; `matrix.md`
was regenerated afterwards.

## Known limitations (please judge these, not a sales line)

- **Criterion 3, "由工程师独立设计复核":** the verifier and evidence were
  produced and executed by the authors with AI assistance; there is no
  separate named human-engineer sign-off in this repo (`justification.md` §2
  states the AI-assistance and authorship basis).
- **Scope:** Django app ≈ 600 LOC; difficulty is *medium* by design. It is a
  correctness/concurrency task, not a performance benchmark. Concurrency
  checks use real parallel requests and a 4-process race widened by temporary
  PostgreSQL `pg_sleep` triggers — deterministic here, but timing-sensitive
  tests can vary on a heavily loaded machine.
- **Environment:** recorded evidence is macOS arm64, Python 3.12.16, Django
  5.2.20, psycopg 3.3.10, PostgreSQL 16.2 via `pgserver 0.1.4`. The Docker
  Postgres path is provided but is not the path the recorded evidence used.
- **Data:** 100 % synthetic tenants/claims/amounts; no real data, PII or
  credentials.

## One-command integrity check

```bash
python verify_sources.py     # file hashes match source-manifest.json, MIT license, secret scan clean
```
