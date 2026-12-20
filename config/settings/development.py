from .base import *

DEBUG = True

ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

INTERNAL_IPS = ["127.0.0.1"]

# Emails (e.g. password reset) print to the terminal instead of being sent
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"