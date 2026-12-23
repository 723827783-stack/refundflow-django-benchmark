"""JSON HTTP layer for RefundFlow.

The views are deliberately thin: parse/validate the request, delegate to
billing.services, serialise the result.  Errors raised as ApiError become
`{"error": {"code": ..., "message": ...}}` responses.
"""
from __future__ import annotations

import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import services
from .errors import ApiError, bad_request, method_not_allowed
from .models import AuditEvent, Claim, LedgerEntry, Wallet


def _api(fn):
    """Turn ApiError into a JSON error response."""

    @csrf_exempt
    def wrapper(request, *args, **kwargs):
        try:
            return fn(request, *args, **kwargs)
        except ApiError as exc:
            return JsonResponse({"error": {"code": exc.code, "message": exc.message}}, status=exc.status)

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _payload(request) -> dict:
    raw = request.body or b""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise bad_request("request body must be valid JSON", code="invalid_json")
    if not isinstance(data, dict):
        raise bad_request("request body must be a JSON object", code="invalid_json")
    return data


def _tenant(request):
    return services.get_tenant(request.headers.get("X-Tenant", "").strip())


def _actor(payload: dict) -> str:
    actor = payload.get("actor")
    if not isinstance(actor, str) or not actor.strip():
        raise bad_request("actor is required")
    return actor.strip()[:128]


def _expected_version(payload: dict) -> int:
    value = payload.get("expected_version")
    if isinstance(value, bool) or not isinstance(value, int):
        raise bad_request("expected_version must be an integer")
    return value


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@_api
def health(request):
    return JsonResponse({"status": "ok", "service": "refundflow"})


@_api
def tenants(request):
    if request.method != "POST":
        raise method_not_allowed()
    payload = _payload(request)
    tenant = services.create_tenant(
        slug=payload.get("slug"),
        name=payload.get("name"),
        opening_balance_cents=payload.get("opening_balance_cents", 0),
    )
    return JsonResponse(services.serialize_tenant(tenant), status=201)


@_api
def claims_collection(request):
    tenant = _tenant(request)

    if request.method == "GET":
        qs = Claim.objects.filter(tenant=tenant).select_related("tenant")
        status_filter = request.GET.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        claims = list(qs.order_by("-created_at", "id"))
        return JsonResponse(
            {"count": len(claims), "results": [services.serialize_claim(c) for c in claims]}
        )

    if request.method == "POST":
        payload = _payload(request)
        claim = services.create_claim(
            tenant,
            reference=payload.get("reference"),
            customer_name=payload.get("customer_name"),
            amount_cents=payload.get("amount_cents"),
            description=payload.get("description", ""),
            created_by=payload.get("created_by", "system"),
        )
        return JsonResponse(services.serialize_claim(claim), status=201)

    raise method_not_allowed()


@_api
def claim_detail(request, claim_id):
    tenant = _tenant(request)
    if request.method != "GET":
        raise method_not_allowed()
    claim = services.get_claim(tenant, claim_id)
    return JsonResponse(services.serialize_claim(claim))


@_api
def claim_approve(request, claim_id):
    tenant = _tenant(request)
    if request.method != "POST":
        raise method_not_allowed()
    payload = _payload(request)
    claim = services.approve_claim(
        tenant,
        claim_id,
        actor=_actor(payload),
        expected_version=_expected_version(payload),
    )
    return JsonResponse(services.serialize_claim(claim))


@_api
def claim_reject(request, claim_id):
    tenant = _tenant(request)
    if request.method != "POST":
        raise method_not_allowed()
    payload = _payload(request)
    reason = payload.get("reason", "")
    if reason is None:
        reason = ""
    if not isinstance(reason, str):
        raise bad_request("reason must be a string")
    claim = services.reject_claim(
        tenant,
        claim_id,
        actor=_actor(payload),
        expected_version=_expected_version(payload),
        reason=reason,
    )
    return JsonResponse(services.serialize_claim(claim))


@_api
def claim_refund(request, claim_id):
    tenant = _tenant(request)
    if request.method != "POST":
        raise method_not_allowed()
    payload = _payload(request)
    claim, entry, replayed = services.refund_claim(
        tenant,
        claim_id,
        actor=_actor(payload),
        expected_version=_expected_version(payload),
        idempotency_key=request.headers.get("Idempotency-Key", ""),
    )
    return JsonResponse(
        {
            "claim": services.serialize_claim(claim),
            "ledger_entry": services.serialize_ledger_entry(entry),
            "replayed": replayed,
        }
    )


@_api
def claim_events(request, claim_id):
    tenant = _tenant(request)
    if request.method != "GET":
        raise method_not_allowed()
    claim = services.get_claim(tenant, claim_id)
    events = list(AuditEvent.objects.filter(tenant=tenant, claim=claim).order_by("id"))
    return JsonResponse(
        {"count": len(events), "results": [services.serialize_audit_event(e) for e in events]}
    )


@_api
def wallet(request):
    tenant = _tenant(request)
    if request.method != "GET":
        raise method_not_allowed()
    w = Wallet.objects.get(tenant=tenant)
    return JsonResponse(services.serialize_wallet(w))


@_api
def ledger(request):
    tenant = _tenant(request)
    if request.method != "GET":
        raise method_not_allowed()
    entries = list(LedgerEntry.objects.filter(tenant=tenant).order_by("created_at", "id"))
    return JsonResponse(
        {"count": len(entries), "results": [services.serialize_ledger_entry(e) for e in entries]}
    )
