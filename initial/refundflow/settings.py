"""Django settings for the RefundFlow benchmark workspace.

This is an original, synthetic project. Configuration is environment-driven so
the same settings work against docker-compose Postgres, a local Postgres
instance, or the bundled pgserver helper (scripts/dev_postgres.py).

Connection settings are read from the standard libpq environment variables:
PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Development-only defaults. Do not reuse this key anywhere real.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-refundflow-local")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "billing",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "refundflow.urls"

TEMPLATES = []

WSGI_APPLICATION = "refundflow.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("PGDATABASE", "refundflow"),
        "USER": os.environ.get("PGUSER", "refundflow"),
        "PASSWORD": os.environ.get("PGPASSWORD", "refundflow"),
        "HOST": os.environ.get("PGHOST", "127.0.0.1"),
        "PORT": os.environ.get("PGPORT", "5432"),
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True
