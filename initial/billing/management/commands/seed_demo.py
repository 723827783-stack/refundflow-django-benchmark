"""Seed an idempotent demo dataset (two tenants and a handful of claims).

Usage:
    python manage.py seed_demo
"""
from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db import transaction

from billing.models import AuditEvent, Claim, LedgerEntry, Tenant, Wallet


DEMO = [
    {
        "tenant": "acme",
        "tenant_name": "Acme GmbH (synthetic)",
        "opening_balance_cents": 5_000_000,
        "claims": [
            ("ACME-1001", "A. Rivera", 24900, "pending", "Damaged item on delivery"),
            ("ACME-1002", "B. Okafor", 8900, "pending", "Duplicate charge"),
            ("ACME-1003", "C. Lindqvist", 42000, "pending", "Cancelled order"),
        ],
    },
    {
        "tenant": "globex",
        "tenant_name": "Globex Labs (synthetic)",
        "opening_balance_cents": 2_500_000,
        "claims": [
            ("GLOBEX-2001", "D. Tanaka", 15500, "pending", "Late shipment"),
            ("GLOBEX-2002", "E. Mbeki", 30000, "pending", "Wrong item shipped"),
        ],
    },
]


class Command(BaseCommand):
    help = "Create a small synthetic demo dataset. Safe to run more than once."

    @transaction.atomic
    def handle(self, *args, **options):
        created = 0
        for spec in DEMO:
            tenant = Tenant.objects.filter(slug=spec["tenant"]).first()
            if tenant is None:
                tenant = Tenant.objects.create(slug=spec["tenant"], name=spec["tenant_name"])
            Wallet.objects.get_or_create(
                tenant=tenant,
                defaults={
                    "balance_cents": spec["opening_balance_cents"],
                    "opening_balance_cents": spec["opening_balance_cents"],
                },
            )
            for reference, customer, amount, _status, description in spec["claims"]:
                if Claim.objects.filter(tenant=tenant, reference=reference).exists():
                    continue
                claim = Claim.objects.create(
                    tenant=tenant,
                    reference=reference,
                    customer_name=customer,
                    description=description,
                    amount_cents=amount,
                    created_by="demo-seeder",
                )
                AuditEvent.objects.create(
                    tenant=tenant,
                    claim=claim,
                    event=AuditEvent.Event.CREATED,
                    actor="demo-seeder",
                    detail={"amount_cents": amount, "version": claim.version},
                )
                created += 1
        self.stdout.write(self.style.SUCCESS(f"seed_demo complete: {created} new claim(s) created"))
