from __future__ import annotations

import sys
from pathlib import Path

import django
from django.conf import settings


PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent


def _install_project_root_on_path() -> None:
    root_str = str(PROJECT_ROOT)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)


def build_test_settings() -> dict[str, object]:
    """Return the Django settings every test process configures."""
    return {
        "DEBUG": False,
        "DATABASES": {
            "default": {
                "ENGINE": "tests.database",
                "NAME": ":memory:",
                "TEST": {"NAME": ":memory:"},
            }
        },
        "TEMPLATES": [
            {
                "BACKEND": "next.templates.NextTemplates",
                "DIRS": [],
                "APP_DIRS": True,
                "OPTIONS": {
                    "context_processors": ["django.template.context_processors.request"]
                },
            }
        ],
        "INSTALLED_APPS": [
            "django.contrib.auth",
            "django.contrib.contenttypes",
            "django.contrib.sessions",
            "django.contrib.messages",
            "next",
            "django.contrib.staticfiles",
            "django.contrib.sitemaps",
        ],
        "MIDDLEWARE": [
            "next.middleware.SharedCacheGuardMiddleware",
            "django.middleware.security.SecurityMiddleware",
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django.middleware.common.CommonMiddleware",
            "django.middleware.csrf.CsrfViewMiddleware",
            "django.contrib.auth.middleware.AuthenticationMiddleware",
            "django.contrib.messages.middleware.MessageMiddleware",
            "django.middleware.clickjacking.XFrameOptionsMiddleware",
        ],
        "ROOT_URLCONF": "next.urls",
        "SECRET_KEY": "test-secret-key-not-for-production",
        "BASE_DIR": PROJECT_ROOT,
        "STATIC_URL": "/static/",
        "STATICFILES_FINDERS": [
            "django.contrib.staticfiles.finders.FileSystemFinder",
            "django.contrib.staticfiles.finders.AppDirectoriesFinder",
            "next.assets.NextStaticFilesFinder",
        ],
        "STORAGES": {
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        },
        "USE_TZ": True,
        "TIME_ZONE": "UTC",
        "NEXT_FRAMEWORK": {
            "PAGE_BACKENDS": [
                {
                    "BACKEND": "next.urls.FilePageBackend",
                    "PAGES_DIR": "pages",
                    "APP_DIRS": False,
                    "DIRS": [str(PROJECT_ROOT / "tests" / "site_pages")],
                    "OPTIONS": {},
                }
            ],
            "ROUTER": {"ENABLED": False},
        },
    }


def setup() -> None:
    """Configure Django settings and run `django.setup()` if not already done."""
    _install_project_root_on_path()
    if settings.configured:
        return

    settings.configure(**build_test_settings())
    # `django.setup()` builds the URL patterns, so `@action` handlers register first.

    django.setup()


__all__ = ["setup"]
