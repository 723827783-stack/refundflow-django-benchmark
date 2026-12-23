"""Domain services for RefundFlow.

All state changes for refund claims go through this module so the HTTP layer
stays thin.  The claim lifecycle implemented here is:

    pending --approve--> approved --refund--> refunded
    pending --reject---> rejected

Every successful transition appends an audit event.  A refund additionally
debits the tenant wallet and appends a ledger entry.
"""
from __future__ import annotations

import re

from django.db import IntegrityError, transaction
from django.utils import timezone

from .errors import ApiError, bad_request, conflict
from .models import AuditEvent, Claim, LedgerEntry, Tenant, Wallet

MAX_AMOUNT_CENTS = 10_000_000

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def _dt(value):
    return value.isoformat() if value is not None else None


def serialize_claim(claim: Claim) -> dict:
    return {
        "id": str(claim.id),
        "tenant": claim.tenant.slug if claim.tenant_id else None,
        "reference": claim.reference,
        "customer_name": claim.customer_name,
        "description": claim.description,
        "amount_cents": claim.amount_cents,
        "status": claim.status,
        "version": claim.version,
        "created_by": claim.created_by,
        "decided_by": claim.decided_by or None,
        "reject_reason": claim.reject_reason,
        "refunded_at": _dt(claim.refunded_at),
        "created_at": _dt(claim.created_at),
        "updated_at": _dt(claim.updated_at),
    }


def serialize_ledger_entry(entry: LedgerEntry) -> dict:
    return {
        "id": str(entry.id),
        "tenant": entry.tenant.slug if entry.tenant_id else None,
        "claim_id": str(entry.claim_id) if entry.claim_id else None,
        "kind": entry.kind,
        "amount_cents": entry.amount_cents,
        "idempotency_key": entry.idempotency_key,
        "memo": entry.memo,
        "created_at": _dt(entry.created_at),
    }


def serialize_audit_event(event: AuditEvent) -> dict:
    return {
        "id": event.id,
        "event": event.event,
        "actor": event.actor,
        "detail": event.detail,
        "created_at": _dt(event.created_at),
    }


def serialize_wallet(wallet: Wallet) -> dict:
    return {
        "balance_cents": wallet.balance_cents,
        "opening_balance_cents": wallet.opening_balance_cents,
        "version": wallet.version,
        "currency": "USD",
    }


def serialize_tenant(tenant: Tenant) -> dict:
    wallet = Wallet.objects.filter(tenant=tenant).first()
    return {
        "slug": tenant.slug,
        "name": tenant.name,
        "wallet": serialize_wallet(wallet) if wallet is not None else None,
    }


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------

def get_tenant(slug: str) -> Tenant:
    if not slug:
        raise bad_request("X-Tenant header is required", code="tenant_required")
    try:
        return Tenant.objects.get(slug=slug)
    except Tenant.DoesNotExist:
        raise ApiError(404, "tenant_not_found", f"unknown tenant {slug!r}")


def get_claim(tenant: Tenant, claim_id) -> Claim:
    try:
        return Claim.objects.select_related("tenant").get(pk=claim_id, tenant=tenant)
    except Claim.DoesNotExist:
        raise ApiError(404, "claim_not_found", "claim does not exist")


# ---------------------------------------------------------------------------
# Tenant provisioning (demo helper)
# ---------------------------------------------------------------------------

def create_tenant(*, slug, name, opening_balance_cents=0) -> Tenant:
    if not isinstance(slug, str) or not _SLUG_RE.match(slug):
        raise bad_request("slug must match ^[a-z0-9][a-z0-9-]{1,62}$")
    if not isinstance(name, str) or not name.strip():
        raise bad_request("name is required")
    if isinstance(opening_balance_cents, bool) or not isinstance(opening_balance_cents, int):
        raise bad_request("opening_balance_cents must be an integer")
    if opening_balance_cents < 0:
        raise bad_request("opening_balance_cents must be >= 0")
    try:
        with transaction.atomic():
            tenant = Tenant.objects.create(slug=slug, name=name.strip())
            Wallet.objects.create(
                tenant=tenant,
                balance_cents=opening_balance_cents,
                opening_balance_cents=opening_balance_cents,
            )
    except IntegrityError as exc:
        raise conflict("duplicate_tenant", f"tenant slug {slug!r} already exists") from exc
    return tenant


# ---------------------------------------------------------------------------
# Claim creation
# ---------------------------------------------------------------------------

def create_claim(
    tenant: Tenant,
    *,
    reference=None,
    customer_name=None,
    amount_cents=None,
    description="",
    created_by="system",
) -> Claim:
    if not isinstance(reference, str) or not reference.strip():
        raise bad_request("reference is required")
    reference = reference.strip()
    if len(reference) > 64:
        raise bad_request("reference must be at most 64 characters")

    if not isinstance(customer_name, str) or not customer_name.strip():
        raise bad_request("customer_name is required")
    customer_name = customer_name.strip()
    if len(customer_name) > 200:
        raise bad_request("customer_name must be at most 200 characters")

    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise bad_request("amount_cents must be an integer (cents)")
    if amount_cents <= 0:
        raise bad_request("amount_cents must be positive")
    if amount_cents > MAX_AMOUNT_CENTS:
        raise bad_request(f"amount_cents must be <= {MAX_AMOUNT_CENTS}")

    if description is None:
        description = ""
    if not isinstance(description, str):
        raise bad_request("description must be a string")
    if len(description) > 2000:
        raise bad_request("description must be at most 2000 characters")

    if not isinstance(created_by, str) or not created_by.strip():
        created_by = "system"
    created_by = created_by.strip()[:128]

    if Claim.objects.filter(tenant=tenant, reference=reference).exists():
        raise conflict("duplicate_reference", f"claim reference {reference!r} already exists for this tenant")

    try:
        with transaction.atomic():
            claim = Claim.objects.create(
                tenant=tenant,
                reference=reference,
                customer_name=customer_name,
                description=description,
                amount_cents=amount_cents,
                created_by=created_by,
            )
            AuditEvent.objects.create(
                tenant=tenant,
                claim=claim,
                event=AuditEvent.Event.CREATED,
                actor=created_by,
                detail={"amount_cents": amount_cents, "version": claim.version},
            )
    except IntegrityError as exc:
        raise conflict("duplicate_reference", f"claim reference {reference!r} already exists for this tenant") from exc
    return claim


# ---------------------------------------------------------------------------
# Claim lifecycle transitions
# ---------------------------------------------------------------------------

def approve_claim(tenant: Tenant, claim_id, *, actor: str, expected_version: int) -> Claim:
    """Approve a claim (pending -> approved)."""
    claim = get_claim(tenant, claim_id)

    if claim.status == Claim.Status.APPROVED:
        raise conflict("invalid_transition", "claim is already approved")

    with transaction.atomic():
        claim.status = Claim.Status.APPROVED
        claim.version = claim.version + 1
        claim.decided_by = actor
        claim.reject_reason = ""
        claim.save(update_fields=["status", "version", "decided_by", "reject_reason", "updated_at"])
        AuditEvent.objects.create(
            tenant=tenant,
            claim=claim,
            event=AuditEvent.Event.APPROVED,
            actor=actor,
            detail={"version": claim.version},
        )
    return claim


def reject_claim(tenant: Tenant, claim_id, *, actor: str, expected_version: int, reason: str = "") -> Claim:
    """Reject a claim (pending -> rejected)."""
    claim = get_claim(tenant, claim_id)

    if claim.status == Claim.Status.REJECTED:
        raise conflict("invalid_transition", "claim is already rejected")

    with transaction.atomic():
        claim.status = Claim.Status.REJECTED
        claim.version = claim.version + 1
        claim.decided_by = actor
        claim.reject_reason = (reason or "").strip()
        claim.save(update_fields=["status", "version", "decided_by", "reject_reason", "updated_at"])
        AuditEvent.objects.create(
            tenant=tenant,
            claim=claim,
            event=AuditEvent.Event.REJECTED,
            actor=actor,
            detail={"version": claim.version, "reason": claim.reject_reason},
        )
    return claim


def refund_claim(
    tenant: Tenant,
    claim_id,
    *,
    actor: str,
    expected_version: int,
    idempotency_key: str,
):
    """Refund an approved claim (approved -> refunded).

    Returns (claim, ledger_entry, replayed).
    """
    idempotency_key = (idempotency_key or "").strip()
    if not idempotency_key:
        raise bad_request("Idempotency-Key header is required", code="idempotency_key_required")
    if len(idempotency_key) > 128:
        raise bad_request("Idempotency-Key must be at most 128 characters")

    with transaction.atomic():
        claim = get_claim(tenant, claim_id)

        # A refund that already completed is replayed rather than repeated.
        if claim.status == Claim.Status.REFUNDED:
            entry = (
                LedgerEntry.objects.filter(tenant=tenant, claim=claim, kind=LedgerEntry.Kind.REFUND)
                .order_by("created_at", "id")
                .first()
            )
            if entry is None:
                raise conflict("invalid_transition", "claim is refunded but has no ledger entry")
            return claim, entry, True

        if claim.status != Claim.Status.APPROVED:
            raise conflict("invalid_transition", f"cannot refund a claim in status {claim.status!r}")

        wallet = Wallet.objects.get(tenant=tenant)
        if wallet.balance_cents < claim.amount_cents:
            raise conflict("insufficient_funds", "wallet balance is too low to cover this refund")

        wallet.balance_cents = wallet.balance_cents - claim.amount_cents
        wallet.version = wallet.version + 1
        wallet.save(update_fields=["balance_cents", "version", "updated_at"])

        entry = LedgerEntry.objects.create(
            tenant=tenant,
            claim=claim,
            kind=LedgerEntry.Kind.REFUND,
            amount_cents=-claim.amount_cents,
            idempotency_key=idempotency_key,
            memo=f"Refund for {claim.reference}",
        )

        claim.status = Claim.Status.REFUNDED
        claim.version = claim.version + 1
        claim.decided_by = actor
        claim.refunded_at = timezone.now()
        claim.save(update_fields=["status", "version", "decided_by", "refunded_at", "updated_at"])

        AuditEvent.objects.create(
            tenant=tenant,
            claim=claim,
            event=AuditEvent.Event.REFUNDED,
            actor=actor,
            detail={"version": claim.version, "ledger_entry_id": str(entry.id), "amount_cents": entry.amount_cents},
        )

    return claim, entry, False
