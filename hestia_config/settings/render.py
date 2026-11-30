"""Settings for the Hestia web service on Render."""

from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .base import *

DEBUG = False
ACCOUNT_PUBLIC_ORIGIN = env("ACCOUNT_PUBLIC_ORIGIN", default=env("RENDER_EXTERNAL_URL", default="")).rstrip("/")
origin = urlsplit(ACCOUNT_PUBLIC_ORIGIN)
if origin.scheme != "https" or not origin.hostname or origin.username or origin.path or origin.query or origin.fragment:
    raise ImproperlyConfigured("Set an HTTPS account origin or deploy as a Render web service.")

ALLOWED_HOSTS = [origin.hostname]
render_hostname = env("RENDER_EXTERNAL_HOSTNAME", default="")
if render_hostname and render_hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(render_hostname)
CSRF_TRUSTED_ORIGINS = [ACCOUNT_PUBLIC_ORIGIN]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 3600
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

DATABASES = {"default": env.db("DATABASE_URL")}
if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":
    raise ImproperlyConfigured("Render requires a PostgreSQL DATABASE_URL.")
DATABASES["default"]["OPTIONS"].update(sslmode="require", connect_timeout=10)
DATABASES["default"]["CONN_MAX_AGE"] = 0

MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1,
                  "whitenoise.middleware.WhiteNoiseMiddleware")
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="")
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_SIGNUP_ENABLED = bool(EMAIL_HOST and DEFAULT_FROM_EMAIL)
