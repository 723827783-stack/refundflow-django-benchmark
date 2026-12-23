"""Create (or report) a tenant and its pre-funded wallet.

Usage:
    python manage.py seed_tenant acme --name "Acme GmbH" --opening-balance-cents 500000
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from billing.models import Tenant, Wallet


class Command(BaseCommand):
    help = "Create a tenant and its wallet if they do not exist yet."

    def add_arguments(self, parser):
        parser.add_argument("slug")
        parser.add_argument("--name", default=None)
        parser.add_argument("--opening-balance-cents", type=int, default=1_000_000)

    def handle(self, *args, **options):
        slug = options["slug"]
        name = options["name"] or slug.replace("-", " ").title()
        tenant = Tenant.objects.filter(slug=slug).first()
        if tenant is None:
            tenant = Tenant.objects.create(slug=slug, name=name)
        wallet, _ = Wallet.objects.get_or_create(
            tenant=tenant,
            defaults={
                "balance_cents": options["opening_balance_cents"],
                "opening_balance_cents": options["opening_balance_cents"],
            },
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"tenant={tenant.slug} name={tenant.name!r} balance_cents={wallet.balance_cents}"
            )
        )
