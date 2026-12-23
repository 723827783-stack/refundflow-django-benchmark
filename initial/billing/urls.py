from django.urls import path

from . import views

app_name = "billing"

urlpatterns = [
    path("health/", views.health, name="health"),
    path("tenants/", views.tenants, name="tenants"),
    path("claims/", views.claims_collection, name="claims-collection"),
    path("claims/<uuid:claim_id>/", views.claim_detail, name="claim-detail"),
    path("claims/<uuid:claim_id>/approve/", views.claim_approve, name="claim-approve"),
    path("claims/<uuid:claim_id>/reject/", views.claim_reject, name="claim-reject"),
    path("claims/<uuid:claim_id>/refund/", views.claim_refund, name="claim-refund"),
    path("claims/<uuid:claim_id>/events/", views.claim_events, name="claim-events"),
    path("wallet/", views.wallet, name="wallet"),
    path("ledger/", views.ledger, name="ledger"),
]
