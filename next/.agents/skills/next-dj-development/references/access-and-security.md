# Access and security

Read this file before you add a page or an action that is not public, load a row by its id, isolate users or tenants, or review a change for security.

next.dj uses the users, permissions, backends and CSRF of Django. What differs is where a rule is written and which requests it covers.

## Contents

- [The model in one example](#the-model-in-one-example)
- [Page rules](#page-rules)
- [What an action answers to](#what-an-action-answers-to)
- [Rows: visible_to and scope](#rows-visible_to-and-scope)
- [Permissions on one row](#permissions-on-one-row)
- [Decisions per request](#decisions-per-request)
- [Login and logout as pages](#login-and-logout-as-pages)
- [Client input that looks trusted](#client-input-that-looks-trusted)
- [CSRF, CSP and output](#csrf-csp-and-output)
- [Gotchas](#gotchas)
- [Review checklist](#review-checklist)
- [Verify](#verify)

## The model in one example

Three questions, each answered in one place: who may open the page, which rows they see, what they may do with a row.

The root page closes the whole tree.

`notes/pages/page.py`:

```python
from notes.models import Note

from next import Depends, context, page

page.login_required(inherit=True)

@context("notes")
def notes(scope=Depends("scope")) -> list[Note]:
    return list(Note.objects.visible_to(scope))
```

A predicate says who may edit a note.

`notes/permissions.py`:

```python
from notes.models import Note

from next.permissions import add_perm

def is_owner(user, note: Note | None) -> bool:
    return note is not None and note.owner_id == user.pk

add_perm("notes.edit_note", is_owner)
```

The edit page applies the predicate to the row of its URL.

`notes/pages/notes/[int:note]/edit/page.py`:

```python
from notes.models import Note

from next import page
from next.deps import DObject
from next.forms import ModelForm

page.permission_required("notes.edit_note", obj=DObject[Note])

class EditNoteForm(ModelForm):
    class Meta:
        model = Note
        fields = ["title", "body"]
        instance_from_url = {"note": "pk"}
```

The rule of the page covers the GET, the POST of `EditNoteForm` and every zone request, so the form repeats nothing.

## Page rules

Call these at the top level of a `page.py`. Without `inherit=True` a call binds its own page only.

| Call | Meaning |
| --- | --- |
| `page.login_required(inherit=True)` | a signed-in user, here and on every page below |
| `page.permission_required("notes.view_note")` | a signed-in user with the permission, a tuple means all of them |
| `page.permission_required("notes.edit_note", obj=DObject[Note])` | the permission on the row of the URL, whose segment is named after the model, `[int:note]` |
| `page.public()` | lifts the login and the permissions the files above require, but no guard step, `inherit=True` for the subtree |

An anonymous visitor is redirected to `LOGIN_URL` with `next`. A signed-in visitor without the permission gets 403.

A new project should close everything and open single pages:

`config/settings.py`:

```python
LOGIN_URL = "/accounts/login/"

NEXT_FRAMEWORK = {
    "LOGIN_REQUIRED": True,
}
```

The key is `False` by default, so a page that declares nothing is open. It covers page trees only. A project with Django views of its own lists `LoginRequiredMiddleware` instead, which has the same effect on pages and closes those views too. The page behind `LOGIN_URL` declares `page.public()`, or it redirects to itself.

A directory that only sets a rule for its subtree, such as a route group `(app)/`, holds a `page.py` with the declaration and no template. It routes no URL.

A `component.py` can call `component.login_required()` or `component.permission_required("notes.edit_note", obj="note")`, where `obj` names a prop or a context value. A refused component renders as an empty string.

## What an action answers to

Every form and `@action` is a public endpoint at `/_next/form/<uid>/`. Hiding its form in a template or fencing the page URL in a proxy does not protect it.

| Declared in | Asked on every POST |
| --- | --- |
| a file inside a page tree | the rule of the page in that directory with everything it inherits, then its own guard |
| `forms.py` or any module outside the trees | its own guard. Without one the answer is 403 and `next.forms.W019` |

A form of a component in the root `_components/` answers to the rule of the root page, on a public page too. On top of either row, the page the POST names as its origin has to admit the visitor. That adds a check and never removes one.

The guard is `login_required = True`, `permission_required = "notes.edit_note"` or `public = True` in `Meta`, or the same keyword of `@action`. `permission_required` includes the login. `public` lets anyone post an action outside the page trees. Inside a tree it lifts the default login of `LOGIN_REQUIRED` for a POST from a public page, and never a rule that a `page.py` declares.

An action does not inherit a check written in `render()`, in the body of an ordinary `@context` callable or in a template, because none of them runs on a POST before the handler.

## Rows: visible_to and scope

`visible_to(scope)` on the default manager is the single answer to which rows a visitor may see. `DObject[Note]`, `obj=DObject[Note]` and `Meta.instance_from_url` all read through it and answer 404 for a hidden row. The named dependency `scope` is what they pass, `request.user` in the shared example.

- For a list, call `Note.objects.visible_to(scope)` yourself, with `scope=Depends("scope")`.
- Return `self.none()` for a scope that is not signed in. A filter by an anonymous user raises `TypeError`.
- For tenants, return the tenant from `scope` and filter by it. Take the tenant from the membership rows of the user or from the host, never from a header the client can set.
- A row created under a parent takes the parent through `DObject`, so a foreign parent id is a 404.

## Permissions on one row

Use a predicate when a user may see rows they may not change. List the backend that answers it:

`config/settings.py`:

```python
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "next.permissions.ObjectPermissionBackend",
]
```

- A predicate takes `()`, `(user)` or `(user, obj)`. `obj` is `None` when the question names no row, so a predicate handles `None` before it reads the row. Without the backend no predicate is ever asked, `next.permissions.E002`.
- `Meta.permission_required` with a registered name is asked about the row the form edits. For a new row, a plain `Form`, a wizard and an `@action` without a form it is asked with `None`, so `is_owner` refuses them all. Use `obj=DObject[Note]` on the page there. On a formset it is asked for every row.
- A template asks the same question and hides what the server would refuse:

```jinja
{% has_perm "notes.edit_note" note %}
  <a href="{% url 'next:page_notes_int_note_edit' note=note.pk %}">Edit</a>
{% else %}
  <p>Read only</p>
{% endhas_perm %}
```

Put `{% has_perm %}` inside a `{% zone %}`, not around it. A zone under a decision answers no partial request, which `next.partial.E011` reports.

## Decisions per request

A predicate sees the user and the row. A rule that needs the request, a flag or a URL kwarg goes into a hook of the form, `check_permissions` before the form is built or `has_object_permission` with `self.instance` loaded. Both are injected. `None` or `True` allows, `False` or `PermissionDenied` is a 403, and a returned response answers the request. For a formset the hooks stand on the row form, and one refused row refuses the whole set. These hooks run on the POST alone, so the visit still needs a page rule.

```python
@classmethod
def check_permissions(cls, request: HttpRequest) -> bool:
    return request.user.is_staff

def has_object_permission(self, request: HttpRequest) -> bool:
    return self.instance.tenant_id == request.tenant.pk
```

A rule for a page and everything posted from it is a guard step, a context callable with `guard=True`. It runs before the page, before each action posted from it and before each zone request:

`notes/pages/drafts/page.py`, beside its `template.djx`:

```python
from django.http import Http404, HttpRequest

from next import context

@context("staff_gate", guard=True, inherit_context=True)
def staff_gate(request: HttpRequest) -> None:
    if not request.user.is_staff:
        raise Http404
```

A guard step refuses by raising `Http404` or `PermissionDenied`, or by returning a response. Any other return value admits the visitor, `False` included, and no check reports it. `inherit_context=True` extends the guard to the pages below and to a modal whose intercept directory lies in that section, whichever file gives the key. For a modal such a guard reads the URL segments that the URL of the section and the URL of the target both start with. A segment that only the section captures answers 500, and so does one name for different segments, `next.pages.E048`. After a form handler the guard is asked again before the modal renders. A segment that only the target captures is missing, `DUrl` gives `None` and the guard still runs, so refuse on `None`. A guard step also runs on a prefetch, so it changes no state.

## Login and logout as pages

The login view of Django works under `accounts/`, and its template gets no layout. A login page inside the page tree uses the same `AuthenticationForm`.

`notes/pages/login/page.py`:

```python
from django.contrib.auth import login
from django.contrib.auth.forms import AuthenticationForm
from django.http import HttpRequest, HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme

from next import action, context, page
from next.urls import page_reverse

page.public()

def safe_target(request: HttpRequest, candidate: str | None) -> str:
    allowed = url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return candidate if candidate and allowed else page_reverse()

@context("next_url")
def next_url(request: HttpRequest) -> str:
    return safe_target(request, request.GET.get("next"))

def login_form(request: HttpRequest) -> tuple[type[AuthenticationForm], dict]:
    return AuthenticationForm, {"request": request}

@action("sign_in", form_class=login_form)
def sign_in(request: HttpRequest, form: AuthenticationForm) -> HttpResponseRedirect:
    login(request, form.get_user())
    return HttpResponseRedirect(safe_target(request, request.POST.get("next")))
```

`notes/pages/login/template.djx`:

```jinja
<h1>Sign in</h1>
{% form "sign_in" %}
  <input type="hidden" name="next" value="{{ next_url }}">
  {{ form.as_div }}
  <button type="submit">Sign in</button>
{% endform %}
```

The target travels as a hidden field, because `request.GET` is empty in the handler. Set `LOGIN_URL = "/login/"`. Logging out changes state, so it is a POST. The button stands in the layout, which several pages render, so the form lives in `forms.py`.

`notes/forms.py`:

```python
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponseRedirect

from next.forms import Form
from next.urls import page_reverse

class SignOutForm(Form):
    class Meta:
        login_required = True

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        logout(request)
        return HttpResponseRedirect(page_reverse("login"))
```

In the layout, `{% if request.user.is_authenticated %}{% form "sign_out_form" %}<button type="submit">Sign out</button>{% endform %}{% endif %}` renders it.

## Client input that looks trusted

- `_next_form_origin`, the hidden field of every `{% form %}`, names the page the form came from. URL kwargs on a POST are read out of it, so the client chooses them. A lookup through `DObject` or `visible_to(scope)` is safe, `Note.objects.get(pk=note)` is not.
- `request.POST` in an `@action` is unvalidated. Use a form, and limit a `ModelChoiceField` to `visible_to(scope)`.
- A `next` parameter goes through `url_has_allowed_host_and_scheme` before a redirect. `redirect_back(request)` already accepts only a path of this site.

## CSRF, CSP and output

- `{% form %}` writes the CSRF field and the origin field, so prefer it to a hand-written `<form>`. Keep `CsrfViewMiddleware`. The dispatcher checks the token without it too, but nothing sets the cookie then, and every POST answers 403.
- A hand-written `<form>` that posts to `{% action_url "name" %}` needs `{% csrf_token %}`, or it answers 403, and a hidden field `_next_form_origin` with the value `{{ request.get_full_path }}`, or it answers 400.
- On a page a CDN may cache, the token is fetched by the client runtime, so its forms need JavaScript, see [Cache pages on a CDN](https://next-dj.readthedocs.io/en/stable/content/howto/cache-pages-on-a-cdn.html).
- With a CSP middleware installed, every tag next.dj writes carries the nonce. Inline scripts of your own need it too, see [assets-and-javascript.md](assets-and-javascript.md).
- `serialize=True` on a `@context` callable writes its value into the page for scripts, so never set it on a secret.
- Nothing throttles actions. A login or a contact form needs a limit, see the rate limiting guide below.

## Gotchas

- `page.login_required()` without `inherit=True` leaves every page below open. No check reports such a page, and `next.forms.W018` reports only the actions declared there.
- Access is inherited by directory. The page tree of another app inherits nothing from this one, and nothing from the `page.py` of a shared layout root, although the layout wraps its pages. Declare the rule at the root of each tree, or set `LOGIN_REQUIRED`.
- `page.public()` beside a requirement in the same file opens nothing, `next.pages.E040`.
- A refusal inside `render()` guards the visit alone, and an action of the page still runs, `next.pages.E060`. Use a guard step or a page rule.
- A hidden row on the origin page answers the POST with 400, and one the form itself loads answers 404. Both mean the row stayed closed.
- An action posted from a page outside its own directory answers 403 when its page runs a guard step or has a context callable with a `DObject` parameter.
- With two authentication backends, `login(request, user)` for a user that did not come from `authenticate()` needs `backend="django.contrib.auth.backends.ModelBackend"`.
- A superuser passes every permission. Test a refusal with an ordinary user.

## Review checklist

- [ ] `manage.py permissions` shows the intended rule for each new page and action, and `-` only where a guard step closes the page.
- [ ] Each section root declares its rule with `inherit=True`, or `LOGIN_REQUIRED` is on.
- [ ] Each action outside a page tree states its access.
- [ ] Each guard step refuses by raising or by returning a response.
- [ ] Each lookup by a client value goes through `DObject`, `instance_from_url` or `visible_to(scope)`.
- [ ] A user who may read a row but not change it is stopped by a permission, not only by a hidden button.
- [ ] No access check lives in `render()`, in a template or in JavaScript alone.
- [ ] `Meta.fields` names no owner, tenant or status field the visitor may not set.
- [ ] A test covers the anonymous visitor and a second user for each new action.

## Verify

```bash
uv run python manage.py check
uv run python manage.py permissions
uv run python manage.py permissions /notes/1/edit/
```

`permissions` prints the rule and the file it comes from. It does not show guard steps, so a page that only a guard step closes is listed as open. `-` in the access column means that nothing is declared: a page or an action of a page tree is open to everyone, and an action of `forms.py` answers 403. `?` stands beside a Django view outside the page trees whose access the command cannot tell, because `login_required` of Django leaves no mark on a view, so read that view yourself.

```python
from notes.models import Note

def test_note_is_closed_to_others(next_client, django_user_model) -> None:
    owner = django_user_model.objects.create_user("owner")
    note = Note.objects.create(owner=owner, title="Mine")
    origin = f"/notes/{note.pk}/edit/"
    anonymous = next_client.post_action("edit_note_form", {"title": "x"}, origin=origin)
    assert anonymous["Location"].startswith("/accounts/login/")
    next_client.force_login(django_user_model.objects.create_user("stranger"))
    assert next_client.get(origin).status_code == 404
    assert next_client.post_action("edit_note_form", {"title": "x"}, origin=origin).status_code == 400
    note.refresh_from_db()
    assert note.title == "Mine"
```

## Read more

- [Access of a page tree](https://next-dj.readthedocs.io/en/stable/content/topics/access.html)
- [Object permissions](https://next-dj.readthedocs.io/en/stable/content/topics/permissions.html)
- [Action security](https://next-dj.readthedocs.io/en/stable/content/security/actions.html)
- [Scope requests per tenant](https://next-dj.readthedocs.io/en/stable/content/howto/scope-requests-per-tenant.html)
- [Rate-limit form actions](https://next-dj.readthedocs.io/en/stable/content/howto/rate-limit-form-actions.html)
- [Integrate django-allauth](https://next-dj.readthedocs.io/en/stable/content/howto/integrate-django-allauth-forms.html), sign-up and password reset
