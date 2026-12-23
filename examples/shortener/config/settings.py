import sys
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "django-insecure-shortener-key-replace-me"

DEBUG = True

ALLOWED_HOSTS: list[str] = ["localhost", "go.localhost", "127.0.0.1", "testserver"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "next",
    "django.contrib.staticfiles",
    "shortener",
    "go",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "next.middleware.CompressionMiddleware",
    "config.hosts.GoHostMiddleware",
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

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "ATOMIC_REQUESTS": True,
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "shortener-clicks",
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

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
            # The project-level page root `host/` owns the shared `layout.djx` envelope.
            "DIRS": [str(BASE_DIR / "host")],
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
    "URLCONFS": ["config.go_urls"],
    "ASSET_VERSION": "v1",
    "SITE": {
        "URL": "config.hosts.site_url",
        "NAME": "next.dj shortener",
        "INDEXABLE": True,
    },
    "SEO": {"ROBOTS": "config.robots"},
    "METADATA": {
        "DEFAULTS": {
            "viewport": "width=device-width, initial-scale=1",
            "icons": {
                "icon": {"url": "/static/shortener/icon.svg", "type": "image/svg+xml"}
            },
            "description": (
                "Shorten a link, share it and count its clicks with next.dj."
            ),
            "title": {
                "template": "{title} · {site_name}",
                "default": "next.dj — URL shortener",
            },
        }
    },
}
