"""Small helpers shared by the visible test suite."""
from __future__ import annotations

import json
import threading
import uuid
from contextlib import contextmanager

from django.db import connection
from django.test import Client


def unique_slug(prefix: str = "t") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def unique_key(prefix: str = "key") -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def create_tenant(client: Client, *, balance_cents: int = 1_000_000, slug: str | None = None) -> str:
    slug = slug or unique_slug()
    resp = client.post(
        "/api/tenants/",
        data=json.dumps({"slug": slug, "name": f"Tenant {slug}", "opening_balance_cents": balance_cents}),
        content_type="application/json",
    )
    assert resp.status_code == 201, resp.content
    return slug


def create_claim(
    client: Client,
    slug: str,
    *,
    reference: str | None = None,
    amount_cents: int = 12500,
    customer_name: str = "Test Customer",
) -> dict:
    reference = reference or f"REF-{uuid.uuid4().hex[:8]}"
    resp = client.post(
        "/api/claims/",
        data=json.dumps(
            {"reference": reference, "customer_name": customer_name, "amount_cents": amount_cents}
        ),
        content_type="application/json",
        headers={"X-Tenant": slug},
    )
    assert resp.status_code == 201, resp.content
    return resp.json()


def post_action(
    client: Client,
    slug: str,
    claim_id: str,
    action: str,
    *,
    actor: str = "tester",
    expected_version: int | None = None,
    idempotency_key: str | None = None,
    extra: dict | None = None,
):
    body = {"actor": actor}
    if expected_version is not None:
        body["expected_version"] = expected_version
    if extra:
        body.update(extra)
    headers = {"X-Tenant": slug}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return client.post(
        f"/api/claims/{claim_id}/{action}/",
        data=json.dumps(body),
        content_type="application/json",
        headers=headers,
    )


def get_json(client: Client, path: str, slug: str | None = None):
    headers = {"X-Tenant": slug} if slug else None
    return client.get(path, headers=headers)


@contextmanager
def sleep_trigger(table: str, event: str = "INSERT", seconds: float = 0.35):
    """Temporarily make writes to `table` sleep, to widen race windows.

    PostgreSQL only; used by the concurrency reproductions.
    """
    with connection.cursor() as cur:
        cur.execute("DROP TRIGGER IF EXISTS test_sleep_trigger ON " + table)
        cur.execute("DROP FUNCTION IF EXISTS test_sleep_trigger_fn() CASCADE")
        cur.execute(
            "CREATE FUNCTION test_sleep_trigger_fn() RETURNS trigger AS $$ "
            "BEGIN PERFORM pg_sleep(" + f"{float(seconds):.3f}" + "); RETURN NEW; END; $$ LANGUAGE plpgsql"
        )
        cur.execute(
            "CREATE TRIGGER test_sleep_trigger BEFORE " + event + " ON " + table
            + " FOR EACH ROW EXECUTE FUNCTION test_sleep_trigger_fn()"
        )
    try:
        yield
    finally:
        with connection.cursor() as cur:
            cur.execute("DROP TRIGGER IF EXISTS test_sleep_trigger ON " + table)
            cur.execute("DROP FUNCTION IF EXISTS test_sleep_trigger_fn()")


def run_concurrently(callables, timeout: float = 60.0):
    """Run zero-argument callables on their own threads, released by a barrier."""
    n = len(callables)
    barrier = threading.Barrier(n, timeout=30)
    results = [None] * n

    def _worker(i: int) -> None:
        from django.db import connections

        try:
            barrier.wait()
            results[i] = callables[i]()
        except Exception as exc:  # pragma: no cover - surfaced by the assertion
            results[i] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=_worker, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=timeout)
    return results
