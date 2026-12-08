import os
import sys
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "django-insecure-multi-tenant-replace-me"

DEBUG = True

ALLOWED_HOSTS: list[str] = ["localhost", "127.0.0.1", "testserver"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "next",
    "django.contrib.staticfiles",
    "notes",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "next.middleware.CompressionMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "notes.middleware.TenantMiddleware",
]

ROOT_URLCONF = "config.urls"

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
        "LOCATION": "multi-tenant",
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

ASSET_BUILD_ID = os.environ.get("NOTES_BUILD_ID", "2026.09.1")

SHARED_DIR = BASE_DIR.parent / "_shared"
# The shared kit ships Python helpers beside its components, so it joins sys.path.
sys.path.insert(0, str(SHARED_DIR))
STATICFILES_DIRS = [BASE_DIR / "static", SHARED_DIR / "static"]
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
            "DIRS": [BASE_DIR / "root_pages"],
            "PAGES_DIR": "pages",
            "OPTIONS": {
                "context_processors": [
                    "django.template.context_processors.request",
                    "notes.context_processors.tenant_theme",
                ]
            },
        }
    ],
    "COMPONENT_BACKENDS": [
        {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [str(BASE_DIR / "root_blocks"), str(SHARED_DIR / "_components")],
            "COMPONENTS_DIR": "_components",
        }
    ],
    "ASSET_BACKENDS": [{"BACKEND": "notes.backends.TenantPrefixAssetBackend"}],
    "ASSET_VERSION": ASSET_BUILD_ID,
    "SITE": {"URL": "https://notes.example", "NAME": "next.dj notes"},
    "METADATA": {
        "DEFAULTS": {
            "viewport": "width=device-width, initial-scale=1",
            "icons": {
                "icon": {"url": "/static/notes/icon.svg", "type": "image/svg+xml"}
            },
            "title": {
                "template": "{title} · {site_name}",
                "default": "next.dj — Multi-tenant notes",
            },
        }
    },
}
