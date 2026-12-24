# Project setup

Read this file to install next.dj, to add it to a running Django project, or to move a section of that project to pages. [architecture.md](architecture.md) decides which file a piece of logic belongs in.

## Contents

- [Install in a new project](#install-in-a-new-project)
- [Add to an existing project](#add-to-an-existing-project)
- [Move a section to pages](#move-a-section-to-pages)
- [A shared layout for several apps](#a-shared-layout-for-several-apps)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Install in a new project

next.dj has no project template and no scaffolding command. A project is `startproject` plus the edits below.

```bash
uv init --bare
uv add next.dj
uv run django-admin startproject config .
uv run python manage.py startapp notes
```

The PyPI name is `next.dj` and the import name is `next`. Delete the `views.py`, `tests.py` and `admin.py` that `startapp` writes, and create a file again when it gets content.

Replace `INSTALLED_APPS` and `TEMPLATES`, and add `STATICFILES_FINDERS`, which `startproject` does not generate.

`config/settings.py`:

```python
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "next",
    "django.contrib.staticfiles",
    "notes",
]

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
            ],
        },
    },
]

STATICFILES_FINDERS = [
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
    "next.assets.NextStaticFilesFinder",
]
```

The file router goes last in the URLconf, so an existing route wins over a page at the same URL.

`config/urls.py`:

```python
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", include("next.urls")),
]
```

`NEXT_FRAMEWORK` is optional. The defaults find a `pages/` tree in every installed app and a `_components/` folder inside it, so add a key only to change a default.

Create `notes/pages/page.py` and `notes/pages/template.djx`, then run `uv run python manage.py makemigrations`, `migrate`, `check` and `runserver`. The core pattern of the skill is a complete first feature. It redirects anonymous visitors to `/accounts/login/`, which needs a `registration/login.html` template in an app or in `TEMPLATES["DIRS"]`:

`notes/templates/registration/login.html`:

```html
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <title>Sign in</title>
  </head>
  <body>
    <form method="post">
      {% csrf_token %}
      {{ form.as_div }}
      <button type="submit">Sign in</button>
    </form>
  </body>
</html>
```

Set `LOGIN_REDIRECT_URL = "/"`, or Django sends a signed-in user to `/accounts/profile/`. A sign-out button, a login page that uses the layout of the site, and the setting that requires a login for the whole project are in [access-and-security.md](access-and-security.md).

### Optional packages

| Need | Command |
| --- | --- |
| test helpers of `next.testing` | `uv add --dev pytest pytest-django "next.dj[testing]"` |
| WebSocket in development and an ASGI server | `uv add "uvicorn[standard]"` |
| realtime across several processes | `uv add "next.dj[broker]"` |

## Add to an existing project

Make the same edits and move nothing yet. Existing routes keep answering because they stand above the include.

- [ ] Add `"next"` below `django.contrib.admin` and above `django.contrib.staticfiles`.
- [ ] Change the `BACKEND` of the existing `TEMPLATES` entry to `next.templates.NextTemplates` and keep its `DIRS` and `OPTIONS`. Existing `.html` templates keep rendering. Remove an `OPTIONS["loaders"]` key, because the backend brings its own loaders, and set `"APP_DIRS": True` then, or no template of an app is found. Add `"NAME": "django"` when the project names the engine, as in `engines["django"]` or `using="django"`.
- [ ] Keep the `request` context processor.
- [ ] Add the finder after the finders of Django. Without a `STATICFILES_FINDERS` setting, write the full list from above.
- [ ] Append `path("", include("next.urls"))` as the last URL pattern.
- [ ] Run `manage.py check` and the existing tests. Both pass before the first page exists.

## Move a section to pages

Start with a section that mostly reads and that few pages link to. This example moves `/blog/` of an app named `blog`.

1. Create the tree inside the app that owns the section, `blog/pages/blog/page.py` for `/blog/`. The old view keeps answering while its URL entry stands above the include.
2. Turn `get_context_data` into `@context` callables, access decorators into `page.login_required()` or `page.permission_required()`, and each form view into a form class with `Meta` access.
3. Replace `{% extends %}` and blocks with a `layout.djx`, and `{% include %}` of a reusable fragment with a component where it has its own CSS or slots.
4. Delete the `path("blog/", ...)` entry. The pages take over, and putting the entry back is the rollback.
5. Replace old route names. `blog:index` becomes `next:page_blog`, and `manage.py routes` prints every new name.
6. Compare `manage.py permissions` with the access the old views enforced.

A middleware or proxy rule keyed on `/blog/` stops covering the form posts of the section, because every action posts to `/_next/form/<uid>/`. Move the rule into a page declaration or a `Meta` guard.

A JSON API stays an ordinary Django or DRF URLconf above the include. next.dj renders HTML for browsers and brings no serializer layer.

## A shared layout for several apps

Put the outer shell in a project-level page root. Its `layout.djx` wraps the pages of every app.

`config/settings.py`, the `NEXT_FRAMEWORK` setting:

```python
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": [
        {
            "BACKEND": "next.urls.FilePageBackend",
            "DIRS": [str(BASE_DIR / "chrome")],
            "APP_DIRS": True,
            "PAGES_DIR": "pages",
        }
    ],
}
```

The document shell then lives in `chrome/layout.djx`, and app layouts hold only section markup. The markup is all that is shared. Access rules, context and metadata of a `page.py` in `chrome/` reach no page of an app, so each app tree declares its own, or `LOGIN_REQUIRED` closes them all.

Every app shares one URL space. `billing/pages/billing/page.py` answers `/billing/`, and [pages-and-routing.md](pages-and-routing.md) shows how to mount a tree under a prefix instead.

## Gotchas

- `"next"` below `django.contrib.staticfiles` keeps `runserver` on WSGI, so a WebSocket page falls back to SSE. `next.server.W001` reports it once uvicorn is installed.
- `"next"` above `django.contrib.admin` breaks reversing of admin URLs, and `next.apps.E008` reports it.
- `request.next` belongs to the framework. A middleware that assigns it makes every page fail, so keep project state under another attribute.
- A context processor overwrites a `@context` value of the same name, the opposite of a Django view. Avoid the keys `request`, `user`, `messages` and `perms`.
- Windows refuses a colon in a directory name. Use `[id]` there and read it with `DUrl["id", int]`.
- `pages/` needs no `__init__.py`, and a module placed beside a page cannot be imported.

## Verify

```bash
uv run python manage.py check
uv run python manage.py routes
```

`check` reports each missing edit by code: `next.apps.E005` for the template backend, `next.assets.E011` for the finder, `next.pages.E009` for the `request` processor. A page that answers 404 with a clean `check` usually means the `include("next.urls")` line is missing.

## Read more

- [Installation](https://next-dj.readthedocs.io/en/stable/content/intro/install.html)
- [Adopt next.dj in an existing project](https://next-dj.readthedocs.io/en/stable/content/howto/adopt-in-an-existing-project.html)
- [Coming from Django](https://next-dj.readthedocs.io/en/stable/content/intro/from-django.html), a table from each Django idiom to its next.dj counterpart
- [Integrate Django admin](https://next-dj.readthedocs.io/en/stable/content/howto/integrate-django-admin.html)
