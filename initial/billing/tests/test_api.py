"""Functional API tests (these pass on the starter workspace and must keep passing)."""
from __future__ import annotations

import json

from django.test import Client, TestCase

from .helpers import create_claim, create_tenant, post_action, unique_key, unique_slug


class ApiBasicsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.slug = create_tenant(self.client, balance_cents=1_000_000)

    def test_health(self):
        resp = self.client.get("/api/health/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ok")

    def test_create_and_get_claim(self):
        claim = create_claim(self.client, self.slug, amount_cents=24900, customer_name="A. Rivera")
        self.assertEqual(claim["status"], "pending")
        self.assertEqual(claim["version"], 1)
        self.assertEqual(claim["amount_cents"], 24900)

        resp = self.client.get(f"/api/claims/{claim['id']}/", headers={"X-Tenant": self.slug})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["id"], claim["id"])

        resp = self.client.get("/api/claims/", headers={"X-Tenant": self.slug})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["count"], 1)

    def test_create_claim_validation(self):
        headers = {"X-Tenant": self.slug}
        bad_bodies = [
            {"reference": "BAD-1", "customer_name": "X", "amount_cents": 0},
            {"reference": "BAD-2", "customer_name": "X", "amount_cents": -5},
            {"reference": "BAD-3", "customer_name": "X", "amount_cents": "12.5"},
            {"reference": "", "customer_name": "X", "amount_cents": 100},
            {"reference": "BAD-4", "customer_name": "", "amount_cents": 100},
        ]
        for body in bad_bodies:
            resp = self.client.post(
                "/api/claims/", data=json.dumps(body), content_type="application/json", headers=headers
            )
            self.assertEqual(resp.status_code, 400, body)

    def test_duplicate_reference_per_tenant(self):
        create_claim(self.client, self.slug, reference="DUP-1")
        resp = self.client.post(
            "/api/claims/",
            data=json.dumps({"reference": "DUP-1", "customer_name": "Y", "amount_cents": 100}),
            content_type="application/json",
            headers={"X-Tenant": self.slug},
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["error"]["code"], "duplicate_reference")

    def test_tenant_required_and_unknown(self):
        resp = self.client.get("/api/claims/")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.get("/api/claims/", headers={"X-Tenant": "no-such-tenant-xyz"})
        self.assertEqual(resp.status_code, 404)

    def test_tenant_isolation(self):
        other = create_tenant(self.client, balance_cents=500_000)
        claim = create_claim(self.client, self.slug)
        resp = self.client.get(f"/api/claims/{claim['id']}/", headers={"X-Tenant": other})
        self.assertEqual(resp.status_code, 404)
        resp = self.client.get("/api/claims/", headers={"X-Tenant": other})
        self.assertEqual(resp.json()["count"], 0)
        # a different tenant may reuse the reference
        resp = self.client.post(
            "/api/claims/",
            data=json.dumps(
                {"reference": claim["reference"], "customer_name": "Other", "amount_cents": 500}
            ),
            content_type="application/json",
            headers={"X-Tenant": other},
        )
        self.assertEqual(resp.status_code, 201)


class LifecycleTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.slug = create_tenant(self.client, balance_cents=1_000_000)

    def test_approve_then_refund(self):
        claim = create_claim(self.client, self.slug, amount_cents=12500)
        cid = claim["id"]

        resp = post_action(self.client, self.slug, cid, "approve", actor="carol", expected_version=1)
        self.assertEqual(resp.status_code, 200, resp.content)
        approved = resp.json()
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["version"], 2)

        resp = post_action(
            self.client, self.slug, cid, "refund", actor="finance", expected_version=2,
            idempotency_key=unique_key("refund"),
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertEqual(data["claim"]["status"], "refunded")
        self.assertEqual(data["claim"]["version"], 3)
        self.assertEqual(data["ledger_entry"]["amount_cents"], -12500)

        wallet = self.client.get("/api/wallet/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(wallet["balance_cents"], 1_000_000 - 12500)

        ledger = self.client.get("/api/ledger/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(ledger["count"], 1)

    def test_reject_pending_claim(self):
        claim = create_claim(self.client, self.slug, amount_cents=5000)
        resp = post_action(
            self.client, self.slug, claim["id"], "reject", actor="carol", expected_version=1,
            extra={"reason": "outside policy"},
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["status"], "rejected")
        self.assertEqual(body["version"], 2)
        self.assertEqual(body["reject_reason"], "outside policy")

    def test_pending_claim_cannot_be_refunded(self):
        claim = create_claim(self.client, self.slug, amount_cents=7000)
        resp = post_action(
            self.client, self.slug, claim["id"], "refund", expected_version=1,
            idempotency_key=unique_key("refund"),
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["error"]["code"], "invalid_transition")
        self.assertEqual(
            self.client.get(f"/api/claims/{claim['id']}/", headers={"X-Tenant": self.slug}).json()["status"],
            "pending",
        )

    def test_refund_requires_idempotency_key(self):
        claim = create_claim(self.client, self.slug, amount_cents=7000)
        post_action(self.client, self.slug, claim["id"], "approve", expected_version=1)
        resp = post_action(self.client, self.slug, claim["id"], "refund", expected_version=2)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "idempotency_key_required")

    def test_sequential_replay_returns_same_entry(self):
        claim = create_claim(self.client, self.slug, amount_cents=7700)
        post_action(self.client, self.slug, claim["id"], "approve", expected_version=1)
        key = unique_key("replay")
        first = post_action(self.client, self.slug, claim["id"], "refund", expected_version=2, idempotency_key=key)
        self.assertEqual(first.status_code, 200, first.content)
        entry_id = first.json()["ledger_entry"]["id"]

        second = post_action(self.client, self.slug, claim["id"], "refund", expected_version=2, idempotency_key=key)
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(second.json()["ledger_entry"]["id"], entry_id)

        ledger = self.client.get("/api/ledger/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(ledger["count"], 1)
        wallet = self.client.get("/api/wallet/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(wallet["balance_cents"], 1_000_000 - 7700)

    def test_insufficient_funds(self):
        poor = create_tenant(self.client, balance_cents=1000)
        claim = create_claim(self.client, poor, amount_cents=5000)
        post_action(self.client, poor, claim["id"], "approve", expected_version=1)
        resp = post_action(
            self.client, poor, claim["id"], "refund", expected_version=2, idempotency_key=unique_key()
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["error"]["code"], "insufficient_funds")
        got = self.client.get(f"/api/claims/{claim['id']}/", headers={"X-Tenant": poor}).json()
        self.assertEqual(got["status"], "approved")
        self.assertEqual(
            self.client.get("/api/wallet/", headers={"X-Tenant": poor}).json()["balance_cents"], 1000
        )

    def test_events_endpoint(self):
        claim = create_claim(self.client, self.slug, amount_cents=1500)
        post_action(self.client, self.slug, claim["id"], "approve", expected_version=1)
        post_action(
            self.client, self.slug, claim["id"], "refund", expected_version=2, idempotency_key=unique_key()
        )
        events = self.client.get(f"/api/claims/{claim['id']}/events/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual([e["event"] for e in events["results"]], ["created", "approved", "refunded"])
