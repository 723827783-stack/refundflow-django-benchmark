"""Reproductions of the two incidents described in the incident report.

These tests FAIL on the starter workspace.  They are visible reproductions,
not the full acceptance suite: reviewers run an independent verifier that
also exercises other tenants, amounts and interleavings.
"""
from __future__ import annotations

from django.test import Client, TransactionTestCase

from .helpers import (
    create_claim,
    create_tenant,
    post_action,
    run_concurrently,
    sleep_trigger,
    unique_key,
)


class StateRollbackReproductionTests(TransactionTestCase):
    def setUp(self):
        self.client = Client()
        self.slug = create_tenant(self.client, balance_cents=1_000_000)

    def _make_refunded_claim(self, amount_cents=12500):
        claim = create_claim(self.client, self.slug, amount_cents=amount_cents)
        cid = claim["id"]
        post_action(self.client, self.slug, cid, "approve", actor="carol", expected_version=1)
        resp = post_action(
            self.client, self.slug, cid, "refund", actor="finance", expected_version=2,
            idempotency_key=unique_key("refund"),
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        return cid

    def test_stale_reject_does_not_revert_refunded_claim(self):
        """An old 'reject' request (expected_version=1) lands after the refund."""
        cid = self._make_refunded_claim()
        resp = post_action(
            self.client, self.slug, cid, "reject", actor="old-tab", expected_version=1,
            extra={"reason": "stale click"},
        )
        self.assertEqual(resp.status_code, 409, resp.content)
        claim = self.client.get(f"/api/claims/{cid}/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(claim["status"], "refunded")
        self.assertEqual(claim["version"], 3)

    def test_stale_approve_does_not_reopen_refunded_claim(self):
        cid = self._make_refunded_claim()
        resp = post_action(self.client, self.slug, cid, "approve", actor="old-tab", expected_version=1)
        self.assertEqual(resp.status_code, 409, resp.content)
        claim = self.client.get(f"/api/claims/{cid}/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(claim["status"], "refunded")
        self.assertEqual(claim["version"], 3)


class ConcurrencyReproductionTests(TransactionTestCase):
    def setUp(self):
        self.client = Client()
        self.slug = create_tenant(self.client, balance_cents=1_000_000)

    def test_concurrent_same_key_refund_creates_one_ledger_entry(self):
        claim = create_claim(self.client, self.slug, amount_cents=12500)
        cid = claim["id"]
        post_action(self.client, self.slug, cid, "approve", expected_version=1)
        key = unique_key("race")

        def call():
            return post_action(
                Client(), self.slug, cid, "refund", actor="finance", expected_version=2,
                idempotency_key=key,
            )

        with sleep_trigger("billing_ledger_entry", "INSERT", seconds=0.4):
            results = run_concurrently([call] * 5)

        statuses = [r.status_code for r in results]
        self.assertNotIn(500, statuses, statuses)
        self.assertIn(200, statuses, statuses)

        ledger = self.client.get("/api/ledger/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(ledger["count"], 1, [e["idempotency_key"] for e in ledger["results"]])
        wallet = self.client.get("/api/wallet/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(wallet["balance_cents"], 1_000_000 - 12500)

    def test_concurrent_approvals_have_a_single_winner(self):
        claim = create_claim(self.client, self.slug, amount_cents=12500)
        cid = claim["id"]

        def call():
            return post_action(Client(), self.slug, cid, "approve", actor="carol", expected_version=1)

        with sleep_trigger("billing_claim", "UPDATE", seconds=0.4):
            results = run_concurrently([call] * 5)

        statuses = [r.status_code for r in results]
        self.assertEqual(statuses.count(200), 1, statuses)
        claim = self.client.get(f"/api/claims/{cid}/", headers={"X-Tenant": self.slug}).json()
        self.assertEqual(claim["version"], 2)
        events = self.client.get(f"/api/claims/{cid}/events/", headers={"X-Tenant": self.slug}).json()
        approved = [e for e in events["results"] if e["event"] == "approved"]
        self.assertEqual(len(approved), 1)
