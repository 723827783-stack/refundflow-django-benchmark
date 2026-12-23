"""Data model for RefundFlow: tenants, wallets, refund claims and the ledger.

The schema is part of the benchmark contract (see docs/API.md). You may add
models/fields/migrations, but do not rename the existing models, fields,
table names or the choices of `Claim.status`.
"""
from __future__ import annotations

import uuid

from django.db import models


class Tenant(models.Model):
    slug = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "billing_tenant"
        ordering = ["slug"]

    def __str__(self) -> str:  # pragma: no cover - admin convenience
        return self.slug


class Wallet(models.Model):
    """Pre-funded refund wallet for a tenant. Amounts are integer cents."""

    tenant = models.OneToOneField(Tenant, on_delete=models.CASCADE, related_name="wallet")
    balance_cents = models.BigIntegerField(default=0)
    opening_balance_cents = models.BigIntegerField(default=0)
    version = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "billing_wallet"


class Claim(models.Model):
    """A customer refund claim moving through the approval workflow."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        REFUNDED = "refunded", "Refunded"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="claims")
    reference = models.CharField(max_length=64)
    customer_name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    amount_cents = models.BigIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    version = models.PositiveIntegerField(default=1)
    created_by = models.CharField(max_length=128, default="system")
    decided_by = models.CharField(max_length=128, blank=True, default="")
    reject_reason = models.TextField(blank=True, default="")
    refunded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "billing_claim"
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "reference"],
                name="uniq_claim_reference_per_tenant",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status"], name="claim_tenant_status_idx"),
        ]


class LedgerEntry(models.Model):
    """Append-only wallet ledger. A refund is recorded with a negative amount."""

    class Kind(models.TextChoices):
        REFUND = "refund", "Refund"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="ledger_entries")
    claim = models.ForeignKey(Claim, on_delete=models.PROTECT, related_name="ledger_entries", null=True, blank=True)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.REFUND)
    amount_cents = models.BigIntegerField()
    idempotency_key = models.CharField(max_length=128, blank=True, default="")
    memo = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "billing_ledger_entry"
        ordering = ["created_at", "id"]
        indexes = [
            # NOTE: this index is not unique. See docs/API.md for the
            # idempotency requirements the refund endpoint has to satisfy.
            models.Index(fields=["tenant", "idempotency_key"], name="ledger_tenant_idem_idx"),
        ]


class AuditEvent(models.Model):
    """Append-only audit trail of everything that happened to a claim."""

    class Event(models.TextChoices):
        CREATED = "created", "Created"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        REFUNDED = "refunded", "Refunded"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="audit_events")
    claim = models.ForeignKey(Claim, on_delete=models.CASCADE, related_name="events")
    event = models.CharField(max_length=32)
    actor = models.CharField(max_length=128)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "billing_audit_event"
        ordering = ["id"]
