import os
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured
BASE_DIR = Path(__file__).resolve().parent.parent
ON_VERCEL = bool(os.environ.get("VERCEL"))
# Debug is ON for local runs and OFF on Vercel unless DJANGO_DEBUG=1 is set
# explicitly, so a deployed site never shows tracebacks/settings to visitors.
DEBUG = os.environ.get("DJANGO_DEBUG", "0" if ON_VERCEL else "1") == "1"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if ON_VERCEL:
        raise ImproperlyConfigured("Set the DJANGO_SECRET_KEY environment variable in Vercel.")
    SECRET_KEY = "django-insecure-local-dev-only-key"


def _env_list(name, default):
    raw = os.environ.get(name)
    return [x.strip() for x in raw.split(",") if x.strip()] if raw else default


# Comma-separated, e.g. DJANGO_ALLOWED_HOSTS="tabletap.in,www.tabletap.in"
ALLOWED_HOSTS = _env_list("DJANGO_ALLOWED_HOSTS", [".vercel.app", "localhost", "127.0.0.1", "[::1]"])
# e.g. DJANGO_CSRF_TRUSTED_ORIGINS="https://tabletap.in"
CSRF_TRUSTED_ORIGINS = _env_list("DJANGO_CSRF_TRUSTED_ORIGINS", ["https://*.vercel.app"])
if not DEBUG:
    # Vercel terminates TLS and forwards the original scheme in this header;
    # without it request.build_absolute_uri() (QR codes) would emit http://.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "3600"))
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "core",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.ReplaceRedirectMiddleware",
    "core.middleware.FreshPagesMiddleware",
]
ROOT_URLCONF = "qrtap.urls"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.debug",
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages"]}}]
WSGI_APPLICATION = "qrtap.wsgi.application"
# Database — this is the Blocker 1 fix.
# Vercel serverless functions each have their own /tmp, so SQLite on /tmp
# is NOT shared: every instance re-seeds its own database, table tokens
# rotate, orders vanish, and login sessions die when routing switches
# instances. The fix is one shared database outside Vercel: hosted Postgres.
# Set DATABASE_URL (or, via Vercel's Neon integration, POSTGRES_URL) and
# every instance talks to the SAME database, so data, tokens and sessions
# persist. Without a URL, Vercel falls back to /tmp SQLite (view-only mode)
# and local runs still use a local SQLite file.
_DB_URL = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
if _DB_URL:
    import dj_database_url
    # conn_max_age=0: do not hold pooled connections across serverless
    # invocations (Neon's pooler manages the actual pooling).
    # SSL only for Postgres (Neon requires it); sqlite URLs must not get
    # an sslmode parameter or they crash with "sslmode is an invalid
    # keyword argument".
    _is_pg = _DB_URL.startswith(("postgres://", "postgresql://"))
    DATABASES = {"default": dj_database_url.parse(_DB_URL, conn_max_age=0, ssl_require=_is_pg)}
elif os.environ.get("VERCEL"):
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": "/tmp/db.sqlite3"}}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}, "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"}}
# Vercel never runs collectstatic, so let WhiteNoise serve straight from
# STATICFILES_DIRS (the static/ folder) instead of the empty STATIC_ROOT.
WHITENOISE_USE_FINDERS = True
# Uploaded menu photos. Vercel's filesystem is read-only and not shared, so
# on Vercel photos need S3-compatible object storage (AWS S3, Cloudflare R2,
# Supabase Storage, Backblaze B2...). Set AWS_STORAGE_BUCKET_NAME plus
# AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (and AWS_S3_ENDPOINT_URL for
# non-AWS providers, AWS_S3_CUSTOM_DOMAIN for a public URL). Without it,
# local runs keep using media/ and Vercel rejects uploads with a message.
if os.environ.get("AWS_STORAGE_BUCKET_NAME"):
    STORAGES["default"] = {"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": {
        "bucket_name": os.environ["AWS_STORAGE_BUCKET_NAME"],
        "endpoint_url": os.environ.get("AWS_S3_ENDPOINT_URL") or None,
        "custom_domain": os.environ.get("AWS_S3_CUSTOM_DOMAIN") or None,
        "region_name": os.environ.get("AWS_S3_REGION_NAME") or None,
        "querystring_auth": os.environ.get("AWS_QUERYSTRING_AUTH", "0") == "1",
        "file_overwrite": False,
    }}
    MEDIA_STORAGE_READY = True
else:
    MEDIA_STORAGE_READY = not ON_VERCEL
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"
# Shown on the Help page. Replace with your real support line/email
# (env vars on Vercel) before going live.
SUPPORT_TOLL_FREE = os.environ.get("SUPPORT_TOLL_FREE", "1800 000 0000")
SUPPORT_EMAIL = os.environ.get("SUPPORT_EMAIL", "support@tabletap.example")
SUPPORT_HOURS = os.environ.get("SUPPORT_HOURS", "Every day, 9 AM – 9 PM IST")
GST_RATE = "0.05"  # string so it converts to Decimal exactly
LOGGING = {"version": 1, "disable_existing_loggers": False,
           "handlers": {"console": {"class": "logging.StreamHandler"}},
           "root": {"handlers": ["console"], "level": "WARNING"}}
