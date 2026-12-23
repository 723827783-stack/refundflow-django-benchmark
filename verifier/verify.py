#!/usr/bin/env python3
"""Independent acceptance verifier for the RefundFlow benchmark item.

This verifier is deliberately black-box: it talks to the candidate project
only through its documented HTTP API (Django's test client, in-process) and
the documented PostgreSQL table names (used to install temporary sleep
triggers that widen concurrency race windows).

It never imports billing.services and never reads the candidate's own tests,
so a submission cannot pass by editing or deleting tests, and any correct
implementation of the documented contract is accepted regardless of the
mechanism used (row locks, conditional updates, unique constraints,
advisory locks, ...).

Usage:
    python verifier/verify.py --repo path/to/candidate --json-out report.json

Environment:
    PGHOST, PGPORT, PGUSER, PGPASSWORD  PostgreSQL connection (defaults below)
    VERIFIER_DB_NAME                     database to (re)create for the run
                                         (default: refundflow_verify)
    VERIFIER_ADMIN_DB                    maintenance database (default: postgres)

Exit code 0 iff every check passes.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

# ---------------------------------------------------------------------------
# Small assertion helpers / shared state
# ---------------------------------------------------------------------------

DEFAULT_SLEEP_SECONDS = 0.35
PARALLEL_WORKERS = 6


class CheckFailure(AssertionError):
    """A failed acceptance check."""


def need(condition, message="assertion failed"):
    if not condition:
        raise CheckFailure(message)


def error_code(resp):
    try:
        body = resp.json()
    except Exception:
        return None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return body["error"].get("code")
    return None


def expect_409(resp, allowed_codes=None, label=""):
    prefix = (label + ": ") if label else ""
    need(
        resp.status_code == 409,
        prefix + f"expected HTTP 409, got {resp.status_code}: {resp.content[:300]!r}",
    )
    code = error_code(resp)
    if allowed_codes is not None:
        need(
            code in allowed_codes,
            prefix + f"expected error.code in {sorted(allowed_codes)}, got {code!r}",
        )
    return code


# ---------------------------------------------------------------------------
# HTTP harness (Django test client, in-process)
# ---------------------------------------------------------------------------

class Harness:
    repo = ""

    def raw(self, method, path, *, tenant=None, body=None, idem=None):
        from django.test import Client

        client = Client()
        headers = {}
        if tenant is not None:
            headers["X-Tenant"] = tenant
        if idem is not None:
            headers["Idempotency-Key"] = idem
        if method.upper() == "GET":
            return client.get(path, headers=headers)
        payload = {} if body is None else body
        return client.post(path, data=json.dumps(payload), content_type="application/json", headers=headers)

    # -- provisioning ------------------------------------------------------
    def new_tenant(self, opening_balance_cents=1_000_000):
        slug = "vf-" + uuid.uuid4().hex[:10]
        r = self.raw(
            "POST",
            "/api/tenants/",
            body={"slug": slug, "name": "Verifier " + slug, "opening_balance_cents": opening_balance_cents},
        )
        need(
            r.status_code == 201,
            f"tenant provisioning failed: HTTP {r.status_code}: {r.content[:200]!r}",
        )
        return slug

    def claim(self, slug, *, amount_cents=12500, reference=None, customer_name="Verifier Customer"):
        reference = reference or ("V-" + uuid.uuid4().hex[:10])
        r = self.raw(
            "POST",
            "/api/claims/",
            tenant=slug,
            body={
                "reference": reference,
                "customer_name": customer_name,
                "amount_cents": amount_cents,
                "description": "verifier generated claim",
            },
        )
        need(
            r.status_code == 201,
            f"claim creation failed: HTTP {r.status_code}: {r.content[:300]!r}",
        )
        return r.json()

    # -- reads -------------------------------------------------------------
    def get_json(self, slug, claim_id):
        r = self.raw("GET", f"/api/claims/{claim_id}/", tenant=slug)
        need(r.status_code == 200, f"GET claim {claim_id}: HTTP {r.status_code}: {r.content[:200]!r}")
        return r.json()

    def wallet(self, slug):
        r = self.raw("GET", "/api/wallet/", tenant=slug)
        need(r.status_code == 200, f"GET wallet: HTTP {r.status_code}: {r.content[:200]!r}")
        return r.json()

    def ledger(self, slug):
        r = self.raw("GET", "/api/ledger/", tenant=slug)
        need(r.status_code == 200, f"GET ledger: HTTP {r.status_code}: {r.content[:200]!r}")
        body = r.json()
        need(isinstance(body.get("results"), list), f"ledger response has no results list: {body!r}")
        return body["results"]

    def events(self, slug, claim_id):
        r = self.raw("GET", f"/api/claims/{claim_id}/events/", tenant=slug)
        need(r.status_code == 200, f"GET events: HTTP {r.status_code}: {r.content[:200]!r}")
        return r.json()["results"]

    # -- actions -----------------------------------------------------------
    def approve(self, slug, claim_id, expected_version, actor="verifier-approver"):
        return self.raw(
            "POST",
            f"/api/claims/{claim_id}/approve/",
            tenant=slug,
            body={"actor": actor, "expected_version": expected_version},
        )

    def reject(self, slug, claim_id, expected_version, *, actor="verifier-approver", reason="verifier rejection"):
        return self.raw(
            "POST",
            f"/api/claims/{claim_id}/reject/",
            tenant=slug,
            body={"actor": actor, "expected_version": expected_version, "reason": reason},
        )

    def refund(self, slug, claim_id, expected_version, idempotency_key, actor="verifier-finance"):
        return self.raw(
            "POST",
            f"/api/claims/{claim_id}/refund/",
            tenant=slug,
            body={"actor": actor, "expected_version": expected_version},
            idem=idempotency_key,
        )


def new_key(prefix="vk"):
    return prefix + "-" + uuid.uuid4().hex


# ---------------------------------------------------------------------------
# Sleep triggers: widen the race window deterministically.
# They only sleep inside the DB write itself, so the outcome does not depend
# on Python scheduling luck: all racing requests reach the critical section
# before the first writer commits.
# ---------------------------------------------------------------------------

class sleep_trigger:
    def __init__(self, table, event="INSERT", seconds=DEFAULT_SLEEP_SECONDS):
        self.table = table
        self.event = event
        self.seconds = float(seconds)

    def __enter__(self):
        from django.db import connection

        self._connection = connection
        with connection.cursor() as cur:
            cur.execute("DROP TRIGGER IF EXISTS verifier_sleep_trigger ON " + self.table)
            cur.execute("DROP FUNCTION IF EXISTS verifier_sleep_fn() CASCADE")
            cur.execute(
                "CREATE FUNCTION verifier_sleep_fn() RETURNS trigger AS $$ "
                "BEGIN PERFORM pg_sleep(" + f"{self.seconds:.3f}" + "); RETURN NEW; END; "
                "$$ LANGUAGE plpgsql"
            )
            cur.execute(
                "CREATE TRIGGER verifier_sleep_trigger BEFORE " + self.event + " ON " + self.table
                + " FOR EACH ROW EXECUTE FUNCTION verifier_sleep_fn()"
            )
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            with self._connection.cursor() as cur:
                cur.execute("DROP TRIGGER IF EXISTS verifier_sleep_trigger ON " + self.table)
                cur.execute("DROP FUNCTION IF EXISTS verifier_sleep_fn() CASCADE")
        except Exception:
            pass
        return False


def run_http_parallel(requests):
    """Fire a list of HTTP requests at the same instant from separate threads.

    Each request is a dict: {"path": str, "tenant": str, "body": dict, "idem": str|None}.
    Returns a list of {"status": int|None, "json": dict|None, "error": str|None}.
    """
    n = len(requests)
    barrier = threading.Barrier(n, timeout=60)
    out = [None] * n

    def worker(i):
        from django.db import connections
        from django.test import Client

        try:
            barrier.wait()
            req = requests[i]
            headers = {"X-Tenant": req["tenant"]}
            if req.get("idem") is not None:
                headers["Idempotency-Key"] = req["idem"]
            client = Client()
            resp = client.post(
                req["path"],
                data=json.dumps(req.get("body") or {}),
                content_type="application/json",
                headers=headers,
            )
            try:
                payload = resp.json()
            except Exception:
                payload = None
            out[i] = {"status": resp.status_code, "json": payload, "error": None}
        except Exception as exc:  # an unhandled view exception
            out[i] = {
                "status": None,
                "json": None,
                "error": f"{type(exc).__name__}: {exc}",
            }
        finally:
            try:
                connections.close_all()
            except Exception:
                pass

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    for i in range(n):
        if out[i] is None:
            out[i] = {"status": None, "json": None, "error": "worker did not finish in time"}
    return out


def summarise_parallel(results):
    statuses = [r["status"] for r in results]
    errors = [r["error"] for r in results if r["error"]]
    need(not errors, f"request raised an exception: {errors[:3]}")
    need(all(s is not None for s in statuses), f"missing HTTP status: {statuses}")
    need(not any(s >= 500 for s in statuses), f"5xx response under concurrency: {statuses}")
    return statuses


# ---------------------------------------------------------------------------
# CHECKS
# ---------------------------------------------------------------------------

CHECKS = []


def check(check_id, group):
    def decorator(fn):
        CHECKS.append({"id": check_id, "group": group, "fn": fn})
        return fn

    return decorator


# ------------------------------- api ---------------------------------------

@check("api_health", "api")
def _api_health(h):
    r = h.raw("GET", "/api/health/")
    need(r.status_code == 200, f"health HTTP {r.status_code}")
    need(r.json().get("status") == "ok", f"health payload: {r.content[:200]!r}")


@check("api_create_get_list", "api")
def _api_create_get_list(h):
    slug = h.new_tenant(opening_balance_cents=500_000)
    c = h.claim(slug, amount_cents=24900, customer_name="A. Rivera")
    need(c["status"] == "pending", f"new claim status {c.get('status')!r}")
    need(c["version"] == 1, f"new claim version {c.get('version')!r}")
    need(c["amount_cents"] == 24900, "amount_cents echoed wrong")
    need(bool(c.get("id")), "claim has no id")

    got = h.get_json(slug, c["id"])
    need(got["reference"] == c["reference"], "GET claim returned a different reference")

    r = h.raw("GET", "/api/claims/", tenant=slug)
    need(r.status_code == 200, f"list claims HTTP {r.status_code}")
    body = r.json()
    need(body.get("count") == 1, f"list count {body.get('count')!r}")
    need(body["results"][0]["id"] == c["id"], "list does not contain the created claim")

    w = h.wallet(slug)
    need(w["balance_cents"] == 500_000, f"wallet balance {w.get('balance_cents')!r}")
    need(w["opening_balance_cents"] == 500_000, f"wallet opening {w.get('opening_balance_cents')!r}")


@check("api_create_validation", "api")
def _api_create_validation(h):
    slug = h.new_tenant()
    bad = [
        {"reference": "BAD-1", "customer_name": "X", "amount_cents": 0},
        {"reference": "BAD-2", "customer_name": "X", "amount_cents": -5},
        {"reference": "BAD-3", "customer_name": "X", "amount_cents": "12.5"},
        {"reference": "", "customer_name": "X", "amount_cents": 100},
        {"reference": "BAD-4", "customer_name": "", "amount_cents": 100},
        {"reference": "BAD-5", "customer_name": "X", "amount_cents": 100.5},
    ]
    for body in bad:
        r = h.raw("POST", "/api/claims/", tenant=slug, body=body)
        need(r.status_code == 400, f"expected 400 for {body!r}, got {r.status_code}")
        need(error_code(r) == "validation_error", f"expected validation_error for {body!r}, got {error_code(r)!r}")

    need(h.ledger(slug) == [], "invalid claim creation must not write ledger entries")
    need(h.wallet(slug)["balance_cents"] == 1_000_000, "invalid claim creation moved money")


@check("api_expected_version_validation", "api")
def _api_expected_version_validation(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    for body in ({"actor": "x"}, {"actor": "x", "expected_version": "1"}, {"actor": "x", "expected_version": True}):
        r = h.raw("POST", f"/api/claims/{c['id']}/approve/", tenant=slug, body=body)
        need(r.status_code == 400, f"expected 400 for {body!r}, got {r.status_code}")
    still = h.get_json(slug, c["id"])
    need(still["status"] == "pending" and still["version"] == 1, "invalid request changed the claim")
    r = h.raw("POST", f"/api/claims/{c['id']}/approve/", tenant=slug, body={"expected_version": 1})
    need(r.status_code == 400, f"missing actor should be 400, got {r.status_code}")


@check("api_tenant_context", "api")
def _api_tenant_context(h):
    r = h.raw("GET", "/api/claims/")
    need(r.status_code == 400, f"missing tenant header: HTTP {r.status_code}")
    need(error_code(r) == "tenant_required", f"missing tenant code {error_code(r)!r}")
    r = h.raw("GET", "/api/claims/", tenant="no-such-tenant-" + uuid.uuid4().hex[:8])
    need(r.status_code == 404, f"unknown tenant: HTTP {r.status_code}")
    need(error_code(r) == "tenant_not_found", f"unknown tenant code {error_code(r)!r}")


@check("api_tenant_isolation", "api")
def _api_tenant_isolation(h):
    a = h.new_tenant()
    b = h.new_tenant()
    ca = h.claim(a, amount_cents=11111)

    r = h.raw("GET", f"/api/claims/{ca['id']}/", tenant=b)
    need(r.status_code == 404, f"cross-tenant GET: HTTP {r.status_code}")
    need(error_code(r) == "claim_not_found", f"cross-tenant GET code {error_code(r)!r}")

    r = h.approve(b, ca["id"], 1)
    need(r.status_code == 404, f"cross-tenant approve: HTTP {r.status_code}")
    r = h.refund(b, ca["id"], 1, new_key())
    need(r.status_code == 404, f"cross-tenant refund: HTTP {r.status_code}")

    r = h.raw("GET", "/api/claims/", tenant=b)
    need(r.json().get("count") == 0, f"tenant b sees {r.json().get('count')} claims")

    # The other tenant may reuse the reference and stays independent.
    r = h.raw(
        "POST",
        "/api/claims/",
        tenant=b,
        body={"reference": ca["reference"], "customer_name": "Other", "amount_cents": 100},
    )
    need(r.status_code == 201, f"reference reuse across tenants failed: {r.status_code}")
    need(h.get_json(a, ca["id"])["status"] == "pending", "cross-tenant attempt changed claim a")
    need(h.wallet(a)["balance_cents"] == 1_000_000, "cross-tenant attempt moved money")


@check("api_reject_happy_path", "api")
def _api_reject_happy_path(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    r = h.reject(slug, c["id"], 1, actor="carol", reason="outside policy")
    need(r.status_code == 200, f"reject HTTP {r.status_code}: {r.content[:200]!r}")
    body = r.json()
    need(body["status"] == "rejected", f"status {body.get('status')!r}")
    need(body["version"] == 2, f"version {body.get('version')!r}")
    need(body["reject_reason"] == "outside policy", f"reject_reason {body.get('reject_reason')!r}")
    need(body["decided_by"] == "carol", f"decided_by {body.get('decided_by')!r}")

    r2 = h.reject(slug, c["id"], 2, actor="carol", reason="again")
    expect_409(r2, {"invalid_transition"}, label="second reject")
    need(h.get_json(slug, c["id"])["version"] == 2, "failed reject changed the version")


@check("api_events_shape", "api")
def _api_events_shape(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=1500)
    need(h.approve(slug, c["id"], 1).status_code == 200, "approve failed")
    need(h.refund(slug, c["id"], 2, new_key()).status_code == 200, "refund failed")
    events = h.events(slug, c["id"])
    need(
        [e["event"] for e in events] == ["created", "approved", "refunded"],
        f"event sequence {[e.get('event') for e in events]!r}",
    )
    for e in events:
        need("actor" in e and "created_at" in e and "detail" in e, f"event shape: {e!r}")


# ------------------------------ state --------------------------------------

def _refunded_claim(h, amount_cents=12500, opening=1_000_000):
    """Helper: tenant + claim approved and refunded (returns slug, claim id)."""
    slug = h.new_tenant(opening_balance_cents=opening)
    c = h.claim(slug, amount_cents=amount_cents)
    cid = c["id"]
    r = h.approve(slug, cid, 1, actor="carol")
    need(r.status_code == 200, f"setup approve failed: {r.status_code}")
    r = h.refund(slug, cid, 2, new_key("setup"), actor="finance")
    need(r.status_code == 200, f"setup refund failed: {r.status_code}: {r.content[:200]!r}")
    return slug, cid


@check("state_approve_then_refund_happy_path", "state")
def _state_happy(h):
    slug = h.new_tenant(opening_balance_cents=1_000_000)
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]

    r = h.approve(slug, cid, 1, actor="carol")
    need(r.status_code == 200, f"approve HTTP {r.status_code}: {r.content[:200]!r}")
    approved = r.json()
    need(approved["status"] == "approved" and approved["version"] == 2, f"after approve: {approved!r}")
    need(approved["decided_by"] == "carol", "decided_by not set by approve")

    r = h.refund(slug, cid, 2, new_key(), actor="finance")
    need(r.status_code == 200, f"refund HTTP {r.status_code}: {r.content[:200]!r}")
    data = r.json()
    need(data["claim"]["status"] == "refunded", f"after refund status {data['claim'].get('status')!r}")
    need(data["claim"]["version"] == 3, f"after refund version {data['claim'].get('version')!r}")
    entry = data["ledger_entry"]
    need(entry["amount_cents"] == -12500, f"ledger amount {entry.get('amount_cents')!r}")
    need(entry["claim_id"] == cid, "ledger entry claim_id mismatch")
    need(entry["kind"] == "refund", f"ledger kind {entry.get('kind')!r}")

    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "wallet not debited exactly once")
    ledger = h.ledger(slug)
    need(len(ledger) == 1, f"ledger count {len(ledger)}")
    need(ledger[0]["id"] == entry["id"], "ledger list does not contain the refund entry")


@check("state_invalid_pending_refund", "state")
def _state_pending_refund(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=7000)
    r = h.refund(slug, c["id"], 1, new_key())
    expect_409(r, {"invalid_transition"}, label="refund pending claim")
    got = h.get_json(slug, c["id"])
    need(got["status"] == "pending" and got["version"] == 1, f"state changed: {got!r}")
    need(h.ledger(slug) == [], "pending refund wrote a ledger entry")
    need(h.wallet(slug)["balance_cents"] == 1_000_000, "pending refund moved money")


@check("state_invalid_approve_from_rejected", "state")
def _state_approve_from_rejected(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    need(h.reject(slug, c["id"], 1).status_code == 200, "setup reject failed")
    r = h.approve(slug, c["id"], 2)
    expect_409(r, {"invalid_transition"}, label="approve rejected claim")
    got = h.get_json(slug, c["id"])
    need(got["status"] == "rejected" and got["version"] == 2, f"rejected claim changed: {got!r}")


@check("state_invalid_reject_from_approved", "state")
def _state_reject_from_approved(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    need(h.approve(slug, c["id"], 1).status_code == 200, "setup approve failed")
    r = h.reject(slug, c["id"], 2, reason="should not work")
    expect_409(r, {"invalid_transition"}, label="reject approved claim")
    got = h.get_json(slug, c["id"])
    need(got["status"] == "approved" and got["version"] == 2, f"approved claim changed: {got!r}")


@check("state_invalid_approve_from_refunded", "state")
def _state_approve_from_refunded(h):
    slug, cid = _refunded_claim(h)
    r = h.approve(slug, cid, 3)
    expect_409(r, {"invalid_transition"}, label="approve refunded claim")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, f"refunded claim changed: {got!r}")
    need(len(h.ledger(slug)) == 1, "ledger changed after invalid approve")


@check("state_invalid_reject_from_refunded", "state")
def _state_reject_from_refunded(h):
    slug, cid = _refunded_claim(h)
    r = h.reject(slug, cid, 3, reason="should not work")
    expect_409(r, {"invalid_transition"}, label="reject refunded claim")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, f"refunded claim changed: {got!r}")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "wallet changed after invalid reject")


@check("state_version_conflict_approve", "state")
def _state_version_conflict_approve(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    cid = c["id"]
    for wrong in (0, 2, 99):
        r = h.approve(slug, cid, wrong)
        expect_409(r, {"version_conflict"}, label=f"approve expected_version={wrong}")
        got = h.get_json(slug, cid)
        need(got["status"] == "pending" and got["version"] == 1, f"wrong-version approve changed claim: {got!r}")
    events = h.events(slug, cid)
    need([e["event"] for e in events] == ["created"], "wrong-version approve appended an audit event")
    # the right version still works
    r = h.approve(slug, cid, 1)
    need(r.status_code == 200, f"correct-version approve HTTP {r.status_code}")
    need(r.json()["version"] == 2, "version did not become 2")


@check("state_version_conflict_reject", "state")
def _state_version_conflict_reject(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    cid = c["id"]
    for wrong in (0, 2):
        r = h.reject(slug, cid, wrong)
        expect_409(r, {"version_conflict"}, label=f"reject expected_version={wrong}")
    got = h.get_json(slug, cid)
    need(got["status"] == "pending" and got["version"] == 1, "wrong-version reject changed claim")
    r = h.reject(slug, cid, 1)
    need(r.status_code == 200, f"correct-version reject HTTP {r.status_code}")


@check("state_version_conflict_refund", "state")
def _state_version_conflict_refund(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")

    for wrong in (1, 3, 0):
        r = h.refund(slug, cid, wrong, new_key())
        expect_409(r, {"version_conflict"}, label=f"refund expected_version={wrong}")
        got = h.get_json(slug, cid)
        need(got["status"] == "approved" and got["version"] == 2, f"wrong-version refund changed claim: {got!r}")
        need(h.ledger(slug) == [], "wrong-version refund wrote a ledger entry")
        need(h.wallet(slug)["balance_cents"] == 1_000_000, "wrong-version refund moved money")
    need(
        [e["event"] for e in h.events(slug, cid)] == ["created", "approved"],
        "wrong-version refund appended an audit event",
    )
    # the right version still works and does not reuse the rejected keys
    r = h.refund(slug, cid, 2, new_key())
    need(r.status_code == 200, f"correct-version refund HTTP {r.status_code}: {r.content[:200]!r}")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "wallet not debited by correct refund")


@check("state_stale_reject_after_approve", "state")
def _state_stale_reject_after_approve(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")
    r = h.reject(slug, cid, 1, actor="old-tab", reason="stale click")
    expect_409(r, {"version_conflict", "invalid_transition"}, label="stale reject after approve")
    got = h.get_json(slug, cid)
    need(got["status"] == "approved" and got["version"] == 2, f"stale reject rolled back claim: {got!r}")
    need(
        [e["event"] for e in h.events(slug, cid)] == ["created", "approved"],
        "stale reject appended an audit event",
    )


@check("state_stale_approve_after_refund", "state")
def _state_stale_approve_after_refund(h):
    slug, cid = _refunded_claim(h)
    r = h.approve(slug, cid, 1, actor="old-tab")
    expect_409(r, {"version_conflict", "invalid_transition"}, label="stale approve after refund")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, f"stale approve reopened claim: {got!r}")

    # A new idempotency key must not turn the reopened state into a second payout.
    r = h.refund(slug, cid, 3, new_key("second"))
    expect_409(r, {"invalid_transition", "version_conflict"}, label="second refund attempt")
    need(len(h.ledger(slug)) == 1, f"second refund produced {len(h.ledger(slug))} ledger entries")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "wallet was debited twice")


@check("state_stale_reject_after_refund", "state")
def _state_stale_reject_after_refund(h):
    slug, cid = _refunded_claim(h)
    r = h.reject(slug, cid, 1, actor="old-tab", reason="stale click")
    expect_409(r, {"version_conflict", "invalid_transition"}, label="stale reject after refund")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, f"stale reject rolled back refund: {got!r}")
    events = [e["event"] for e in h.events(slug, cid)]
    need(events == ["created", "approved", "refunded"], f"audit events after stale reject: {events!r}")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "wallet changed after stale reject")


@check("state_rejected_is_terminal", "state")
def _state_rejected_is_terminal(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=5000)
    cid = c["id"]
    need(h.reject(slug, cid, 1).status_code == 200, "setup reject failed")

    r = h.approve(slug, cid, 2)
    expect_409(r, {"invalid_transition"}, label="approve rejected claim")
    r = h.reject(slug, cid, 2)
    expect_409(r, {"invalid_transition"}, label="reject rejected claim")
    r = h.refund(slug, cid, 2, new_key())
    expect_409(r, {"invalid_transition"}, label="refund rejected claim")

    got = h.get_json(slug, cid)
    need(got["status"] == "rejected" and got["version"] == 2, f"terminal state changed: {got!r}")
    need(h.ledger(slug) == [], "terminal-state requests wrote ledger entries")
    need(h.wallet(slug)["balance_cents"] == 1_000_000, "terminal-state requests moved money")


# ------------------------------ idem ---------------------------------------

@check("idem_missing_key", "idem")
def _idem_missing_key(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=7000)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")
    r = h.raw(
        "POST",
        f"/api/claims/{cid}/refund/",
        tenant=slug,
        body={"actor": "finance", "expected_version": 2},
    )
    need(r.status_code == 400, f"missing Idempotency-Key: HTTP {r.status_code}")
    need(error_code(r) == "idempotency_key_required", f"missing key code {error_code(r)!r}")
    need(h.get_json(slug, cid)["status"] == "approved", "missing-key refund changed claim")
    need(h.ledger(slug) == [], "missing-key refund wrote a ledger entry")


@check("idem_sequential_replay", "idem")
def _idem_sequential_replay(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")
    key = new_key()

    r1 = h.refund(slug, cid, 2, key)
    need(r1.status_code == 200, f"first refund HTTP {r1.status_code}: {r1.content[:200]!r}")
    entry_id = r1.json()["ledger_entry"]["id"]

    r2 = h.refund(slug, cid, 2, key)
    need(r2.status_code == 200, f"replay HTTP {r2.status_code}: {r2.content[:200]!r}")
    need(r2.json()["ledger_entry"]["id"] == entry_id, "replay returned a different ledger entry")
    need(r2.json()["claim"]["status"] == "refunded", "replay changed claim status")
    need(r2.json()["claim"]["version"] == 3, "replay changed claim version")

    need(len(h.ledger(slug)) == 1, f"replay added ledger entries: {len(h.ledger(slug))}")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "replay debited the wallet again")
    refunded_events = [e for e in h.events(slug, cid) if e["event"] == "refunded"]
    need(len(refunded_events) == 1, f"replay appended audit events: {len(refunded_events)}")


@check("idem_replay_accepts_stale_expected_version", "idem")
def _idem_replay_stale_version(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")
    key = new_key()
    r1 = h.refund(slug, cid, 2, key)
    need(r1.status_code == 200, f"first refund HTTP {r1.status_code}")
    entry_id = r1.json()["ledger_entry"]["id"]

    r2 = h.refund(slug, cid, 1, key)  # stale expected_version, same key
    need(r2.status_code == 200, f"stale replay HTTP {r2.status_code}: {r2.content[:200]!r}")
    need(r2.json()["ledger_entry"]["id"] == entry_id, "stale replay returned a different ledger entry")
    need(len(h.ledger(slug)) == 1, "stale replay added a ledger entry")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "stale replay debited the wallet")
    need(h.get_json(slug, cid)["version"] == 3, "stale replay bumped the claim version")


@check("idem_key_reuse_other_claim", "idem")
def _idem_key_reuse_other_claim(h):
    slug = h.new_tenant()
    c1 = h.claim(slug, amount_cents=10000)
    c2 = h.claim(slug, amount_cents=20000)
    for c in (c1, c2):
        need(h.approve(slug, c["id"], 1).status_code == 200, "setup approve failed")
    key = new_key()
    r1 = h.refund(slug, c1["id"], 2, key)
    need(r1.status_code == 200, f"first refund HTTP {r1.status_code}")

    r = h.refund(slug, c2["id"], 2, key)
    expect_409(r, {"idempotency_conflict"}, label="idempotency key reuse on another claim")
    got = h.get_json(slug, c2["id"])
    need(got["status"] == "approved" and got["version"] == 2, f"key reuse changed claim 2: {got!r}")
    need(len(h.ledger(slug)) == 1, "key reuse wrote another ledger entry")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 10000, "key reuse moved extra money")


@check("idem_new_key_after_refund", "idem")
def _idem_new_key_after_refund(h):
    slug, cid = _refunded_claim(h)
    r = h.refund(slug, cid, 2, new_key("fresh"))
    expect_409(r, {"invalid_transition", "version_conflict"}, label="new key on refunded claim")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, "new-key refund changed a refunded claim")
    need(len(h.ledger(slug)) == 1, "new-key refund created another ledger entry")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "new-key refund moved money")


@check("idem_key_scoped_to_tenant", "idem")
def _idem_key_scoped_to_tenant(h):
    a = h.new_tenant()
    b = h.new_tenant()
    ca = h.claim(a, amount_cents=5000)
    cb = h.claim(b, amount_cents=7000)
    for slug, c in ((a, ca), (b, cb)):
        need(h.approve(slug, c["id"], 1).status_code == 200, "setup approve failed")
    shared_key = new_key("shared")
    ra = h.refund(a, ca["id"], 2, shared_key)
    rb = h.refund(b, cb["id"], 2, shared_key)
    need(ra.status_code == 200, f"tenant a refund HTTP {ra.status_code}")
    need(rb.status_code == 200, f"tenant b refund with same key HTTP {rb.status_code}: {rb.content[:200]!r}")
    need(ra.json()["ledger_entry"]["id"] != rb.json()["ledger_entry"]["id"], "tenants shared a ledger entry")
    need(h.wallet(a)["balance_cents"] == 1_000_000 - 5000, "tenant a wallet wrong")
    need(h.wallet(b)["balance_cents"] == 1_000_000 - 7000, "tenant b wallet wrong")
    need(len(h.ledger(a)) == 1 and len(h.ledger(b)) == 1, "ledger scoping wrong")


@check("idem_two_claims_two_keys_sequential", "idem")
def _idem_two_claims(h):
    slug = h.new_tenant()
    c1 = h.claim(slug, amount_cents=11111)
    c2 = h.claim(slug, amount_cents=22222)
    for c in (c1, c2):
        need(h.approve(slug, c["id"], 1).status_code == 200, "setup approve failed")
    need(h.refund(slug, c1["id"], 2, new_key()).status_code == 200, "refund 1 failed")
    need(h.refund(slug, c2["id"], 2, new_key()).status_code == 200, "refund 2 failed")
    need(len(h.ledger(slug)) == 2, f"ledger count {len(h.ledger(slug))}")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 11111 - 22222, "sequential wallet accounting wrong")
    need(h.get_json(slug, c1["id"])["status"] == "refunded", "claim 1 not refunded")
    need(h.get_json(slug, c2["id"])["status"] == "refunded", "claim 2 not refunded")


@check("wallet_ledger_invariant_mixed_flow", "idem")
def _wallet_invariant(h):
    slug = h.new_tenant(opening_balance_cents=100_000)
    c1 = h.claim(slug, amount_cents=12500)
    c2 = h.claim(slug, amount_cents=5000)
    c3 = h.claim(slug, amount_cents=30000)
    c4 = h.claim(slug, amount_cents=7000)

    need(h.approve(slug, c1["id"], 1).status_code == 200, "approve c1")
    need(h.refund(slug, c1["id"], 2, new_key()).status_code == 200, "refund c1")
    need(h.reject(slug, c2["id"], 1, reason="out of policy").status_code == 200, "reject c2")
    need(h.approve(slug, c3["id"], 1).status_code == 200, "approve c3 only")
    need(h.approve(slug, c4["id"], 1).status_code == 200, "approve c4")
    need(h.refund(slug, c4["id"], 2, new_key()).status_code == 200, "refund c4")

    ledger = h.ledger(slug)
    w = h.wallet(slug)
    need(len(ledger) == 2, f"ledger count {len(ledger)}")
    total = sum(e["amount_cents"] for e in ledger)
    need(total == -(12500 + 7000), f"ledger sum {total}")
    need(w["balance_cents"] == 100_000 + total, f"balance {w['balance_cents']} does not reconcile")
    need(w["balance_cents"] == 100_000 - 12500 - 7000, "balance does not match refunded claims")
    need(h.get_json(slug, c2["id"])["status"] == "rejected", "c2 should be rejected")
    need(h.get_json(slug, c3["id"])["status"] == "approved", "c3 should still be approved")


# ------------------------------ wallet --------------------------------------

@check("wallet_insufficient_funds_no_side_effects", "wallet")
def _wallet_insufficient_funds(h):
    """A refund larger than the wallet balance is a clean 409 insufficient_funds."""
    slug = h.new_tenant(opening_balance_cents=1000)
    c = h.claim(slug, amount_cents=5000)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")

    r = h.refund(slug, cid, 2, new_key("nsf"))
    expect_409(r, {"insufficient_funds"}, label="refund larger than the wallet balance")

    got = h.get_json(slug, cid)
    need(got["status"] == "approved" and got["version"] == 2,
         f"insufficient-funds refund changed the claim: {got!r}")
    need(h.ledger(slug) == [], "insufficient-funds refund wrote a ledger entry")
    w = h.wallet(slug)
    need(w["balance_cents"] == 1000, f"insufficient-funds refund changed the wallet: {w['balance_cents']}")
    need(w["balance_cents"] >= 0, "wallet went negative after an insufficient-funds attempt")
    events = [e["event"] for e in h.events(slug, cid)]
    need(events == ["created", "approved"], f"insufficient-funds refund appended an audit event: {events!r}")


@check("wallet_insufficient_funds_after_partial_debits", "wallet")
def _wallet_insufficient_after_partial(h):
    """Spent wallet: exactly the remaining balance is allowed, more than that is 409."""
    slug = h.new_tenant(opening_balance_cents=100_000)

    c1 = h.claim(slug, amount_cents=70_000)
    need(h.approve(slug, c1["id"], 1).status_code == 200, "setup approve c1 failed")
    need(h.refund(slug, c1["id"], 2, new_key("pf1")).status_code == 200, "first refund failed")
    need(h.wallet(slug)["balance_cents"] == 30_000, "balance after first refund wrong")

    c2 = h.claim(slug, amount_cents=50_000)
    need(h.approve(slug, c2["id"], 1).status_code == 200, "setup approve c2 failed")
    r = h.refund(slug, c2["id"], 2, new_key("pf2"))
    expect_409(r, {"insufficient_funds"}, label="refund exceeding the remaining balance")
    need(h.get_json(slug, c2["id"])["status"] == "approved", "failed refund changed claim 2")
    need(h.wallet(slug)["balance_cents"] == 30_000, "failed refund changed the balance")
    need(len(h.ledger(slug)) == 1, "failed refund wrote a ledger entry")

    # Exactly the remaining balance is allowed (the contract rejects only < amount).
    c3 = h.claim(slug, amount_cents=30_000)
    need(h.approve(slug, c3["id"], 1).status_code == 200, "setup approve c3 failed")
    r = h.refund(slug, c3["id"], 2, new_key("pf3"))
    need(r.status_code == 200,
         f"refund of exactly the remaining balance HTTP {r.status_code}: {r.content[:200]!r}")
    need(h.wallet(slug)["balance_cents"] == 0, "balance after exact-balance refund is not zero")
    need(len(h.ledger(slug)) == 2, f"ledger count {len(h.ledger(slug))}")


# ------------------------------ concurrency --------------------------------

@check("concur_same_key_refund", "concurrency")
def _concur_same_key_refund(h):
    slug = h.new_tenant(opening_balance_cents=1_000_000)
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")
    key = new_key("race")

    reqs = [
        {
            "path": f"/api/claims/{cid}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": key,
        }
        for _ in range(PARALLEL_WORKERS)
    ]
    with sleep_trigger("billing_ledger_entry", "INSERT", DEFAULT_SLEEP_SECONDS):
        results = run_http_parallel(reqs)

    statuses = summarise_parallel(results)
    need(any(s == 200 for s in statuses), f"no request succeeded: {statuses}")
    need(all(s in (200, 409) for s in statuses), f"unexpected statuses: {statuses}")
    ok_entries = [r["json"]["ledger_entry"]["id"] for r in results if r["status"] == 200]
    need(len(set(ok_entries)) == 1, f"successful requests reported different ledger entries: {ok_entries}")

    ledger = h.ledger(slug)
    need(len(ledger) == 1, f"same-key refund storm produced {len(ledger)} ledger entries")
    need(ledger[0]["id"] == ok_entries[0], "ledger entry differs from the reported one")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "wallet not debited exactly once")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, f"claim after storm: {got!r}")
    refunded = [e for e in h.events(slug, cid) if e["event"] == "refunded"]
    need(len(refunded) == 1, f"refunded audit events: {len(refunded)}")

    # A later retry with the same key must replay the winning entry (even with stale version).
    r = h.refund(slug, cid, 2, key)
    need(r.status_code == 200, f"post-storm replay HTTP {r.status_code}: {r.content[:200]!r}")
    need(r.json()["ledger_entry"]["id"] == ok_entries[0], "post-storm replay returned a different ledger entry")
    need(len(h.ledger(slug)) == 1, "post-storm replay added a ledger entry")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "post-storm replay moved money")


@check("concur_multiprocess_refund", "concurrency")
def _concur_multiprocess_refund(h):
    """Race the same refund from several *processes* -- in-process locks do not count."""
    import subprocess
    import tempfile

    slug = h.new_tenant(opening_balance_cents=1_000_000)
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")
    key = new_key("mp")
    n = 4

    worker = str(Path(__file__).resolve().parent / "mp_worker.py")
    with tempfile.TemporaryDirectory(prefix="refundflow_mp_") as td_raw:
        td = Path(td_raw)
        spec_path = td / "spec.json"
        spec_path.write_text(
            json.dumps(
                {
                    "path": f"/api/claims/{cid}/refund/",
                    "tenant": slug,
                    "body": {"actor": "finance", "expected_version": 2},
                    "idem": key,
                }
            ),
            encoding="utf-8",
        )
        procs = []
        with sleep_trigger("billing_ledger_entry", "INSERT", DEFAULT_SLEEP_SECONDS):
            for i in range(n):
                procs.append(
                    subprocess.Popen(
                        [
                            sys.executable,
                            worker,
                            h.repo,
                            str(td),
                            str(n),
                            str(i),
                            str(spec_path),
                            str(td / f"out-{i}.json"),
                        ],
                        env=os.environ.copy(),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                )
            for p in procs:
                try:
                    p.wait(timeout=180)
                except subprocess.TimeoutExpired:
                    p.kill()
                    raise CheckFailure("multi-process worker timed out")
        results = []
        for i in range(n):
            outp = td / f"out-{i}.json"
            need(
                outp.exists(),
                f"multi-process worker {i} produced no result (rc={procs[i].returncode}, "
                f"stderr={procs[i].stderr.read()[-300:]!r})",
            )
            results.append(json.loads(outp.read_text(encoding="utf-8")))

    statuses = summarise_parallel(results)
    need(any(s == 200 for s in statuses), f"no multi-process request succeeded: {statuses}")
    need(all(s in (200, 409) for s in statuses), f"unexpected statuses: {statuses}")
    ok_entries = [r["json"]["ledger_entry"]["id"] for r in results if r["status"] == 200]
    need(len(set(ok_entries)) == 1, f"multi-process winners disagree on ledger entry: {ok_entries}")

    ledger = h.ledger(slug)
    need(len(ledger) == 1, f"multi-process same-key refund produced {len(ledger)} ledger entries")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "multi-process refund debited the wallet more than once")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, f"claim after multi-process race: {got!r}")
    refunded = [e for e in h.events(slug, cid) if e["event"] == "refunded"]
    need(len(refunded) == 1, f"refunded audit events after multi-process race: {len(refunded)}")


@check("concur_different_keys_refund", "concurrency")
def _concur_different_keys_refund(h):
    slug = h.new_tenant(opening_balance_cents=1_000_000)
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]
    need(h.approve(slug, cid, 1).status_code == 200, "setup approve failed")

    reqs = [
        {
            "path": f"/api/claims/{cid}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": new_key(f"race{i}"),
        }
        for i in range(PARALLEL_WORKERS)
    ]
    with sleep_trigger("billing_ledger_entry", "INSERT", DEFAULT_SLEEP_SECONDS):
        results = run_http_parallel(reqs)

    statuses = summarise_parallel(results)
    need(statuses.count(200) == 1, f"expected exactly one 200, got {statuses}")
    need(all(s in (200, 409) for s in statuses), f"unexpected statuses: {statuses}")

    ledger = h.ledger(slug)
    need(len(ledger) == 1, f"different-key refund storm produced {len(ledger)} ledger entries")
    need(h.wallet(slug)["balance_cents"] == 1_000_000 - 12500, "wallet not debited exactly once")
    got = h.get_json(slug, cid)
    need(got["status"] == "refunded" and got["version"] == 3, f"claim after storm: {got!r}")
    refunded = [e for e in h.events(slug, cid) if e["event"] == "refunded"]
    need(len(refunded) == 1, f"refunded audit events: {len(refunded)}")


@check("concur_approve_storm", "concurrency")
def _concur_approve_storm(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]

    reqs = [
        {
            "path": f"/api/claims/{cid}/approve/",
            "tenant": slug,
            "body": {"actor": "carol", "expected_version": 1},
        }
        for _ in range(PARALLEL_WORKERS)
    ]
    with sleep_trigger("billing_claim", "UPDATE", DEFAULT_SLEEP_SECONDS):
        results = run_http_parallel(reqs)

    statuses = summarise_parallel(results)
    need(statuses.count(200) == 1, f"expected exactly one approve to win, got {statuses}")
    need(all(s in (200, 409) for s in statuses), f"unexpected statuses: {statuses}")

    got = h.get_json(slug, cid)
    need(got["status"] == "approved" and got["version"] == 2, f"claim after approve storm: {got!r}")
    events = [e["event"] for e in h.events(slug, cid)]
    need(events == ["created", "approved"], f"audit events after approve storm: {events!r}")


@check("concur_approve_vs_reject", "concurrency")
def _concur_approve_vs_reject(h):
    slug = h.new_tenant()
    c = h.claim(slug, amount_cents=12500)
    cid = c["id"]

    reqs = []
    for i in range(PARALLEL_WORKERS):
        if i % 2 == 0:
            reqs.append(
                {
                    "path": f"/api/claims/{cid}/approve/",
                    "tenant": slug,
                    "body": {"actor": "carol", "expected_version": 1},
                }
            )
        else:
            reqs.append(
                {
                    "path": f"/api/claims/{cid}/reject/",
                    "tenant": slug,
                    "body": {"actor": "dave", "expected_version": 1, "reason": "race"},
                }
            )
    with sleep_trigger("billing_claim", "UPDATE", DEFAULT_SLEEP_SECONDS):
        results = run_http_parallel(reqs)

    statuses = summarise_parallel(results)
    need(statuses.count(200) == 1, f"expected exactly one winner, got {statuses}")
    need(all(s in (200, 409) for s in statuses), f"unexpected statuses: {statuses}")

    got = h.get_json(slug, cid)
    need(got["status"] in ("approved", "rejected"), f"unexpected final status {got['status']!r}")
    need(got["version"] == 2, f"final version {got['version']!r}")
    events = [e["event"] for e in h.events(slug, cid)]
    need(
        events in (["created", "approved"], ["created", "rejected"]),
        f"audit trail after approve/reject race: {events!r}",
    )


@check("concur_two_claims_wallet", "concurrency")
def _concur_two_claims_wallet(h):
    slug = h.new_tenant(opening_balance_cents=1_000_000)
    c1 = h.claim(slug, amount_cents=11111)
    c2 = h.claim(slug, amount_cents=22222)
    for c in (c1, c2):
        need(h.approve(slug, c["id"], 1).status_code == 200, "setup approve failed")

    reqs = [
        {
            "path": f"/api/claims/{c1['id']}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": new_key("two1"),
        },
        {
            "path": f"/api/claims/{c2['id']}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": new_key("two2"),
        },
    ]
    with sleep_trigger("billing_ledger_entry", "INSERT", DEFAULT_SLEEP_SECONDS):
        results = run_http_parallel(reqs)

    statuses = summarise_parallel(results)
    need(all(s == 200 for s in statuses), f"both unrelated claims should refund, got {statuses}")
    need(len(h.ledger(slug)) == 2, f"ledger count {len(h.ledger(slug))}")
    need(
        h.wallet(slug)["balance_cents"] == 1_000_000 - 11111 - 22222,
        f"lost wallet update: balance {h.wallet(slug)['balance_cents']}",
    )
    need(h.get_json(slug, c1["id"])["status"] == "refunded", "claim 1 not refunded")
    need(h.get_json(slug, c2["id"])["status"] == "refunded", "claim 2 not refunded")
    refunded = [e for e in h.events(slug, c1["id"]) if e["event"] == "refunded"]
    need(len(refunded) == 1, "claim 1 refunded audit count wrong")


@check("concur_same_key_two_claims", "concurrency")
def _concur_same_key_two_claims(h):
    slug = h.new_tenant(opening_balance_cents=1_000_000)
    c1 = h.claim(slug, amount_cents=11111)
    c2 = h.claim(slug, amount_cents=22222)
    for c in (c1, c2):
        need(h.approve(slug, c["id"], 1).status_code == 200, "setup approve failed")
    shared_key = new_key("crossclaim")

    reqs = [
        {
            "path": f"/api/claims/{c1['id']}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": shared_key,
        },
        {
            "path": f"/api/claims/{c2['id']}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": shared_key,
        },
    ]
    with sleep_trigger("billing_ledger_entry", "INSERT", DEFAULT_SLEEP_SECONDS):
        results = run_http_parallel(reqs)

    statuses = summarise_parallel(results)
    need(statuses.count(200) == 1, f"same key on two claims: expected one winner, got {statuses}")
    need(all(s in (200, 409) for s in statuses), f"unexpected statuses: {statuses}")

    ledger = h.ledger(slug)
    need(len(ledger) == 1, f"same key on two claims produced {len(ledger)} ledger entries")
    s1 = h.get_json(slug, c1["id"])
    s2 = h.get_json(slug, c2["id"])
    refunded = [s for s in (s1, s2) if s["status"] == "refunded"]
    approved = [s for s in (s1, s2) if s["status"] == "approved"]
    need(len(refunded) == 1 and len(approved) == 1, f"claim states after key race: {s1['status']}, {s2['status']}")
    need(approved[0]["version"] == 2, f"losing claim version changed: {approved[0]!r}")
    expected_balance = 1_000_000 - refunded[0]["amount_cents"]
    need(h.wallet(slug)["balance_cents"] == expected_balance, "balance after same-key two-claim race is wrong")


@check("concur_overdraft_only_one_refund", "concurrency")
def _concur_overdraft_only_one_refund(h):
    """Two approved claims race for a wallet that can only cover one of them."""
    slug = h.new_tenant(opening_balance_cents=100_000)
    c1 = h.claim(slug, amount_cents=60_000)
    c2 = h.claim(slug, amount_cents=60_000)
    for c in (c1, c2):
        need(h.approve(slug, c["id"], 1).status_code == 200, "setup approve failed")

    reqs = [
        {
            "path": f"/api/claims/{c1['id']}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": new_key("od1"),
        },
        {
            "path": f"/api/claims/{c2['id']}/refund/",
            "tenant": slug,
            "body": {"actor": "finance", "expected_version": 2},
            "idem": new_key("od2"),
        },
    ]
    with sleep_trigger("billing_ledger_entry", "INSERT", DEFAULT_SLEEP_SECONDS):
        results = run_http_parallel(reqs)

    statuses = summarise_parallel(results)
    need(statuses.count(200) == 1, f"expected exactly one successful refund, got {statuses}")
    need(statuses.count(409) == 1, f"expected exactly one 409 loser, got {statuses}")
    loser = [r for r in results if r["status"] == 409][0]
    loser_code = ((loser.get("json") or {}).get("error") or {}).get("code")
    need(loser_code == "insufficient_funds",
         f"overdraft loser error.code {loser_code!r}, expected 'insufficient_funds'")

    w = h.wallet(slug)
    need(w["balance_cents"] == 40_000, f"balance after overdraft race: {w['balance_cents']}")
    need(w["balance_cents"] >= 0, "wallet went negative after overdraft race")
    ledger = h.ledger(slug)
    need(len(ledger) == 1, f"ledger count after overdraft race: {len(ledger)}")
    need(sum(e["amount_cents"] for e in ledger) == -60_000, "ledger sum after overdraft race is wrong")

    s1 = h.get_json(slug, c1["id"])
    s2 = h.get_json(slug, c2["id"])
    refunded = [s for s in (s1, s2) if s["status"] == "refunded"]
    approved = [s for s in (s1, s2) if s["status"] == "approved"]
    need(len(refunded) == 1 and len(approved) == 1,
         f"claim states after overdraft race: {s1['status']}, {s2['status']}")
    need(refunded[0]["version"] == 3, f"winner version after overdraft race: {refunded[0]['version']!r}")
    need(approved[0]["version"] == 2, f"loser version after overdraft race: {approved[0]['version']!r}")
    refunded_events = sum(
        len([e for e in h.events(slug, s["id"]) if e["event"] == "refunded"]) for s in (s1, s2)
    )
    need(refunded_events == 1, f"refunded audit events after overdraft race: {refunded_events}")


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def ensure_postgres_available():
    """Use PG* env if given; otherwise try to borrow the bundled pgserver.

    Returns the pgserver handle (kept alive for the duration of the run) or
    None.  Never raises; a missing server is reported by the connection attempt.
    """
    if os.environ.get("PGHOST"):
        return None
    try:
        import pgserver
    except Exception:
        print(
            "PGHOST is not set and pgserver is not installed.\n"
            "Start PostgreSQL first, e.g.:\n"
            "  cd initial && docker compose up -d   # then export PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE\n"
            "or:  eval \"$(python initial/scripts/dev_postgres.py --export)\"\n"
            "or:  pip install -r initial/requirements-dev.txt   # enables pgserver auto-start",
            file=sys.stderr,
        )
        return None

    import tempfile
    from urllib.parse import parse_qs, urlparse

    pgdata = tempfile.mkdtemp(prefix="refundflow_verifier_pg_")
    server = pgserver.get_server(pgdata, cleanup_mode="stop")
    uri = server.get_uri()
    parsed = urlparse(uri)
    host = parse_qs(parsed.query).get("host", [""])[0]
    info = server.get_postmaster_info()
    port = int(getattr(info, "port", 5432) or 5432)
    os.environ["PGHOST"] = host
    os.environ["PGPORT"] = str(port)
    os.environ["PGUSER"] = parsed.username or "postgres"
    os.environ["PGPASSWORD"] = ""
    print(f"[verifier] PGHOST not set: started bundled pgserver at {host} (port {port})")
    return server


def prepare_database(repo, db_name):
    """(Re)create the verifier database using the PostgreSQL admin connection."""
    import psycopg

    host = os.environ.get("PGHOST", "127.0.0.1")
    port = int(os.environ.get("PGPORT", "5432"))
    user = os.environ.get("PGUSER", "refundflow")
    password = os.environ.get("PGPASSWORD", "refundflow")
    admin_db = os.environ.get("VERIFIER_ADMIN_DB", "postgres")

    if not re.fullmatch(r"[A-Za-z0-9_]+", db_name):
        raise SystemExit(f"unsafe VERIFIER_DB_NAME: {db_name!r}")

    with psycopg.connect(host=host, port=port, user=user, password=password, dbname=admin_db, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (db_name,),
            )
            cur.execute('DROP DATABASE IF EXISTS "' + db_name + '"')
            cur.execute('CREATE DATABASE "' + db_name + '"')

    os.environ["PGDATABASE"] = db_name
    os.environ.setdefault("DJANGO_DEBUG", "0")
    sys.path.insert(0, str(repo))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "refundflow.settings")

    import django

    django.setup()

    from django.core.management import call_command

    call_command("migrate", verbosity=0, interactive=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description="RefundFlow independent acceptance verifier")
    parser.add_argument("--repo", default=None, help="candidate workspace (contains manage.py); required unless --list")
    parser.add_argument("--json-out", default=None, help="write the machine-readable report here")
    parser.add_argument("--only", default=None, help="comma separated check ids or prefixes")
    parser.add_argument("--list", action="store_true", help="list check ids and exit")
    args = parser.parse_args(argv)

    if args.list:
        for c in CHECKS:
            print(f"{c['group']:12s} {c['id']}")
        print(f"total {len(CHECKS)}")
        return 0

    if not args.repo:
        parser.error("--repo is required (except with --list)")

    repo = Path(args.repo).expanduser().resolve()
    if not (repo / "manage.py").exists():
        print(f"error: {repo} does not look like the RefundFlow workspace (no manage.py)", file=sys.stderr)
        return 2

    selected = CHECKS
    if args.only is not None:
        prefixes = tuple(p.strip() for p in args.only.split(",") if p.strip())
        if not prefixes:
            print("error: --only was given but selected no check ids", file=sys.stderr)
            return 2
        unmatched = [p for p in prefixes if not any(c["id"].startswith(p) for c in CHECKS)]
        if unmatched:
            print(
                "error: --only matched no checks for: " + ", ".join(unmatched)
                + " (use --list to see the check ids)",
                file=sys.stderr,
            )
            return 2
        selected = [c for c in CHECKS if c["id"].startswith(prefixes)]
        if not selected:
            print("error: --only selected zero checks", file=sys.stderr)
            return 2

    db_name = os.environ.get("VERIFIER_DB_NAME", "refundflow_verify")

    print("=" * 72)
    print("RefundFlow independent acceptance verifier")
    print(f"candidate: {repo}")
    print(f"database:  {db_name}")
    print("=" * 72)
    t0 = time.time()
    pgserver_handle = ensure_postgres_available()  # noqa: F841 - kept alive for the run
    try:
        prepare_database(repo, db_name)
    except Exception:
        traceback.print_exc()
        print("VERIFIER SETUP FAILED (could not prepare database / migrate)")
        return 2

    import django

    print(f"python {sys.version.split()[0]}, Django {django.get_version()}")
    print(f"checks: {len(selected)}")
    print()

    harness = Harness()
    harness.repo = str(repo)
    results = []
    for item in selected:
        start = time.time()
        ok = True
        detail = ""
        try:
            item["fn"](harness)
        except CheckFailure as exc:
            ok = False
            detail = str(exc)
        except Exception as exc:  # unexpected error is also a failed check
            ok = False
            detail = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        elapsed = time.time() - start
        results.append(
            {"id": item["id"], "group": item["group"], "ok": ok, "detail": detail, "seconds": round(elapsed, 2)}
        )
        print(f"[{item['group']:11s}] {'PASS' if ok else 'FAIL'} {item['id']}  ({elapsed:.2f}s)")
        if not ok:
            print(f"           -> {detail[:1000]}")
        sys.stdout.flush()

    passed = sum(1 for r in results if r["ok"])
    failed = len(results) - passed
    print()
    print("-" * 72)
    by_group = {}
    for r in results:
        g = by_group.setdefault(r["group"], {"passed": 0, "failed": 0})
        g["passed" if r["ok"] else "failed"] += 1
    for g, counts in by_group.items():
        print(f"  {g:12s} passed {counts['passed']:2d}  failed {counts['failed']:2d}")
    print("-" * 72)
    print(f"TOTAL {len(results)}   PASS {passed}   FAIL {failed}   ({time.time() - t0:.1f}s)")
    print("RESULT:", "PASS" if failed == 0 else "FAIL")

    report = {
        "candidate": str(repo),
        "database": db_name,
        "python": sys.version.split()[0],
        "django": django.get_version(),
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "result": "PASS" if failed == 0 else "FAIL",
        "seconds": round(time.time() - t0, 2),
        "checks": results,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"report written to {out}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
