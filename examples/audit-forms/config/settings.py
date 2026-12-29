import sys
from pathlib import Path

from csp.constants import NONCE, NONE, SELF, STRICT_DYNAMIC


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "django-insecure-audit-forms-replace-me"

DEBUG = True

ALLOWED_HOSTS: list[str] = ["localhost", "127.0.0.1", "testserver"]

SITE_URL = "https://access.example"

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "next",
    "django.contrib.staticfiles",
    "access",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "csp.middleware.CSPMiddleware",
    "next.middleware.CompressionMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "script-src": [STRICT_DYNAMIC, NONCE],
        "style-src": [SELF, NONCE],
        "img-src": [SELF, SITE_URL],
        "object-src": [NONE],
        "base-uri": [NONE],
    }
}

TEMPLATES = [
    {
        "BACKEND": "next.templates.NextTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "audit-forms",
    },
    # A dedicated alias for wizard drafts so step data has its own store and lifetime.
    "wizards": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "audit-forms-wizards",
    },
    "runs": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "audit-forms-runs",
        "OPTIONS": {"MAX_ENTRIES": 10_000},
    },
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

SHARED_DIR = BASE_DIR.parent / "_shared"
sys.path.insert(0, str(SHARED_DIR))
STATICFILES_DIRS = [SHARED_DIR / "static"]
STATICFILES_FINDERS = [
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
    "next.assets.NextStaticFilesFinder",
]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": [
        {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            # Project-level page root carrying the shared HTML envelope.
            "DIRS": [str(BASE_DIR / "portal")],
            "PAGES_DIR": "pages",
        }
    ],
    "COMPONENT_BACKENDS": [
        {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [str(SHARED_DIR / "_components")],
            "COMPONENTS_DIR": "_components",
        }
    ],
    "FORM_ACTION_BACKENDS": [{"BACKEND": "access.backends.AuditedFormActionBackend"}],
    # Drafts live in a dedicated cache alias with a short lifetime for PII.
    "FORM_WIZARD_BACKEND": {
        "BACKEND": "next.forms.CacheFormWizardBackend",
        "OPTIONS": {"CACHE_ALIAS": "wizards", "TIMEOUT": 1800},
    },
    "FORM_RUN_BACKEND": {
        "BACKEND": "next.forms.CacheFormRunBackend",
        "OPTIONS": {"CACHE_ALIAS": "runs"},
    },
    "ASSET_VERSION": "v1",
    "SITE": {"URL": SITE_URL, "NAME": "next.dj audit"},
    "METADATA": {
        "DEFAULTS": {
            "viewport": "width=device-width, initial-scale=1",
            "icons": {
                "icon": {"url": "/static/access/icon.svg", "type": "image/svg+xml"}
            },
            "description": (
                "Access requests through a multi-step wizard with a dual audit trail."
            ),
            "title": {
                "template": "{title} · {site_name}",
                "default": "next.dj — Audit-trail forms",
            },
        }
    },
}
