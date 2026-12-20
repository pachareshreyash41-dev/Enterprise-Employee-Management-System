"""Settings used only by the test suite (pytest.ini points here)."""
import os

# base.py reads SECRET_KEY when it is imported, so this has to come first
os.environ.setdefault("SECRET_KEY", "test-only-secret-key-not-for-production")
os.environ.setdefault("DEBUG", "False")

from .base import *

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost"]

# Always a throwaway in-memory database, whatever DATABASE_URL says in .env
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # fast, tests only
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"