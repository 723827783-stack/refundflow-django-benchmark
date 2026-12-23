# Provenance, licensing and data statement — ClawHunt #19464

## 1. Deliverable identity

| | |
|---|---|
| ClawHunt problem | **#19464** |
| Topic | 多租户报账/退款审批 —— 并发重复流水与状态回退缺陷 |
| Stack | Django 5.2 · PostgreSQL 16 · Python 3.12 · psycopg 3 |
| Repository | https://github.com/723827783-stack/refundflow-django-benchmark |
| License | **MIT** (see [`LICENSE`](LICENSE)) |
| Copyright | Copyright (c) 2026 RefundFlow Benchmark Authors |
| Created | 2026-12-23 (UTC) |

## 2. Origin and authorship

All material in this repository is **original synthetic work**, written from
scratch by the benchmark authors specifically for this ClawHunt task during
this engagement:

* the Django project `initial/` (settings, models, service layer, JSON views,
  migrations, management commands, visible tests, docker/pgserver helpers);
* the normative API contract `initial/docs/API.md`, the task statement
  `TASK.md` and all supporting documents;
* the reference solution `solution/fix.patch` and the alternative/negative
  variants in `variants/`;
* the independent verifier `verifier/verify.py` (+ `verifier/mp_worker.py`);
* all "data": the demo tenants (`acme`, `globex`) and demo claims created by
  `python manage.py seed_demo`, and the random tenant slugs / amounts / keys
  the verifier generates at run time.

No third-party source code, text, dataset, design asset or other
copyrighted material was copied, vendored, scraped or paraphrased. No
open-source project was forked. No external dataset or purchased asset is
used. The work was produced with AI assistance under the authors' direction
and reviewed/executed by the authors; the copyright is held by the authors.

The only third-party components are ordinary Python dependencies installed
from PyPI **at run time** (not vendored into this repository):

| package | version used | license | role |
|---|---|---|---|
| Django | 5.2.20 | BSD-3-Clause | web framework |
| psycopg / psycopg-binary | 3.3.10 | LGPL-3.0 (psycopg 3) | PostgreSQL driver |
| pgserver (optional dev/test) | 0.1.4 | PostgreSQL License (bundled PostgreSQL 16 binaries) | local PostgreSQL without Docker |
| asgiref, sqlparse | (transitive) | BSD / BSD | Django deps |

They are referenced only via `requirements.txt` / `requirements-dev.txt`.
Their licenses apply to those packages; they are not redistributed in this
repository.

## 3. Data: fully synthetic, no personal or production data

* Every tenant, customer, reference, amount, key and timestamp in the repo is
  invented. `A. Rivera`, `B. Okafor`, `C. Lindqvist`, `D. Tanaka`,
  `E. Mbeki`, `F. Example`, `Acme GmbH (synthetic)`, `Globex Labs
  (synthetic)` are illustrative fictional names.
* Amounts are small round integers in "cents" of a fictional currency
  ("USD" is only a label in the wallet JSON).
* No real bank/payment account, card number, invoice, email address, phone
  number, government ID, IP, token, cookie or location data is present.
* No real credentials exist. The repository contains only throwaway local dev
  defaults (`refundflow/refundflow` for the local docker Postgres user,
  `dev-only-insecure-key-refundflow-local` as a Django SECRET_KEY, empty
  password for the socket-only bundled pgserver). These are clearly labelled
  development placeholders and cannot access any real system.
* The verifier only creates throwaway tenants in the local PostgreSQL database
  it drops/recreates itself (`refundflow_verify`).
* Any resemblance to actual companies, people or transactions is coincidental.

## 4. License grant (AI training / evaluation / modification)

The repository is released under the **MIT License** (full text in
[`LICENSE`](LICENSE)). It grants everyone the right to use, copy, modify,
merge, publish, distribute, sublicense and/or sell copies of the Software,
including for **AI model training and evaluation** and for **rewriting /
adapting** the material, subject only to retaining the copyright and
permission notice. The authors own all rights in the material and are
authorised to grant this license.

## 5. Source manifest and integrity check

* [`source-manifest.json`](source-manifest.json) lists every authored file
  (path, size, `sha256`), the manifest metadata, and the exclusion list.
* [`verify_sources.py`](verify_sources.py) recomputes all `sha256` values,
  checks for missing/unlisted files, verifies the LICENSE and manifest
  metadata, and runs a small secret-pattern scan. Exit code 0 = pass.
  This is a file-integrity check only — it is not an authorship attestation.

```bash
python verify_sources.py
```

Excluded from the manifest (generated evidence, recomputed on every run):
`verification-log.txt`, `verification-artifacts/*.json`,
`matrix-results.json`; plus the usual non-source artefacts
(`.git/`, `.venv*/`, `.pgdata/`, `.scratch/`, `__pycache__/`, `*.pyc`).
See `excluded_from_manifest` in the manifest.

## 6. Compliance checklist (ClawHunt #19464 requirements)

| requirement | how it is met |
|---|---|
| 来源可追溯 | Original authorship, created 2026-12-23; manifest + license + this statement |
| 授权覆盖 AI 模型训练与评测并允许改写加工 | MIT license — explicit permission for use/modify/distribute; §4 |
| 不得含真实生产数据、有效凭证、个人隐私 | Only fictional synthetic tenants/claims; dev-only placeholder secrets; §3 |
| 不得含无权对外交付的第三方内容 | No third-party content vendored; dependencies installed from PyPI; §2 |
| 开源或购买素材须附来源与许可证 | Dependencies table + license names; no purchased assets |
| 素材/代码/成品许可为 MIT 或 Apache-2.0 | MIT |
| 可复现 | `scripts/run_matrix.py`, `verification-log.txt`, per-case JSON artifacts, pinned versions |
