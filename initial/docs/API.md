# RefundFlow HTTP API contract (v1)

This document is the normative contract for the RefundFlow service. The
implementation in `billing/` is expected to match it.

All endpoints speak JSON (UTF-8). Tenant context is supplied with the
`X-Tenant: <tenant-slug>` request header unless stated otherwise.

## Error format

Non-2xx responses look like:

```json
{"error": {"code": "version_conflict", "message": "expected_version does not match the claim version"}}
```

| HTTP | `error.code` | When |
|------|----------------|------|
| 400 | `invalid_json` | Body is not a JSON object |
| 400 | `validation_error` | Missing/invalid field |
| 400 | `tenant_required` | No `X-Tenant` header |
| 400 | `idempotency_key_required` | Refund called without `Idempotency-Key` |
| 404 | `tenant_not_found` | Unknown tenant slug |
| 404 | `claim_not_found` | Claim does not exist **for this tenant** |
| 405 | `method_not_allowed` | Wrong HTTP method |
| 409 | `duplicate_tenant` | Tenant slug already exists |
| 409 | `duplicate_reference` | `reference` already used by another claim of the same tenant |
| 409 | `version_conflict` | `expected_version` does not match the claim's current `version` |
| 409 | `invalid_transition` | The action is not allowed from the claim's current status |
| 409 | `insufficient_funds` | Wallet balance is lower than the claim amount |
| 409 | `idempotency_conflict` | Same `Idempotency-Key` was already used for a different claim |

## Lifecycle

```
pending --approve--> approved --refund--> refunded
pending --reject---> rejected
```

`rejected` and `refunded` are terminal. There is no transition out of them.

## Claim object

```json
{
  "id": "9f2c...uuid",
  "tenant": "acme",
  "reference": "ACME-1001",
  "customer_name": "A. Rivera",
  "description": "Damaged item on delivery",
  "amount_cents": 24900,
  "status": "pending",
  "version": 1,
  "created_by": "alice",
  "decided_by": null,
  "reject_reason": "",
  "refunded_at": null,
  "created_at": "2026-01-01T00:00:00+00:00",
  "updated_at": "2026-01-01T00:00:00+00:00"
}
```

`version` starts at `1` on creation and increases by exactly `1` on every
successful transition. `approved`/`rejected` set `decided_by` to the actor;
`refund` sets `decided_by`, `refunded_at`; `reject` sets `reject_reason`.

## Endpoints

### `GET /api/health/`

No tenant header required. `200 {"status": "ok", "service": "refundflow"}`.

### `POST /api/tenants/`

Provisioning helper used by the demo and by tests.

Request: `{"slug": "acme", "name": "Acme GmbH", "opening_balance_cents": 500000}`
(`opening_balance_cents` optional, default `0`, non-negative integer).
`slug` matches `^[a-z0-9][a-z0-9-]{1,62}$`.

`201` response:

```json
{"slug": "acme", "name": "Acme GmbH",
 "wallet": {"balance_cents": 500000, "opening_balance_cents": 500000, "version": 0, "currency": "USD"}}
```

### `GET /api/claims/` and `POST /api/claims/`

`GET`: lists the tenant's claims, newest first. Optional `?status=pending`.
Response: `{"count": n, "results": [Claim, ...]}`.

`POST`: body

```json
{"reference": "ACME-1001", "customer_name": "A. Rivera", "amount_cents": 24900,
 "description": "optional", "created_by": "optional, default system"}
```

`amount_cents` must be a positive integer; `reference` is unique per tenant;
`customer_name` is required. `201` + Claim object (status `pending`,
`version` 1). Also appends a `created` audit event.

### `GET /api/claims/{claim_id}/`

`200` + Claim object. A claim belonging to another tenant is a `404
claim_not_found` (do not reveal its existence).

### `POST /api/claims/{claim_id}/approve/`

Body: `{"actor": "carol", "expected_version": 1}` → `200` + Claim.
Allowed only from `pending`.

### `POST /api/claims/{claim_id}/reject/`

Body: `{"actor": "carol", "expected_version": 1, "reason": "optional"}` → `200` + Claim.
Allowed only from `pending`.

### `POST /api/claims/{claim_id}/refund/`

Headers: `X-Tenant`, `Idempotency-Key` (1–128 chars).
Body: `{"actor": "finance", "expected_version": 2}`.

On first success the claim moves `approved → refunded`, the wallet is debited
by `amount_cents`, a `refund` ledger entry with `amount_cents = -amount_cents`
is appended, and one `refunded` audit event is recorded.

`200` response:

```json
{"claim": { ... }, "ledger_entry": {"id": "...", "claim_id": "...", "kind": "refund",
 "amount_cents": -24900, "idempotency_key": "...", "memo": "...", "created_at": "..."},
 "replayed": false}
```

Allowed only from `approved` (or as an idempotent replay, below).
Wallet balance below the claim amount → `409 insufficient_funds` with no
side effects.

### `GET /api/wallet/`

`200 {"balance_cents": ..., "opening_balance_cents": ..., "version": ..., "currency": "USD"}`.

### `GET /api/ledger/`

`200 {"count": n, "results": [LedgerEntry, ...]}`, ordered oldest first.
A ledger entry is never modified or deleted.

### `GET /api/claims/{claim_id}/events/`

`200 {"count": n, "results": [{"id": 1, "event": "created"|"approved"|"rejected"|"refunded", "actor": "...", "detail": {...}, "created_at": "..."}, ...]}`
in append order.

## Optimistic concurrency (`expected_version`)

Every `approve`, `reject` and `refund` request carries an integer
`expected_version` (a missing/non-integer value is a `400 validation_error`).

* A transition may be applied **only** if `expected_version` equals the
  claim's current `version` at the moment the transition is committed.
  Otherwise: `409 version_conflict`, and **no** side effects (no state change,
  no version bump, no ledger entry, no wallet change, no audit event).
* If `expected_version` matches but the current status does not allow the
  action: `409 invalid_transition`, no side effects.
* If both are wrong, either `version_conflict` or `invalid_transition` is
  acceptable.
* Successful transitions bump `version` by exactly 1.
* When several requests with the same `expected_version` race, at most one may
  succeed; the others get a 409.

## Refund idempotency

`Idempotency-Key` is scoped to the tenant. A key identifies at most one
refund operation.

1. **Replay (same key, same claim).** Repeating the refund request with the
   same key and the same claim returns `200` with the **same**
   `ledger_entry` and does not create another ledger entry, does not change
   the wallet, does not change the claim (status/version), and does not append
   another audit event. A replay is recognised even when the retried body's
   `expected_version` is stale — the original successful response wins over
   the version check.
2. **Key reuse (same key, different claim).** Using a key that already
   refunded another claim returns `409 idempotency_conflict` and moves no
   money.
3. **Concurrent duplicates (same key, same claim).** When several identical
   requests arrive at once, the outcome must be exactly one ledger entry, one
   wallet debit and one `refunded` audit event. Concurrent duplicates may
   either all return `200` with the same `ledger_entry`, or some may return a
   retryable `409`; a later retry with the same key must then replay `200`
   with the winning ledger entry. No request may return a 5xx.
4. **Concurrent different keys (same claim).** Exactly one request may
   succeed; every other request gets a 409.
5. **Concurrent same key on different claims.** At most one may succeed; the
   other gets a 409 (typically `idempotency_conflict`) and no second ledger
   entry is created.

## Concurrency and consistency requirements

Under real parallel requests the service must preserve all of the following:

* At most one ledger entry (and one wallet debit, one `refunded` audit event)
  per claim, ever.
* At most one successful transition per claim version; `version` sequences
  are gap-free.
* No terminal state is ever flipped back to an earlier state; a request that
  started when the claim was `pending` and lands after the refund cannot
  change anything (`409`, state stays `refunded`).
* Two different claims of the same tenant refunded at the same time must both
  debit the wallet (no lost wallet update): the final balance equals
  `opening_balance_cents - sum(refunded amounts)`.
* Invariant: `wallet.balance_cents == opening_balance_cents + SUM(ledger.amount_cents)`
  and `wallet.balance_cents >= 0`.
* Concurrent requests never return a 5xx.
* On PostgreSQL the service is allowed to use row locks, conditional
  `UPDATE`s, unique constraints, advisory locks, or any combination that
  satisfies the contract. Solving this only in Python memory or only in the
  HTTP layer is not sufficient — several application workers share the same
  database.
