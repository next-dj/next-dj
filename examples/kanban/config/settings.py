import os
import sys
from pathlib import Path

from next.conf import extend_default_backend


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "django-insecure-kanban-replace-me"

DEBUG = True

ALLOWED_HOSTS: list[str] = ["localhost", "127.0.0.1", "testserver"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "next",
    "django.contrib.staticfiles",
    "kanban",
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
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {"transaction_mode": "IMMEDIATE"},
        "TEST": {"NAME": BASE_DIR / "test.sqlite3"},
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "kanban",
    }
}

MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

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

VITE_MANIFEST = BASE_DIR / "kanban/static/kanban/dist/.vite/manifest.json"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": [
        {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            # Project-level page root carrying the shared HTML envelope.
            "DIRS": [str(BASE_DIR / "cockpit")],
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
    "ASSET_BACKENDS": [
        {
            "BACKEND": "next_dj_examples_shared.vite.ViteManifestBackend",
            "OPTIONS": {
                "KIND": "jsx",
                "DIST": "kanban/dist",
                "DEDUP_STRATEGY": "next.assets.collector.HashContentDedup",
                "JS_CONTEXT_POLICY": "next.assets.collector.DeepMergePolicy",
                "DEV_ORIGIN": os.environ.get("VITE_ORIGIN", ""),
                "VITE_ROOT": str(BASE_DIR),
                "MANIFEST_PATH": str(VITE_MANIFEST),
            },
        }
    ],
    "PARTIAL_BACKENDS": extend_default_backend(
        "PARTIAL_BACKENDS", OPTIONS={"VERSION": "v1"}
    ),
    "SITE": {"URL": "https://kanban.example", "NAME": "next.dj Kanban"},
    "METADATA": {
        "DEFAULTS": {
            "viewport": "width=device-width, initial-scale=1",
            "icons": {
                "icon": {"url": "/static/kanban/icon.svg", "type": "image/svg+xml"}
            },
            "description": (
                "A Kanban board on next.dj with React components and co-located assets."
            ),
            "title": {
                "template": "{title} · {site_name}",
                "default": "next.dj — Kanban",
            },
        }
    },
}
