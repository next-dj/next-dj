# Audit-trail forms

A three-step access-request workflow audited by **two parallel audit channels**: a custom `FormActionBackend` that writes synchronously inside `dispatch`, and signal receivers reacting to `action_dispatched`, `form_validation_failed`, `action_refused`, and `form_access_denied`, which alone tell a validation failure from a refusal. The admin page interleaves rows from both channels so you can compare them side by side.

The example focuses on the form-action subsystem of next-dj: a custom backend wired through `NEXT_FRAMEWORK["FORM_ACTION_BACKENDS"]`, a declarative `FormWizard` that routes all three steps from one class, three composite components (`progress_bar` and `step_section` inside the form, `audit_row` shared between the admin and per-request audit pages), an audit log paged by a keyset cursor through `KeysetPager` and `{% more %}`, step drafts held in a cache alias of their own through `FORM_WIZARD_BACKEND` and filed passes in another through `FORM_RUN_BACKEND`, a `request_id` correlation column on `AuditEntry`, and full coverage of the `next.testing` `SignalRecorder` API.

## What you will see

| URL | Description |
| --- | --- |
| `/` | Landing page. "Start a new request" opens the wizard in a modal layer and refreshes the recent-requests list when it closes. Each recent request opens its audit trail as a modal peek over the landing, with the honest `/request/<id>/audit/` URL in the address bar. A peek that waits for the filing closes itself once it lands and refreshes the list (section 12). |
| `/request/identity/` | Step 1: full name, email, team. Saved sections show "✓ saved" pills. |
| `/request/scope/` | Step 2: project slug, free-form reason, and a choice of how many days the access lasts. |
| `/request/approval/` | Step 3: confirmation summary and the approver's email. A requester named as their own approver gets this step back with the error (section 4a). |
| `/request/<id>/audit/` | Per-request audit trail, opened on submit with a "✅ Submitted" banner. Once the filing is recorded, "View the receipt" opens the receipt as a modal. |
| `/request/<id>/receipt/` | The receipt of a filed request, a page whose body comes from `render()`. `?format=txt` downloads it as plain text. The page only reads, the `receipt_issued` row is written with the filing (section 13). |
| `/admin/audit/` | Global audit log, newest first. The table pages by cursor: it grows as you scroll, drops old batches from the top, and a reload restores the window the address names. The per-channel totals load once they scroll into view, behind a skeleton. Filter by `kind` via `?kind=…` (`refused` and `access_denied` included). Backend rows linked to a request open a summary of that request as a modal over the log. |
| `/admin/channels/` | Channel balance: the share of the log each audit channel wrote, one bar per channel. The counts load on a request of their own once the page has painted, and a small co-located script draws the bars (section 14). |

The user flow:

```
/  →  /request/identity/  →  /request/scope/  →  /request/approval/  →  submit
                                                                          ↓
                                                  /request/<new id>/audit/?just=1
```

With the client runtime loaded, the same three steps run inside a modal layer over the landing page, and the final step closes the modal and refreshes the recent-requests list in place. Both paths are described in [the modal-wizard walkthrough](#10-the-flagship-a-modal-wizard-that-refreshes-a-list) below, and both are exercised by the test suite.

## How to run

```bash
cd examples/audit-forms
npm ci && npm run build                # the Tailwind stylesheet, once
uv run python manage.py migrate        # schema only
uv run python manage.py seed_demo      # eight requests and their audit log
uv run python manage.py runserver      # http://127.0.0.1:8000/
uv run pytest
```

`seed_demo` fills an empty audit log from [`access/demo.py`](access/demo.py). Eight requesters walk the wizard a minute apart, every third one fails validation once, every fourth one is denied once and every fifth one is refused once, which leaves a few dozen rows across both channels, enough to page through, and the command reports how many it wrote. The rows one POST leaves share a stamp. Migrations carry schema only, and the command adds nothing to a log that already has rows.

Unlike the other examples, this one does not load Tailwind from the Play CDN. The strict policy of section 14 would refuse the `<style>` the CDN writes, so `npm run build` compiles the stylesheet ahead of time into `access/static/access/dist/tailwind.css`, which is gitignored, and `make build-examples` runs the same build. The pages still render without it, unstyled, and the test suite needs it only for the browser tests. The wizard threads step data across requests through `FORM_WIZARD_BACKEND`, configured in [`config/settings.py`](config/settings.py) as `CacheFormWizardBackend` over a dedicated cache alias (section 7). Keep `SessionMiddleware` in `MIDDLEWARE`, since the draft bucket is keyed by session key.

## Walking the code

### 1. Two audit channels for the same event

`AuditEntry.source` distinguishes them.

- `source="backend"`: written by `AuditedFormActionBackend.dispatch` in [`access/backends.py`](access/backends.py). It runs synchronously inside the dispatch path so it has direct access to `request.POST` and the resolved `HttpResponse`. It writes two rows per POST: `request_started` (with the captured POST payload) and `dispatched` (with `response_status` and the redirect target). Any other method passes straight through and writes nothing. The action URL is printed in the `action` of every form and answers a `GET` with `405` before any CSRF check, so a backend that logged every dispatch would let an anonymous loop of reads flood the log.
- `source="service"`: the one `receipt_issued` row `services.create_access_request` writes in the transaction that files the request (section 13).
- `source="signal"`: written by the receivers in [`access/signals.py`](access/signals.py). They subscribe to `next.forms.signals.action_dispatched`, `form_validation_failed`, `action_refused`, and `form_access_denied`, using only the kwargs the framework ships in those signals. They never see the raw request, which is the whole point: the signal channel is decoupled from the backend class. Each receiver is a plain Django `@receiver` that hands the write to `transaction.on_commit`, so its row lands when the transaction open at that moment commits, and at once when none is open. A POST action runs inside a transaction by default, and `action_dispatched` is sent once it commits. `action_refused` and `form_access_denied` are sent after the rollback, when no transaction is open, so their rows land at once. The framework imports `signals.py` at startup, so `AccessConfig` has no `ready()` at all.

The two channels intentionally overlap on `kind="dispatched"` so the admin page can show them side by side. Pick whichever fits your project, or run both, like this example does.

The integration suite runs under `django_db(transaction=True)`, so every request commits as it does under `runserver` and the signal rows land where the assertions look for them. `TestSignalChannelWaitsForTheCommit` in the unit suite pins both sides of `on_commit`: inside a transaction the row waits for the commit, and a transaction that rolls back leaves no row at all.

> **PII caveat.** `_safe_form_payload` records `next.forms.posted_fields(request)`, which leaves out `csrfmiddlewaretoken` and every `_next_` field, and drops the `policy_acknowledged` gate field too. It stores every other value verbatim, including emails and free-text reasons. If you adopt this pattern in production, drop every password, secret, or personal-data field your forms collect, or hash sensitive values before persisting. Multi-value fields (checkbox groups, multi-selects) keep every value, since each name maps to a tuple.

### 2. Wiring a custom backend through settings

```python
# config/settings.py
NEXT_FRAMEWORK = {
    ...
    "FORM_ACTION_BACKENDS": [
        {"BACKEND": "access.backends.AuditedFormActionBackend"},
    ],
}
```

The framework loads each entry lazily on first access: `FormActionManager` hands the list to the shared `load_backends` helper, which imports every `BACKEND` dotted path, checks it against `FormActionBackend`, and calls it with the whole entry. `AuditedFormActionBackend` subclasses `RegistryFormActionBackend`, so all `@action` registrations are still honoured. The override only wraps `dispatch` to add the audit rows.

```python
# access/backends.py
class AuditedFormActionBackend(RegistryFormActionBackend):
    def dispatch(self, request, uid):
        if request.method != "POST":
            return super().dispatch(request, uid)
        AuditEntry.objects.create(...)  # request_started
        response = super().dispatch(request, uid)
        AuditEntry.objects.create(...)  # dispatched
        return response
```

If the dotted path fails to import, the `next.forms.E015` system check fires at `manage.py check`. If the resolved class is not a `FormActionBackend`, `next.forms.E003` does. Both live in [`next/forms/checks/config.py`](../../next/forms/checks/config.py), alongside `next.forms.E028` for a `FORM_ACTION_BACKENDS` that is not a list or a tuple.

### 3. One declarative `FormWizard` for three steps

```python
# access/pages/request/[step]/page.py
class AccessRequestWizard(next.forms.FormWizard):
    class Meta:
        steps = [
            ("identity", IdentityStep),
            ("scope", ScopeStep),
            ("approval", ApprovalStep),
        ]
        url_param = "step"
```

The class declares itself as one action through `__init_subclass__`, so the auto-name `access_request_wizard` resolves with `resolve_action_url("access_request_wizard")`. A namespaced name does not, as `tests/test_integration.py::TestNamespacedAction` shows. Adding a step is one edit to `Meta.steps`. The `done` hook that runs on the final step is shown in full in section 10.

### 3a. A dynamic permission gate on the wizard

```python
# access/pages/request/[step]/page.py
class AccessRequestWizard(next.forms.FormWizard):
    @classmethod
    def check_permissions(cls, request):
        if partial_intent(request).validate_fields:
            return True
        return AcknowledgedStep.is_acknowledged(request)
```

`check_permissions` is a DI-resolved classmethod the framework runs on **every step POST, before the step form binds**. It declares only what it reads, here the `request` and its POST data. Return `None` or `True` to allow, `False` or `raise PermissionDenied` to deny with a 403, or return an `HttpResponse` to answer in place of the step. A redirect returned there reaches the runtime as a `visit` operation marked `refused`, stays a redirect without the runtime, and any other response goes out as it is. A denied step writes no draft, so the wizard storage stays untouched.

The gate is the retention-policy acknowledgement. Every step form inherits it from `AcknowledgedStep` in [`access/forms.py`](access/forms.py), a `BooleanField(required=False, initial=True)` drawn by `ComponentCheckboxInput("switch")`, which the step template renders as `{{ form.policy_acknowledged }}` inside the `data-policy-notice` block. A normal submission therefore carries the field and passes, while a replayed action URL that never rendered the form omits it and is denied. Making it a real field rather than raw markup is what keeps the tick honest: every zone morph, an invalid step submit and a blur probe alike, re-renders the bound form inside the `access-wizard` zone, so the box comes back exactly as the visitor left it instead of a hardcoded tick. The field verdict also rides in the envelope's `form` meta, so the client has the errors without parsing the markup. The field is a control field, not user data, so `_safe_form_payload` in `access/backends.py` leaves it out of the captured payload and `done` drops it before the model create. It is also not owned by any step section, so `step_section` filters it out of the fields it renders per step. That denial is exactly the kind of event an audit example should capture.

One kind of POST passes ahead of the gate. A blur-validation probe (`validate="blur"` on the `{% form %}` tag, section 10) asks only whether one named field is well formed and saves no step data, so the hook returns early when `partial_intent(request).validate_fields` is set. Denying it would break inline validation on the very first field, long before the user has scrolled to the acknowledgement.

The portal has no accounts, so the wizard page declares `page.public()`, which says anyone may post the steps on purpose and leaves the acknowledgement as the rule on every step. `manage.py check` reports `next.forms.W018` for an action nothing guards only in a project that declares access, and the declaration itself is that guard.

The framework fires `next.forms.signals.form_access_denied` when the page rule, a dynamic hook, a registered permission or the body of the action denies, never on the static `ActionGuard` path. The sender is `FormActionDispatch` and the kwargs are `action_name`, `uid`, `request`, `layer` (`"page"` for the rule or a guard step of the page, `"view"` for `check_permissions`, `"object"` for `has_object_permission` or a registered permission on the bound form, `"handler"` for a `PermissionDenied` raised in `done` or a handler), and `reason` (`"denied"` when the page refused or a hook returned `False`, `"raised"` on `PermissionDenied`, `"response"` on an `HttpResponse` short-circuit). The receiver in [`access/signals.py`](access/signals.py) records one signal-sourced `AuditEntry` per denial with `kind="access_denied"`, storing `layer` and `reason` in the dedicated `access_layer` / `access_reason` columns:

```python
# access/signals.py
@receiver(form_access_denied)
def _on_form_access_denied(action_name, layer, reason, **kwargs):
    transaction.on_commit(
        partial(
            AuditEntry.objects.create,
            action_name=action_name,
            kind=AuditEntry.KIND_ACCESS_DENIED,
            source=AuditEntry.SOURCE_SIGNAL,
            access_layer=layer,
            access_reason=reason,
        )
    )
```

Because the denied step writes no draft and no `dispatched` row, this `access_denied` row is the only trace that records _why_ the request was refused. The dispatcher runs the declared `check_permissions` before it opens the transaction of the action, so a refused request opens none and the `on_commit` hook of the denial receiver runs at once. The wizard therefore keeps the default atomicity, `done` runs in a transaction like any POST action, and `TestAccessDenied` pins the denial row under it. The backend channel still leaves a `request_started` row (with no `reason`) before `super().dispatch` reaches the denying hook, which is the whole point of the signal channel. Filter the admin log to the denial with `/admin/audit/?kind=access_denied`.

### 3b. A deliberately shared field, acknowledged on the wizard

The acknowledgement lives on all three steps on purpose, and the framework warns about exactly that shape. `next.forms.W017` fires when two static `Meta.steps` declare the same field name, because the merged mapping `get_all_cleaned_data()` returns keeps only the value from the last step that declared it, so the earlier steps' answers are gone.

Nothing in this example reads the acknowledgement out of that merged mapping, so the collapse costs nothing. `check_permissions` reads the tick per step straight from the POST being dispatched (`AcknowledgedStep.is_acknowledged(request)`, which asks the field's own widget, a Django `CheckboxInput` underneath, so the gate cannot disagree with the bound form), and that is the per-step read `get_cleaned_data_for_step()` exists to give, one step earlier in the request. `done` drops the key before `create_access_request`, and `step_section` filters it out of the fields each section renders, so the merged value is never user data anyone consumes. A real per-step answer, a value each step must keep, would call for `wizard.get_cleaned_data_for_step("identity")` instead.

Because the warning describes the shape correctly and the shape is intended, the wizard says so itself:

```python
# access/pages/request/[step]/page.py
class AccessRequestWizard(FormWizard):
    class Meta:
        steps = [
            ("identity", IdentityStep),
            ("scope", ScopeStep),
            ("approval", ApprovalStep),
        ]
        url_param = "step"
        shared_fields = POLICY_FIELD
        push_steps = True
```

`Meta.shared_fields` names the field, or a list of fields, the steps of this wizard repeat on purpose, and `next.forms.W017` passes those fields for this wizard alone. The acknowledgement sits beside the steps it describes, and a second wizard of the project that repeats a field by mistake still gets the warning. `SILENCED_SYSTEM_CHECKS` would have switched the message off for every wizard at once, so the settings carry no such entry and `manage.py check` reports nothing silenced.

### 4. Three ordinary forms, one per step

Each step is a bare `django.forms.ModelForm` (or `Form`). The wizard owns dispatching, so step forms never register as standalone actions and need none of the `next.forms` base classes (a step that does subclass `next.forms` and ends up registered trips the `next.forms.W005` check):

- `IdentityStep`: a `ModelForm` on `["full_name", "email", "team"]`.
- `ScopeStep`: a `ModelForm` on `["project_slug", "reason", "expires_in_days"]`.
- `ApprovalStep`: a `ModelForm` on `["approver_email"]`, rendered under the summary of the two earlier steps.

`expires_in_days` is a plain `PositiveSmallIntegerField` on the model, and `ScopeStep` narrows it to a few usual lengths:

```python
# access/forms.py
EXPIRY_CHOICES = ((7, "7 days"), (14, "14 days"), (30, "30 days"), (90, "90 days"))


# access/pages/request/[step]/page.py
class ScopeStep(AcknowledgedStep, django_forms.ModelForm):
    expires_in_days = django_forms.TypedChoiceField(
        choices=EXPIRY_CHOICES, coerce=int, widget=ComponentRadioSelect("segmented")
    )

    class Meta:
        model = AccessRequest
        fields = ["project_slug", "reason", "expires_in_days"]
        widgets = {
            "project_slug": ComponentWidget("input"),
            "reason": ComponentWidget("textarea", rows=4),
        }
```

The choices sit on the form field, so one list draws the buttons and validates the answer: a hand-made POST with 45 days fails the step. `coerce=int` hands `done` the number the model field stores. Choices given to the widget alone, through its `choices=`, would draw the same buttons and let the 45 through.

The wizard binds the current step's form to the POST and validates only that step's fields. On a non-final step it stores the posted data through the wizard backend and 302-redirects to the next step's URL, computed by swapping the `[step]` segment of the origin path. The final step is never stored. Its validated form stays in the request, and the wizard calls `done(request, cleaned_data)` with the merged dict of every step, so one `create_access_request` call in [`access/services.py`](access/services.py) builds the row once, past the acknowledgement control field every step carries. No per-step `.save()`, no hidden id fields, no hand-written routing.

### 4a. A filing the service refuses

`create_access_request` refuses a request whose approver is the requester. The two addresses come from two steps, so no step form sees both, and the service that files the request owns the rule. It raises Django's own `ValidationError` before it writes anything:

```python
# access/services.py
if approver_email.casefold() == email.casefold():
    raise ValidationError({"approver_email": SELF_APPROVAL})
```

`done` calls the service without a `try`. The dispatcher reads a `ValidationError` from the body of `done` as a refusal. The action transaction rolls back, the message lands on the `approver_email` field of the posted approval form, and the approval step re-renders with the typed address, answering `200` with `X-Next-Form: invalid`. No toast and no success message go out. `action_refused` fires once with the `ValidationError` as `error` and `approval` as `step`, while `form_validation_failed`, which reports invalid input alone, and `action_dispatched` stay silent. The receiver writes a row of the `refused` kind with the step and the field names of the error. Inside the modal the refusal morphs the `access-wizard` zone like any invalid step, and the dialog stays open.

The identity and scope drafts survive the refusal, since only the final step was refused and it was never stored. Correcting the approver and submitting the last step again reaches `done` once more and files the request. `TestSelfApprovalRefusal` pins the re-render, the kept drafts, the corrected resubmission and the partial envelope, and the browser suite walks the same flow inside the modal.

### 4b. A page that another tab left behind

The last step shows a summary of the answers, and two tabs share one draft. A page therefore posts what it showed. When another tab changed an earlier answer, the submission files nothing and the step comes back with what was typed, the current answers and a non-field error that says why. The next press sends the answers the page shows now. The step template prints `form.non_field_errors` through the shared `alert` component, since a template that prints field errors alone would hide the reason.

The last step sent twice files one request, and the second press gets the answer of the first. When the earlier answers are gone, because the request is already filed with another approver or the draft left the cache, the current step has nothing to show. The visitor is sent to the first step with a message of `django.contrib.messages`. The page draws it through the shared `flash_messages` component, and a submission the runtime sent reads it as a toast.

Both outcomes reach `action_refused`, and the error carries a `code`: `changed`, `finished`, `expired`, `running` for a second press while `done` still runs, or `unsaved` for a step whose draft could not be saved. The receiver keeps it in the `payload` of the `refused` row, and the log shows it in the summary column. `TestOutdatedPage` walks each case, and [`tests/e2e/test_tabs.py`](tests/e2e/test_tabs.py) changes an answer in a second tab of one browser.

### 5. Composite components, one job each

The example ships five composite components, each pairing one `.djx` with a `component.py` that contributes only context:

- **`progress_bar/`: synthesised state from wizard truth.** Lives at `pages/request/[step]/_components/progress_bar/`. Its `@component.context` functions take the `wizard` instance (pushed into the template context by the `{% form %}` tag) and read `current_step()`, `step_names()`, and `completed_steps()`. A step is `current` when it is the active step, `saved` when it has stored data, otherwise `pending`. No page-level step context is needed, because all step knowledge lives in the wizard.

- **`step_section/`: one context callable driving a loop in the template.** Lives next to `progress_bar`. Its `sections` context takes `form` and `wizard` via DI and returns one dict per step: the state (`active`, `errors`, `saved`, `pending`), the border classes, the badge props, the bound fields to render, and the stored values to list. The `.djx` walks that list and owns every tag, so the shared `badge` component draws the pill and `|truncatechars` shortens a long saved value. Each bound field goes through the shared `field` component with `use_fieldset=field.use_fieldset`, so a text input gets a `<label>` and the radio group of the expiry a `<fieldset>` named by its `<legend>`. Field labels are read off the step form classes rather than restated, and the page template calls `{% component "step_section" %}` once for all three steps.

- **`audit_row/`: `@component.context` deriving display data.** Lives at `pages/_components/audit_row/` (one scope above the admin and per-request pages so both can use it). Takes an `AuditEntry` from the parent loop and exposes `kind_class`, `source_class`, `summary`, `payload_keys`, `request_link`, and `data_attrs`. The template stays markup-only, and its `<tr>` carries `data-next-key`, the key a batch appended to the log is deduplicated by. The admin log passes `peek="audit-log-peek"`, which turns the request link into a modal opener (section 12), and the per-request trail passes nothing, since every row there links to the page already open.

- **`audit_totals/`: a component that loads when seen.** Lives at `pages/_components/audit_totals/`. Its `component.py` calls `component.defer("visible", props=("kind",), snapshot=False)` and counts the rows of each channel in `@component.context("totals")`, so it renders on its own request from the `kind` prop alone. `loading.djx` holds the skeleton blocks of the first paint and `error.djx` the message and the retry shown if the request for the counts fails (section 8).

- **`channel_balance/`: a component that loads after the paint and a script that draws it.** Lives at `pages/admin/channels/_components/channel_balance/`, the one page that uses it. Its `component.py` calls `component.defer("load")` and turns the two counts of `audit_totals` into a share per channel. `component.djx` writes each share into a `data-share` attribute and `component.js` sets the bar's width from it (section 14).

### 6. Per-request audit trail (`AuditEntry.request` FK)

The audit log can be read globally at `/admin/audit/` or per-request at `/request/<id>/audit/`. The router walks the file tree and emits both patterns from one app. `pages/request/[step]/page.py` becomes `request/<str:step>/`, and `pages/request/[int:access_request]/audit/page.py` becomes `request/<int:access_request>/audit/`. Django's URL resolver picks the int variant first, so `/request/5/audit/` reaches the per-request page even though `5` would also be a valid `<str:step>`.

The page loads the request as `DObject[AccessRequest]` from `next.deps`. The parameter is named after the `[int:access_request]` segment, so it reads the pk out of that URL kwarg and loads the row through `AccessRequest.objects.visible_to(scope)`, and a pk the query does not return answers `404`. `scope` is the named dependency [`access/deps.py`](access/deps.py) registers, the visitor in `request.user`. The portal has no accounts, so `visible_to` in [`access/models.py`](access/models.py) returns every request, and it is the one method a deployment narrows to the requester and the reviewers. The landing's `recent_requests` context reads through it too, taking the visitor as `Depends("scope")`. The `access_request` and `entries` contexts and the `audit_meta` callable of section 11 all declare the same parameter, and `entries` reads the trail off `access_request.audit_entries`. The segment is not `[int:request]` because the resolver reserves `request` for the `HttpRequest` itself.

The correlation column on `AuditEntry.request` is populated on two rows: the `receipt_issued` row the service writes with the request, and the backend's **dispatched** row of the final step. The wizard's `done` calls `note_filing(request, access_request, pass_id=self.pass_id)` right after `create_access_request(...)`, which sets `filed_request_id` and `filed_pass_id` on the request through the typed `FilingRequest`, and `AuditedFormActionBackend.dispatch` reads both attributes after `super()` returns. The value lives exactly as long as the request object, so nothing can leak it into a later dispatch the way a session key left behind by a failed response would. The backend reads the wizard step the same way, from the public `next.forms.form_origin(request).url_kwargs`, the origin match the dispatcher already resolved and memoised on the request. Signal-channel rows stay unlinked by design, because the signal channel sees only the kwargs the signal ships, and `AccessRequest.id` is not among them.

`self.pass_id` names the pass through the wizard the request was filed from. It stays the same when a refused last step is sent again and changes with the next pass, and `done` completes once under it. Two requests with the same answers therefore show two passes in the log when somebody filled the wizard in twice. The row keeps the id in its `payload`, and the summary column prints the first characters. A second press that gets the first answer runs no `done`, so its `dispatched` row names neither a request nor a pass.

### 7. Wizard backend, not hidden form fields

Each step posts only its visible fields plus the framework's hidden `_next_form_origin` (emitted by the `{% form %}` tag). The dispatcher resolves that origin URL against the URLconf to recover the typed `step` kwarg, and `_origin_step` in the audit backend does the same for the audit rows. The posted data of every step but the last goes to the configured `FORM_WIZARD_BACKEND`. The framework default is the session-backed `SessionFormWizardBackend`, and this example points the setting elsewhere:

```python
# config/settings.py
"FORM_WIZARD_BACKEND": {
    "BACKEND": "next.forms.CacheFormWizardBackend",
    "OPTIONS": {"CACHE_ALIAS": "wizards", "TIMEOUT": 1800},
},
```

Two options earn the swap for a flow that carries names, emails, and free-text reasons. `CACHE_ALIAS` sends drafts to `CACHES["wizards"]`, a store of their own rather than the application cache, so clearing one does not clear the other. `TIMEOUT` gives every draft a half-hour lifetime that a session cookie would not enforce on its own. The drafts of a visitor sit in one table under a key that holds a digest of the session key, capped by `MAX_DRAFTS` and keyed inside by storage id, so `SessionMiddleware` still names the bucket even though nothing is stored in the session itself.

The effect on the page is the same either way: on `GET` of step 2 the team summary already reads "Computing", which is what `tests/test_integration.py::TestSessionResume` asserts. `TestCacheBackedDrafts` adds the storage half. The bucket is stored in the `wizards` alias, stays out of `default`, and is emptied once `done` runs.

A filed pass is remembered in a third store. The framework claims a pass before `done` runs and keeps the answer, which is how the second press of section 4b gets the redirect of the first:

```python
# config/settings.py
"FORM_RUN_BACKEND": {
    "BACKEND": "next.forms.CacheFormRunBackend",
    "OPTIONS": {"CACHE_ALIAS": "runs"},
},
```

The backend is the default one and only its cache differs. In the application cache a `cache.clear()` would forget which passes are filed, and `LocMemCache` drops entries past 300, so `CACHES["runs"]` stands apart with a `MAX_ENTRIES` of its own. The options left out keep their defaults. `TestOutdatedPage` clears the application cache between two presses and still finds one request.

### 8. The audit log: a GET filter, a list that pages by cursor, totals that load when seen

`/admin/audit/?kind=validation_failed` narrows the log to one kind through a plain GET form. The `@context("active_kind")` function reads `request.GET` and the template uses it to mark the matching `<option>` as `selected`. The form carries `data-next-target="audit-rows,audit-rows-more,audit-rows-less,audit-totals"` and `data-next-trigger="change"`, so picking a kind fires one zone GET for the rows, both sentinels and the totals instead of a full page reload, and the runtime syncs `?kind=` into the address bar with `replaceState`. The form submits its own field alone, so a new kind drops the cursor of the old window and the list starts again from the newest row. Without the runtime a `<noscript>` button submits the same form as a plain GET.

The rows page by keyset. [`access/pages/admin/audit/page.py`](access/pages/admin/audit/page.py) declares one stateless pager at module level and binds it to the request in the callable that reads the rows:

```python
log = KeysetPager(("-created_at", "-pk"), per_page=20)


@context("entries")
def entries(active_kind: str, page: Annotated[Paging, log]) -> Window[AuditEntry]:
    return page.paginate(audit_entries(kind=active_kind))
```

`audit_entries` in [`access/services.py`](access/services.py) returns the lazy queryset `AuditEntry.objects.of_kind(kind)`, because a page tree reads rows only through `visible_to(...)` or a function of `services.py`. `page.paginate` orders it, reads one batch past the position `?cursor=` names and returns a `Window`, the rows with the tokens of the batches around them. The template loops over the window inside a table zone and hands the same object to two `{% more %}` tags:

```django
{% more zone="audit-rows" previous=entries %}Show newer rows{% endmore %}

<table>
  <thead>…</thead>
  {% zone "audit-rows" tag="tbody" %}
    {% for entry in entries %}
      {% component "audit_row" peek="audit-log-peek" %}
    {% endfor %}
  {% endzone %}
</table>

{% more zone="audit-rows" next=entries prune=60 url="replace" %}
  Show older rows
{% empty %}
  End of the log.
{% endmore %}
```

`next=` renders the link that fetches the following batch when it scrolls into view, and the batch lands as `<tr>` rows appended to the `<tbody>`. `url="replace"` writes `?cursor=<token>&_restore=cursor` into the address after each batch. `prune=60` drops whole batches from the top once the table holds more than 60 rows, keeps the scroll position, and shows the `previous=` link, which sits hidden on the first window until then. A reload of the written address renders the batch the cursor names under the batches before it, up to the `max_restore=3` the pager in [`access/pages/admin/audit/page.py`](access/pages/admin/audit/page.py) takes, so a restore brings back the three batches the prune keeps and no more. A cursor the pager cannot read, cut short or edited by hand, answers with the first window rather than an error.

#### Why an append-only log pages by cursor

A log grows at its newest end, which is exactly where page numbers break. `?page=3` means "skip 40 rows", so every row written while a reader scrolls shifts the pages under them and the next batch repeats rows already shown, and the database still walks the skipped rows on every request. A cursor names a row instead, the `(created_at, pk)` of the last one shown. The next batch is the rows strictly older than it however many arrived on top, and the query is a seek, `WHERE created_at < :stamp OR (created_at = :stamp AND id < :pk)` in the order of the log with `LIMIT 21`, one row past the batch to learn whether another follows. It costs the same on the first batch and on the thousandth.

The ordering ends in `pk` because `created_at` alone is not unique. Both channels can stamp the rows of one POST in the same instant, and `KeysetPager` refuses an ordering whose last column is not unique, since rows tied across a batch boundary would be skipped or repeated. The index `audit_newest_idx` over `(-created_at, -id)` in [`access/models.py`](access/models.py) serves that order, added by the schema-only migration [`0004_audit_newest_index`](access/migrations/0004_audit_newest_index.py). The kind filter rides the same index, the database walks it in order and skips the other kinds, which a handful of kinds keeps cheap. The pager counts nothing either, `count=` stays off, because a total over a log is a scan that grows with it.

#### Totals that load when seen

The two counts above the table are the one part of the page that still reads the whole log. `audit_totals` in [`access/services.py`](access/services.py) takes both in one `aggregate` with a filtered `Count` per channel, so the cost is one pass over the rows of the kind, and the boundary is about not paying for that pass while the totals are off screen, not about the number of queries. The counts therefore left the page context for a component that loads later. [`access/pages/_components/audit_totals/`](access/pages/_components/audit_totals/) declares the delivery and the one prop the later request renders from:

```python
component.defer("visible", props=("kind",), snapshot=False)


@component.context("totals")
def totals(kind: str) -> dict[str, int]:
    return audit_totals(kind=kind)
```

On the full page render the call `{% component "audit_totals" kind=active_kind %}` renders only the `loading.djx` beside the component, two pulsing placeholder blocks, and no count runs. When the wrapper scrolls into view the browser fetches the component on its own request, which renders `component.djx`, two `stat_card` tiles, from the `kind` it was given. A batch the sentinel fetches therefore costs one bounded query and never a count, and a visitor restored deep into the log does not pay for totals that are off screen. The call sits in `{% zone "audit-totals" %}` because the zone is what the filter form addresses and a zone always renders inline. A filter change morphs the zone, which puts the skeleton back with the new `kind`, and the totals fetch themselves again. The totals arrive on a request of their own, which can fail where the page did not, with a locked SQLite database for instance, so an `error.djx` stands in for the totals alone and offers a `data-next-retry` button that fetches them again, and without the runtime a `<noscript>` link under the skeleton reloads the page with the totals rendered inline.

Counts should be current after Back, so the declaration also passes `snapshot=False`. The server writes `data-next-snapshot="off"` on the wrapper, and when Back restores the log from the router snapshot the totals that were ready fetch themselves again with the token they hold, so the fresh counts morph over the restored copy while the rest of the page comes back with no request. [`tests/e2e/test_totals.py`](tests/e2e/test_totals.py) leaves the log for Home, writes one more row, goes Back, and finds the new count after one boundary request and no page load.

`TestAuditLogWindows` in the integration suite follows the tokens the way the runtime does: the first window, every next token down to the end of the log, a previous token, a restore, five malformed cursors, and the one bounded query a batch costs. [`tests/e2e/test_log.py`](tests/e2e/test_log.py) drives the scroll, the prune and the reload in a browser.

### 9. Comparing the two audit channels

|  | Backend channel | Signal channel |
| --- | --- | --- |
| Where written | inside `AuditedFormActionBackend.dispatch` | `@receiver(action_dispatched / form_validation_failed / action_refused / form_access_denied)` with `transaction.on_commit` |
| When written | at once, before and after the transaction of the action, so its rollback never takes a row back | when the open transaction commits, and at once when none is open, as for `action_refused` and `form_access_denied`, which follow the rollback |
| Sees raw POST? | yes | no, only the signal kwargs |
| Sees response status? | yes | yes (via signal kwarg) |
| Records permission denials? | partially, a denial raises before the `dispatched` row, leaving only the `request_started` row with no reason | yes, `form_access_denied` carries `layer` and `reason` |
| Records refusals? | no, a refusal reads as a `dispatched` row with status `200` or `302` | yes, `action_refused` carries the `error` and the `step` |
| Correlated to `AccessRequest`? | yes (last step only) | no |
| Coupled to backend class? | yes, only fires when this backend dispatches | no, fires whatever backend is configured |
| When to pick | compliance, full request payloads, rows that survive a rollback | metrics, side effects on action lifecycle, decoupled from backend swap |

The example runs both because it is a _demonstration_. In production, pick the channel that matches your need: backend if you want raw inputs and a row whatever the action's transaction does, signal if you want decoupling and minimal coupling to the backend implementation.

### 10. The flagship: a modal wizard that refreshes a list

The landing page and the wizard wire together into one interaction that needs no project JavaScript: click "Start a new request", fill the wizard inside a modal, and watch the recent-requests list refresh under the modal as it closes. The whole thing is three template attributes, two zones, and one builder call.

**The opening link and the list zone.** The landing page ([`access/pages/template.djx`](access/pages/template.djx)) carries one plain link with two attributes and wraps the list in a named zone:

```django
<a href="{% url 'next:page_request_step' step='identity' %}"
   data-next-layer="access-wizard" data-next-accepted="request-list">
  Start a new request
</a>

{% zone "request-list" %}
  <ul>
    {% for r in recent_requests %}
      <li data-next-key="{{ r.pk }}">…</li>
    {% endfor %}
  </ul>
{% endzone %}
```

`data-next-layer` names the zone the modal hosts, `data-next-accepted` names the page zone to re-fetch once the modal closes with an accept result, and `data-next-key` lets the list morph identify rows by primary key. No selector and no swap mode appear in the markup. The server authors every operation, and the client only names intent.

**The wizard inside a zone.** The step template ([`access/pages/request/[step]/template.djx`](access/pages/request/%5Bstep%5D/template.djx)) wraps the existing form in the `access-wizard` zone and turns on blur validation:

```django
{% zone "access-wizard" %}
  {% form "access_request_wizard" validate="blur" zone="access-wizard" %}
    …
  {% endform %}
{% endzone %}
```

Blur validation answers with the whole zone, so an answer can arrive after the requester has moved on. Picking "7 days" and then "30 days" sends the blur of the first option with the old value, and the morph of its answer keeps the second choice, because the runtime restores the chosen value of a group the visitor is editing. `test_a_second_quick_choice_outlives_the_blur_answer_of_the_first` in [`tests/e2e/test_wizard.py`](tests/e2e/test_wizard.py) holds that answer back until the second choice is made and then files the request.

The page module did not change for routing. The wizard sets `Meta.push_steps = True`, and its `done` answers with patches instead of a bare redirect:

```python
# access/pages/request/[step]/page.py
def done(self, request, cleaned_data):
    fields = {k: v for k, v in cleaned_data.items() if k != POLICY_FIELD}
    access_request = create_access_request(**fields)
    note_filing(request, access_request, pass_id=self.pass_id)
    url = page_reverse(
        "request/[int:access_request]/audit", access_request=access_request.pk
    )
    trail = with_query(url, just=1)
    patches = Patches(request)
    if in_layer(request):
        patches.layer_close(result={"id": access_request.pk})
    else:
        patches.redirect(trail)
    patches.toast("Access request submitted", variant="success")
    return patches.response(fallback=trail)
```

`next.partial.in_layer(request)` is true when the submit came from inside a modal. The same wizard also runs as a page of its own, where there is no layer to close, so it is sent to the trail of the request instead. The function reads a header any client can send, so it picks the shape of an answer and decides no access.

**Back through the steps.** `push_steps` gives each step of the modal a history entry. Back returns to the step before it, fetched again with its saved draft, and Back from the first step closes the modal. Text typed into a step and not submitted is lost on the way. The entries of the steps stay in the history after the modal closes, so a later Back onto one opens that step as a page.

`note_filing` names the filed request and its pass on the request object for the backend audit row, so the correlation column stays populated without a session write.

Both entry points into the wizard carry the same opener attributes: the landing page's `Start a new request` button and the topbar's `Start request` link. A plain link to `/request/identity/` runs the wizard as its own page, and the final step takes the visitor to the trail of the request.

**With the runtime.** The link opens a native `<dialog>` and creates an empty `access-wizard` container before the request, then GETs the step page for that zone alone. Each step submits inside the modal: an invalid step morphs only the `access-wizard` zone and the modal stays open, a valid non-final step morphs the zone to the next step with no redirect and pushes the address of that step, and the final step's `done` returns `layer.close` plus a toast and pushes nothing. The runtime closes the modal and, because the opening link named `data-next-accepted`, re-GETs the `request-list` zone of the landing page with its own cookies, so the list authorizes and renders in its own view before morphing under the now-closed modal.

**Without the runtime.** Every attribute degrades to a plain link or form. The link navigates to the full `/request/identity/` page, each step posts and `302`-redirects to the next step's page, and the final step's `done` falls back to a `303` redirect to `/request/<id>/audit/?just=1`, the same result page the workflow always ends on. The `data-next-*` attributes are inert without a runtime, so the no-JS path is byte-for-byte the original flow with one status code changed from `302` to `303`. The `tests/test_integration.py` suite asserts both paths: `TestModalWizardFlagship` walks the partial envelopes, `TestSuccessRedirect` pins the no-runtime path.

The shared `dialog` component ([`examples/_shared/_components/dialog/`](../_shared/_components/dialog/)) is a styled wrapper around `<dialog>`. The framework's layer runtime owns opening a dialog from a `data-next-layer` link and closing it on accept or dismiss, so the component ships no open trigger of its own. Its `component.mjs` keeps only the document-delegation idiom, a single document listener that survives a morph replacing the dialog markup, for the cases that mount a styled `<dialog>` directly without a layer.

**When a submission fails.** A submission that gets no answer, a timeout or an error status leaves `data-next-error` on the form. The runtime shows no text of its own, so the step template writes one in a paragraph with `role="alert"`, and [`template.css`](access/pages/request/%5Bstep%5D/template.css) beside it shows the paragraph under `form[data-next-error]` and hides it while the form is being sent again. The stylesheet is served from `'self'` and needs no script, so the text appears without a connection. It does not say that nothing was saved, since the server may have filed the request and lost only the answer. The second browser test of [`tests/e2e/test_tabs.py`](tests/e2e/test_tabs.py) aborts a submission and then lets the next one through.

#### Smoke checklist for the modal

The test suite asserts the server contract (the envelopes, the zone targets, the no-JS redirect), but a few edges of a native `<dialog>` only show up in a real browser. After any change to the modal flow, open `/` with the runtime loaded and check by hand:

- **Modality and focus trap.** Opening the modal dims the page behind it and `Tab` cycles only inside the dialog, never reaching the list or the nav underneath.
- **Focus return.** Closing the modal by submitting the last step, by `Esc`, or by clicking the backdrop returns focus to the "Start a new request" link that opened it.
- **Caret and typed input.** A blur-validation error on the email field re-renders the step without moving the caret or clearing text already typed into a neighbouring field.
- **Geometry.** The dialog is centered, scrolls its own body when the step is tall, and the backdrop covers the full viewport with no gap at the page edges.
- **Toast and list refresh.** The success toast appears once on submit, and the recent-requests list under the closed modal shows the new row without a full page reload.
- **Audit log on scroll.** After `seed_demo`, opening `/admin/audit/` shows the first twenty rows at once and the totals skeleton, which fills in once it is on screen. Scrolling down appends batches without a reload and the address gains `?cursor=…&_restore=cursor`. The fourth batch drops the first from the top without a jump and reveals "Show newer rows", and a reload brings back the same three batches. Picking another kind restarts the list from its newest row and reloads the totals with it.

### 11. Tab titles that never name the requester

[`portal/layout.djx`](portal/layout.djx) calls the shared `page_head` component without a title, and the builtin `{% metadata %}` tag inside it folds `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` from [`config/settings.py`](config/settings.py) with what the page tree declares. The landing declares nothing and renders the settings `default`. The wizard and the global log declare a one-line dict each:

```python
# access/pages/request/[step]/page.py
metadata: MetadataDict = {"title": "Request access", "robots": {"index": False}}
```

`/admin/audit/` has the same shape titled `Audit log`, and one title covers all three wizard steps. The per-request trail is dynamic, so [`request/[int:access_request]/audit/page.py`](access/pages/request/%5Bint%3Aaccess_request%5D/audit/page.py) registers a callable that declares the same `DObject` as the `access_request` context and gets the same row:

```python
@page.metadata
def audit_meta(access_request: DObject[AccessRequest]) -> MetadataDict:
    return {"title": f"Request #{access_request.pk}", "robots": {"index": False}}
```

The row carries the requester's name and email, and the title uses the primary key on purpose. A tab title ends up in browser history, bookmarks and screenshots, which is the wrong place for the personal data the audit trail exists to protect. Every page that shows request data says `noindex` for the same reason. One parametrized integration test pins the five titles and which pages carry the robots tag. The modals of section 12 follow the same rule with titles of their own.

### 12. Intercepting routes: modals over honest URLs

Three links open another page's content as a modal while the address bar shows the real URL of that page. A reload, a shared link, or a link without `data-next-layer` renders the real page, and Back closes the modal. Each modal is an intercepting route, a directory whose name starts with `(.)` or `(...)` and names the page it opens over. It is never routed, it adds no URL and no URL name, and `uv run python manage.py routes` lists it right under its target with the zones it serves:

```
URL                                     Name                                          File                                                                      Access  Intercept
/request/<int:access_request>/receipt/  next:page_request_int_access_request_receipt  access/pages/request/[int:access_request]/receipt/page.py                 -
/request/<int:access_request>/receipt/  -                                             access/pages/(.)request/[int:access_request]/receipt/page.py              -       receipt-peek
/request/<int:access_request>/audit/    next:page_request_int_access_request_audit    access/pages/request/[int:access_request]/audit/page.py                   -
/request/<int:access_request>/audit/    -                                             access/pages/(.)request/[int:access_request]/audit/page.py                -       audit-peek, audit-peek-entries
/request/<int:access_request>/audit/    -                                             access/pages/admin/audit/(...)request/[int:access_request]/audit/page.py  -       audit-log-peek
```

The tree, with the routed targets beside the intercepts that open over them:

```
access/pages/
  template.djx                       landing, rows link with data-next-layer="audit-peek"
  request/
    [int:access_request]/
      audit/                         /request/<id>/audit/, the target of two peeks
      receipt/
        page.py                      /request/<id>/receipt/, body from render()
  (.)request/
    [int:access_request]/
      page.py                        no body, the age both peeks below show
      audit/                         zone "audit-peek", with "audit-peek-entries" polling inside
      receipt/                       zone "receipt-peek"
  admin/
    audit/                           /admin/audit/, rows link with data-next-layer="audit-log-peek"
      (...)request/
        [int:access_request]/
          audit/                     zone "audit-log-peek"
```

The marker counts from the URL trail of the directory that holds the intercept. `(.)request` sits at the root of the tree, so it targets `request`, and the directories below it extend the target to `request/[int:access_request]/audit`. `(...)request` always starts at the tree root, so the one under `admin/audit/` targets the same trail. The brackets spell the target exactly, `[int:access_request]` on both sides, and `manage.py check` reports a mismatch as `next.pages.E044`.

#### A peek is a view of its target

An intercept renders its own template, and everything else it reads comes from the page it opens over. A zone GET of the audit peek runs the context of `request/[int:access_request]/audit/page.py`, so its template reads `access_request` and `entries` as the trail page does, and `(...)request/.../audit/` under the log reads the same `access_request`. The receipt peek reads `pk` and `receipt` from the receipt page. The metadata folds the same way, the target first and the intercept over it, so every `meta` op carries the `noindex` of the target and the title of the peek. No peek repeats a callable of its target. What an intercept `page.py` declares is what the modal shows beyond the page, the poll interval and the close result of the audit peek, the `linked_rows` count of the log peek, and the title of each.

#### What the two `(.)` peeks share

`(.)request/[int:access_request]/page.py` has no body, so it serves no zone and the router publishes no intercept for it. It sits between the marker and both peeks below it, so its inheritable context reaches both, while the `page.py` files above the marker give a peek no context. Both peeks show how long ago the request came in, which neither target offers, so the carrier declares it once:

```python
# access/pages/(.)request/[int:access_request]/page.py
@context("age", inherit_context=True)
def age(access_request: DObject[AccessRequest]) -> str:
    return timesince(access_request.created_at)
```

`age` takes the same `DObject[AccessRequest]` as the callables of the targets, and the row loads once per request whichever of them reads it first. The `(...)` peek under `admin/audit/` lives in another branch of the tree, so the carrier gives it nothing. `test_the_carrier_gives_the_age_to_the_peeks_below_it_alone` pins both halves.

#### The link picks the modal

The link keeps the honest href and names a zone, plus the landing zone to re-fetch when the peek closes itself (see below). Nothing else on the client changes:

```html
<!-- access/pages/template.djx -->
<a href="{% url 'next:page_request_int_access_request_audit' access_request=r.pk %}"
   data-next-layer="audit-peek" data-next-accepted="request-list">{{ r.status }} · audit</a>
```

The runtime sends a GET of `/request/5/audit/` with `X-Next-Zone: audit-peek`. The audit page declares no such zone, so the intercept page that declares it renders the response, a zone with no layout around it. The same URL serves two different modals, because the zone name and not the URL decides which intercept answers. `audit-peek` opens from the landing and `audit-log-peek` from the log, where the `audit_table` component inside the `audit-table` zone renders the rows and each linked row carries `data-next-layer="audit-log-peek"` through the `audit_row` component. Each modal ends in a plain link to the full page, which carries no `data-next-layer` and so navigates to the real page.

#### The tab title follows the modal

Each intercept `page.py` declares its own `@page.metadata` over the metadata of its target, and the zone response carries the result as one `meta` op:

```python
# access/pages/(.)request/[int:access_request]/audit/page.py
@page.metadata
def peek_meta(access_request: DObject[AccessRequest]) -> MetadataDict:
    return {"title": f"Audit peek · Request #{access_request.pk}"}
```

The tab reads `Audit peek · Request #5 · next.dj audit` while the modal is open, and the layer restores the landing title when it closes, whichever way it closes. A reload of the URL renders the head of the real page, `Request #5 · next.dj audit`.

#### A poll inside the modal, until the trail is complete

The peek nests a zone whose poll interval comes from the context:

```html
{% zone "audit-peek" %}
  ...
  {% zone "audit-peek-entries" poll=entries_poll close=entries_done tag="ol" %}
    {% for entry in entries %}<li data-next-key="{{ entry.pk }}">...</li>{% endfor %}
  {% endzone %}
{% endzone %}
```

```python
# access/pages/(.)request/[int:access_request]/audit/page.py
@context("entries_poll")
def entries_poll(entries: list[AuditEntry]) -> str | None:
    return None if any(entry.is_final_dispatch() for entry in entries) else "5s"
```

`entries` is the context of the trail page, the target, and the intercept reads it by parameter name like a key of its own. `poll=` takes a template expression and resolves it on every render of the zone, the `audit-peek` GET that opens the modal and each poll GET alike. While the trail waits for the final dispatch, `entries_poll` returns `"5s"`, the wrapper carries `data-next-poll="5000"`, and every five seconds the runtime GETs the layer URL `/request/5/audit/` with `X-Next-Zone: audit-peek-entries` and nothing else. The server selects the intercept again by that nested zone name, admits the request again under the rule of the intercept, and renders only the list. A zone GET runs the callables its template reads and the ones they read in turn, whether the target or the intercept declares them. The list reads `entries`, and the `poll=` and `close=` expressions of its wrapper read `entries_poll` and `entries_done`, so a poll runs those with `entries` beneath them. Beside the row the URL names, `entries` is the one query a poll runs, and the `age` of the carrier and the other keys of the trail page stay unrun.

The `dispatched` row the backend writes for the filing POST carries the request, and `AuditEntry.is_final_dispatch()` holds for that row alone. Once it is linked, `entries_poll` returns `None`, the zone renders without `data-next-poll`, and the client stops polling after that response, with no project JavaScript. A request filed through the wizard has its final dispatch before the modal can open, so its peek never polls. A request filed by `services.create_access_request` alone, as the browser test files it, polls until such a row arrives and shows every row linked meanwhile within one tick.

#### The peek closes itself once the filing lands

A peek that polled until the filing landed has nothing left to wait for, so the tick that sees the final dispatch also closes it. The wrapper reads the result from `close=entries_done`:

```python
# access/pages/(.)request/[int:access_request]/audit/page.py
@context("entries_done")
def entries_done(entries: list[AuditEntry]) -> int | None:
    return next((entry.pk for entry in entries if entry.is_final_dispatch()), None)
```

`close=` resolves on every render, as `poll=` does, so the server writes the same state on every path, the GET that opens the peek and each poll alike. `None`, `""` and `False` leave the wrapper without the attribute, and any other value renders `data-next-close` with the value as JSON, here the pk of the final dispatch row.

The runtime acts on the transition, not on the state. A layer whose body opens with the attribute already on it stays open, so a peek opened after the filing, every peek of a trail the wizard filed, stays readable, and with `poll=` off it sends no further request. A peek that opened before the filing polls, and the tick that first brings the attribute onto the zone already shown in the dialog accepts that layer with the value as its result, the same accept the `layer.close` of the wizard gives. The link that opened the peek carries `data-next-accepted="request-list"`, so the runtime then re-GETs the `request-list` zone of the landing, and the list under the closed modal morphs to the rows the server holds now. The tab title and the address bar return to the landing, as on any close. The GET answers with markup alone, no operation, so a repeated tick closes nothing, because the layer has already left the stack.

#### A modal over a page whose body comes from `render()`

The receipt page builds its body in Python, because one URL answers in two formats:

```python
# access/pages/request/[int:access_request]/receipt/page.py
@context("filed", guard=True)
def filed(access_request: AccessRequest = Depends("filed_request")) -> AccessRequest:
    return access_request


def render(
    request: HttpRequest, access_request: AccessRequest = Depends("filed_request")
) -> Template | HttpResponse:
    if request.GET.get("format") != "txt":
        return RECEIPT
    ...
```

A `render()` body has no zones of its own, so a zone GET of the receipt URL answers `400 zone in dynamic body`. The `(.)request/[int:access_request]/receipt/` intercept is what makes the modal possible, its `template.djx` declares `receipt-peek`, and the trail page opens it with `data-next-layer="receipt-peek"`.

The receipt exists only for a filed request, and that rule holds for the modal as well. `filed` is a guard step, declared with `guard=True`, so it runs before any render on every entry to the page, the visit, a zone GET, a form post and a morph. The intercept is a view of the receipt page, so the zone GET of the peek runs that same step with no copy of it in the intercept, and an unfiled request answers `404` before the modal opens. The `filed_request` dependency of section 13 raises that `404`. A `?format=txt` zone GET gets the text download `render()` returned, as is.

The compiled `next.djx.Template` that `render()` returns is composed into the layout and rendered with the page context. `RECEIPT` is therefore a module-level constant compiled once, and the request data reaches it through `@context("receipt")`, escaped like any template variable. Interpolating `access_request.full_name` into the template source would let a requester named `{{ ... }}` run template code. `AccessRequest.receipt_lines()` feeds the HTML page, the modal, and the `.txt` download alike.

#### Access

The rule of an intercept is the rule of its target joined with what the `page.py` files on its own path declare, the host directories above the marker included. The portal has no accounts and no default login, so nothing on either side declares access and the joined rule admits everyone. The admission still runs on every zone GET and loads the row of the URL, so a row `visible_to` hides is a `404` inside the modal too. The target decides the default login of its intercept, so under `LoginRequiredMiddleware` an intercept that declares nothing over a public target stays open.

`TestAuditPeek`, `TestAuditLogPeek`, and `TestReceipt` in the integration suite pin the server side: the plain GET against the zone GET, the `meta` op, the poll and the interval that stops it once the final dispatch is linked, the `data-next-close` the opening GET and a poll tick both carry from then on, the `400` for an unknown zone, the `404` for a hidden row, and `render()` running once. [`tests/e2e/test_intercepts.py`](tests/e2e/test_intercepts.py) drives each modal in a browser: the `:modal` dialog, the URL and title on open and close, Back, reload, the plain link, a poll that brings in a new row, a poll that closes the peek once the filing lands and refreshes the list under it, and a peek of a filed request that stays open.

### 13. The receipt is issued with the filing, never on a GET

The receipt is part of filing a request, so the service that files it issues it. `services.create_access_request` inserts the `AccessRequest` and one `AuditEntry` with `kind="receipt_issued"` and `source="service"` inside one `transaction.atomic()`, so a request exists with its receipt or not at all:

```python
# access/services.py
with transaction.atomic():
    access_request = AccessRequest.objects.create(...)
    AuditEntry.objects.create(
        kind=AuditEntry.KIND_RECEIPT_ISSUED,
        source=AuditEntry.SOURCE_SERVICE,
        request=access_request,
    )
```

`AccessRequest.is_filed()` asks for that row through `audit_entries.receipts()`, and the receipt page and the trail's `View the receipt` link both read it. The business fact does not depend on the transport layer: the form action backend only observes the dispatch and may be swapped or removed without a filed request losing its receipt. The wizard's `done` runs inside the transaction of the action, so a failure after the service returns rolls both rows back with it.

The receipt page only reads, and what admits a visitor is declared, not buried in `render()`. [`access/deps.py`](access/deps.py) registers the named dependency `filed_request`, which loads the row as `DObject[AccessRequest]` and answers `404` unless `is_filed()`. The page asks for it twice. `render(request, access_request=Depends("filed_request"))` builds the body on a visit of the page, the HTML receipt or the `?format=txt` download, and a `@context("filed", guard=True)` step takes the same dependency. `render()` runs only when the page itself is visited, so a form submission, a zone morph or a wizard step that names the receipt URL as its origin never calls it, and the guard step is what answers them. The `404` of that step reaches a POST as a `400`, the answer to an origin no route matches, so a submission never tells an unfiled receipt from a missing one. The peek of section 12 is a view of the receipt page, so its zone GET runs the same guard step of the target. A write in either place would run on every such check, a refused one included, so the write lives on the POST that files the request.

`TestReceipt` pins a `404` for an unfiled request on the page in both formats and on the peek zone, a `400` for an action posted with an unfiled receipt as its origin, one service row per filing, no request left behind by a filing that fails after the service, no write on opening the receipt in either format, and no row from an action posted with the receipt as its origin. The row shows in the log under `?kind=receipt_issued`, and the demo seed files its requests through the same service, so every seeded request has its receipt.

### 14. A strict Content Security Policy, and a meter a script draws

The whole portal runs under a nonce policy from [django-csp](https://django-csp.readthedocs.io/). [`config/settings.py`](config/settings.py) puts `csp.middleware.CSPMiddleware` right after `SecurityMiddleware` and declares the policy:

```python
CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "script-src": [STRICT_DYNAMIC, NONCE],
        "style-src": [SELF, NONCE],
        "img-src": [SELF, SITE_URL],
        "object-src": [NONE],
        "base-uri": [NONE],
    }
}
```

No directive carries `'unsafe-inline'`, so the browser runs a script or applies a `<style>` only when it carries the nonce of the response, and refuses every `style` attribute the server writes. The framework reads `request.csp_nonce` and writes it onto every tag it renders, the runtime, its chunks, the init payload and the co-located assets alike, see [CSP and nonce](../../docs/content/security/csp-and-nonce.rst). `img-src` adds `SITE_URL` because the metadata writes the icon as an absolute URL on the canonical origin, and `default-src` stays at the `'self'` django-csp sets.

The tags written by hand follow the same rule, and the stylesheet is the one that cannot. The Tailwind Play CDN writes the CSS it generates into a `<style>` element it creates without a nonce, so a strict `style-src` refuses it. [`portal/layout.djx`](portal/layout.djx) therefore passes the shared `page_head` a stylesheet built ahead of time:

```django
{% component "page_head" stylesheet="access/dist/tailwind.css" %}
```

With `stylesheet` set, `page_head` registers that file through `{% use_style %}` after the shared `tokens.css` and `base.css` and writes neither the Play CDN script nor the inline `tailwind.config`. The other examples pass no `stylesheet` and keep the CDN. The file comes from the Tailwind CLI, pinned in [`package.json`](package.json) at 3.4.17, the version the Play CDN serves, so the shared kit renders exactly as it does elsewhere. [`tailwind.config.mjs`](tailwind.config.mjs) carries the theme extension of the inline `tailwind.config` unchanged and scans the templates and Python of the portal, the app and the shared kit. Its `safelist` names the classes `nav_link` composes from a variant prefix and a token at runtime, which no scan of the source can find. The stylesheet is served from `'self'`, so it needs no nonce. The totals skeleton of section 8 draws its blocks with Tailwind classes instead of the shared `skeleton` component, whose `style` attribute the policy would refuse. `TestContentSecurityPolicy` in the integration suite pins the header, the nonce on every `<script>`, the absence of any `style` attribute on four pages, and a head that links the built stylesheet and nothing from the CDN. The browser suite fails any test on a console error, the report of a refused script or style included.

`/admin/channels/` shows how a page draws under that policy. The deferred `channel_balance` component renders each share as data, and [`component.js`](access/pages/admin/channels/_components/channel_balance/component.js) sizes the bar through the CSSOM, which the policy allows where a `style` attribute in the markup is refused:

```javascript
Next.partial.onMount("[data-channel-meter]", (meter) => {
  meter.style.width = `${meter.dataset.share}%`;
});
```

The script reaches the browser with the response that fills the boundary, nonced like every other co-located asset, and `onMount` runs it for each bar the fill inserts. Without the runtime the counts and percentages still read in the text beside each bar.

The router keeps a snapshot of the page a visitor leaves and puts it back on Back while it is younger than `PREFETCH_TTL`. [`tests/e2e/test_channels.py`](tests/e2e/test_channels.py) holds that path to three promises under the policy. A visitor who leaves while the counts are still loading, with the read held by the test, finds them loading again after Back instead of a skeleton that never fills. A visitor who leaves after the bars are drawn gets them back at their width, with no request to the server and no report of a refused style. A style attribute the policy refused on the first paint, which the test writes into the page, stays refused after Back. The audit totals opt out of the copy with `snapshot=False` and fetch their counts again on Back (section 8).

## Further reading

- [`next/forms/wizard.py`](../../next/forms/wizard.py): the declarative `FormWizard` base class, the `FormWizardBackend` contract, the default `SessionFormWizardBackend` this example builds on, and the optional `CacheFormWizardBackend`.
- [`next/forms/manager.py`](../../next/forms/manager.py): the lazy, settings-driven `FormActionManager` used by every example.
- [`next/forms/backends.py`](../../next/forms/backends.py): the `FormActionBackend` ABC and `RegistryFormActionBackend` superclass.
- [`next/forms/dispatch/`](../../next/forms/dispatch/): where `action_dispatched`, `form_validation_failed`, `action_refused`, `wizard_step_submitted`, `wizard_completed`, and `form_access_denied` are sent, and where the `check_permissions` / `has_object_permission` hooks run.
- [`next/forms/checks/actions.py`](../../next/forms/checks/actions.py): `next.forms.E001` (duplicate handlers).
- [`next/forms/checks/config.py`](../../next/forms/checks/config.py): `next.forms.E028` (`FORM_ACTION_BACKENDS` is not a list or a tuple), `next.forms.E015` (backend path cannot be imported), `next.forms.E003` (wrong backend type).
- [`next/forms/checks/wizards.py`](../../next/forms/checks/wizards.py): `next.forms.W005` (a step form registered as an action) and `next.forms.W017` (a field two steps both declare).
- [`next/pages/metadata/`](../../next/pages/metadata/): the metadata chain behind the dicts and the `@page.metadata` callable of section 11.
- [`next/deps/objects.py`](../../next/deps/objects.py): `DObject` and the provider that loads its row through `visible_to(scope)`.
- [`next/intercept.py`](../../next/intercept.py) and [`next/partial/intercept.py`](../../next/partial/intercept.py): the intercept table and the zone selection of section 12.
- [`next/partial/paging.py`](../../next/partial/paging.py) and [`next/partial/more.py`](../../next/partial/more.py): `KeysetPager`, `Paging`, `Window` and the `{% more %}` tag of section 8.
- [`next/testing/capture.py`](../../next/testing/capture.py): `SignalRecorder` and `capture_signals` helpers used in the tests.
- [`next/testing/plugin.py`](../../next/testing/plugin.py): the pytest plugin behind the `next_pages`, `next_clear_cache`, and `next_client` entries this example's `pytest.ini` uses.
