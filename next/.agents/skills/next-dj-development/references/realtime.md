# Realtime

Read this file when an open page has to change because of another user, another tab or a background task, or when a page shows who is present.

A change publishes a small instruction to a topic. Every page subscribed to that topic receives it and fetches the named zone again through its own guarded request. No rendered HTML travels to other users, so each visitor sees only what their own access allows. Zones themselves are in [partial-rendering.md](partial-rendering.md).

## Contents

- [A live list](#a-live-list)
- [Topics and access](#topics-and-access)
- [Publish from anywhere](#publish-from-anywhere)
- [Presence](#presence)
- [Events from the page to the server](#events-from-the-page-to-the-server)
- [SSE or WebSocket](#sse-or-websocket)
- [Several processes](#several-processes)
- [Gotchas](#gotchas)
- [Verify](#verify)

## A live list

The note list of a user updates in every tab and on every device of that user. The model, the `scope` dependency and the layout stay as in the core pattern of the skill, and its `CreateNoteForm` gains an `on_valid`. The layout has to render `{% collect_scripts %}`, because the client runtime opens the stream.

`notes/realtime.py`:

```python
from django.http import HttpRequest
from notes.models import Note

from next.partial import Patches
from next.realtime import publish

def notes_topic(user_pk: int) -> str:
    return f"notes:{user_pk}"

def can_watch_notes(user, topic: str) -> bool:
    return user.is_authenticated and topic == notes_topic(user.pk)

def announce(note: Note, request: HttpRequest | None = None) -> None:
    publish(notes_topic(note.owner_id), Patches(request).refresh(zone="note-list"))
```

`notes/pages/page.py`, the form of the page:

```python
from django.http import HttpRequest, HttpResponse
from notes.models import Note
from notes.realtime import announce

from next import Depends
from next.forms import ModelForm
from next.partial import Patches

class CreateNoteForm(ModelForm):
    class Meta:
        model = Note
        fields = ("title", "body")

    @classmethod
    def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
        return {"instance": Note(owner=scope)}

    def on_valid(self, request: HttpRequest) -> HttpResponse:
        note = self.save()
        announce(note, request)
        return Patches(request).refresh(zone="note-list").morph(zone="note-create").response()
```

`notes/pages/template.djx`:

```jinja
{% zone "note-create" %}
  {% form "create_note_form" zone="note-create" %}
    {{ form.as_div }}
    <button type="submit">Create</button>
  {% endform %}
{% endzone %}

{% zone "note-list" tag="ul" %}
  {% for note in notes %}<li data-next-key="{{ note.pk }}">{{ note.title }}</li>{% endfor %}
{% endzone %}

<div data-next-stream="{% url 'next:page_stream' %}"></div>
```

`notes/pages/stream/page.py`:

```python
from django.http import HttpRequest
from notes.realtime import can_watch_notes, notes_topic

from next import Depends
from next.realtime import TopicStream

def render(request: HttpRequest, scope=Depends("scope")) -> TopicStream:
    return TopicStream(request, notes_topic(scope.pk), authorize=can_watch_notes)
```

The form response updates the submitting tab, and without JavaScript it is a redirect back to the page. The other tabs receive the `refresh` and fetch the zone. `Patches(request)` carries the id of the request, so the submitting tab skips the echo of its own change. `runserver` serves this with no realtime setting.

## Topics and access

The stream is an ordinary page, so the access rules of its `page.py` chain run once, when the stream opens. `authorize(user, topic)` is asked again while it stays open, at most once per heartbeat, so a revoked right closes the stream. Pass it on every stream. Without it no topic is ever rechecked and the stream cannot use WebSocket.

Give a shared object a topic of its own and check the row through the same queryset method as the page.

`notes/realtime.py`, added to the file above:

```python
def can_watch_note(user, topic: str) -> bool:
    prefix, _, raw_pk = topic.partition(":")
    if prefix != "note" or not raw_pk.isdecimal():
        return False
    return Note.objects.visible_to(user).filter(pk=int(raw_pk)).exists()
```

`notes/pages/notes/[int:note]/stream/page.py`:

```python
from django.http import HttpRequest
from notes.models import Note
from notes.realtime import can_watch_note

from next.deps import DObject
from next.realtime import TopicStream

def render(request: HttpRequest, note: DObject[Note]) -> TopicStream:
    return TopicStream(request, f"note:{note.pk}", authorize=can_watch_note, presence=True)
```

- `authorize` is a synchronous module-level function that returns exactly `True` to grant the topic. A truthy object or a coroutine denies it, and so does raising `PermissionDenied`, `PermissionError`, `Http404` or `ObjectDoesNotExist`. A denial closes the stream for that page, so do not turn a failed query into `False`. After a first grant, a database or network error that leaves the function keeps that grant for one more heartbeat.
- A topic name holds ASCII letters, digits, `_`, `.`, `:` and `-`, at most 200 characters, and does not start with `next:`. Build it from a primary key.
- Choose the narrowest audience. A `refresh` costs up to one zone request per subscribed tab that shows the zone, another one when a modal of that tab shows it too or a form of that tab was on its way, one for each deferred component inside it, and a retry after a failure, so one topic per note is cheaper and safer than one topic for all notes.

## Publish from anywhere

`publish(topic, patches)` waits for `transaction.on_commit`, so a subscriber never reads a row that rolls back. Call `announce(note)` without a request from a signal receiver, a management command or a task.

- A broker error after the commit is logged and does not reach the caller, because the row is already saved. `publish(..., on_commit=False)` sends at once and raises the error. `await apublish(topic, patches)` does the same in async code.
- `publish(..., using="analytics")` waits for the commit of another database.
- A topic accepts `refresh`, `event`, `toast` and `remove`. A `morph` raises `TopicPayloadError`, because its HTML was rendered for one user.
- After a bulk change publish once, not once per row. For a topic that many people write to, publish `refresh(zone="note-list", within="1s")`. Each tab then fetches at once, and once a second while the burst lasts.

Use `refresh` for anything private. `Patches(None).event("note:archived", {"id": 7})` sends the data itself to every subscriber, and a page listens with `Next.partial.stream.on(topic, "note:archived", callback)`. A translated text goes out in the language of the publishing code, so use `refresh` when subscribers read different languages.

## Presence

`presence=True` in the stream above counts open connections. The page receives a `next:presence` event with `count`. An ASGI server notices a closed tab at once. A WSGI server notices it at a later heartbeat, so the count drops with a delay of 25 seconds or more.

`notes/pages/notes/[int:note]/template.djx`:

```jinja
<h1>{{ note.title }}</h1>
<p data-note-watchers data-topic="note:{{ note.pk }}"></p>
<div data-next-stream="{% url 'next:page_notes_int_note_stream' note=note.pk %}"></div>
```

`notes/pages/notes/[int:note]/template.mjs`:

```javascript
const listeners = new WeakMap();

Next.partial.onMount("[data-note-watchers]", (el) => {
  const topic = el.dataset.topic;
  const current = listeners.get(el);
  if (current?.topic === topic) return;
  current?.stop();
  const stop = Next.partial.stream.on(topic, "next:presence", ({ count }) => {
    el.textContent = `${count} reading`;
  });
  listeners.set(el, { topic, stop });
});
```

The mount callback runs again for an element that a patch kept, so the map prevents a second listener.

To list people, pass a dotted path such as `presence="notes.realtime.identify"` to a function `identify(user, topic, subject)` that returns a small JSON mapping, or `None` for an unnamed visitor. The event then also carries `members`. Every subscriber of such a stream sees the whole mapping of the others, so return a display name and never an email address or a primary key. Tabs with an equal mapping count as one member. `presence(topic)` from `next.realtime` reads the snapshot on the server for the first paint.

## Events from the page to the server

A WebSocket also carries small ephemeral events such as "typing". A write that matters stays a form action. next.dj imports `realtime.py` of every app at startup, so a handler registers by being defined there:

```python
from next.partial import Patches
from next.realtime import Upstream, apublish, on

@on("note:{pk}", "typing")
async def typing(upstream: Upstream) -> None:
    detail = {"who": str(upstream.user), "from": upstream.connection}
    await apublish(upstream.topic, Patches(None).event("note:typing", detail))
```

The page sends with `Next.partial.stream.send(topic, "typing", {}, { ack: false })` from a throttled `input` listener and receives with `stream.on(topic, "note:typing", (detail, meta) => ...)`. It skips its own event when `detail.from === meta.connection`.

- A placeholder matches one segment between colons or dots and arrives as text in `upstream.params["pk"]`.
- An event reaches a handler only on a topic the stream page granted. That grant means "may watch", so the handler checks what the user may do and validates `upstream.data` like any input.
- A synchronous handler runs on a thread and may use the ORM. It publishes with `publish(..., on_commit=False)`.
- Over SSE `send` resolves to `false` and nothing is sent, so treat the feature as an enhancement.

## SSE or WebSocket

The page code is the same for both. The client asks the stream page for a WebSocket and falls back to SSE.

| | SSE | WebSocket |
| --- | --- | --- |
| Server | WSGI or ASGI | ASGI with the socket mounted |
| Direction | server to page | both |
| Needs | the stream page | an importable `authorize` and sessions stored on the server |

In development `uv add "uvicorn[standard]"` is enough, because `runserver` then serves ASGI and mounts the socket. Plain `uvicorn` brings no WebSocket library, and pages stay on SSE. In production `config/asgi.py` wraps the application with `next.realtime.application`, see [production.md](production.md). A sync WSGI worker is occupied by one SSE stream for as long as it is open, so serve streams from ASGI there.

## Several processes

The default `MemoryBroker` lives in one process. With more than one worker, a task queue or a cron job, run `uv add "next.dj[broker]"` and select Redis in the settings every process reads.

`config/settings.py`:

```python
import os

NEXT_FRAMEWORK = {
    "REALTIME": {
        "BROKER": {
            "BACKEND": "next.realtime.RedisBroker",
            "OPTIONS": {"URL": os.environ["REDIS_URL"], "PREFIX": "notes"},
        },
    },
}
```

`manage.py check --deploy` reports `next.realtime.W007` while a project that uses realtime still runs `MemoryBroker`.

## Gotchas

- Write no reconnect code. A stream that loses the server comes back by itself, however long the outage lasts. To show the loss, listen for `next:stream-state` on `document`, whose `detail.state` is `connecting` until the server gives the stream and then `open`. `closed` means that the tab is hidden, that no element names the URL any more, or that the server refused the stream. A refusal also fires `partial:error` of kind `network`. `detail.url` is the resolved address, a path with its query on the own origin.
- Delivery is best effort. A hidden tab closes its stream. A stream that returns refreshes the zones when it may have missed a message. Data that changes without a publication stays old on the page, so publish every change or give the zone `poll=`. Keep the truth in the database and let the zone render it. An event that must arrive needs an outbox table.
- `manage.py shell` and a task worker reach no page under `MemoryBroker`, because they are other processes. No error says so.
- The signed-cookie session engine breaks WebSocket negotiation in part, and `next.realtime.W002` is logged at startup. Use the `db`, `cache` or `cached_db` engine. A subclass that stores a hash of the session key hashes it in `create_model_instance`, not in `save`, or every signed-in stream is refused.
- A lambda or a nested function as `authorize`, `transform` or `presence` keeps the stream on SSE, because the WebSocket ticket stores a dotted path.
- A form can travel through the open socket with `Meta.transport = "any"`. When the socket dies before the answer, the client sends the form once more over HTTP and the action still runs once, but only while the form numbers live in the Redis, Memcached or database cache of Django. Over any other cache, one of `django-redis` included, the page gets `partial:error` of kind `undelivered` and the action may have run. Leave login, logout and every action that sets a cookie on the default.
- next.dj does not use Django Channels, so do not add consumers or a channel layer for a live page.

## Verify

Open the page in two tabs and submit the form in one. The network panel of the other shows a `next-patches` event in the body of the stream request or a `patches` frame on the socket, then a request for the zone.

`tests/test_realtime.py`:

```python
import pytest
from notes.models import Note
from notes.realtime import announce

from next.testing import SseReader, capture_published, memory_broker

def test_create_announces(next_client, admin_user, django_capture_on_commit_callbacks) -> None:
    next_client.force_login(admin_user)
    with (
        memory_broker(),
        capture_published(f"notes:{admin_user.pk}") as published,
        django_capture_on_commit_callbacks(execute=True),
    ):
        next_client.post_action("create_note_form", {"title": "Live"}, origin="/")
    assert len(published) == 1

@pytest.mark.django_db(transaction=True)
def test_stream_delivers_the_refresh(next_client, admin_user) -> None:
    note = Note.objects.create(owner=admin_user, title="First")
    next_client.force_login(admin_user)
    with memory_broker(), SseReader(next_client.get("/stream/")) as events:
        assert next(events).event == "next-hello"
        announce(note)
        assert next(events).event == "next-patches"
```

With `RedisBroker` configured, the command line publishes to running servers and reads the broker:

```bash
uv run python manage.py realtime publish notes:1 --refresh note-list
uv run python manage.py realtime positions notes:1
uv run python manage.py realtime presence note:7
```

## Read more

- [Realtime topics](https://next-dj.readthedocs.io/en/stable/content/topics/realtime.html)
- [Stream updates over WebSockets](https://next-dj.readthedocs.io/en/stable/content/howto/stream-over-websockets.html), custom origins and other ASGI routers
- [Fan out across processes with Redis](https://next-dj.readthedocs.io/en/stable/content/howto/fan-out-across-processes-with-redis.html)
- [Deliver events durably](https://next-dj.readthedocs.io/en/stable/content/howto/deliver-events-durably.html), the outbox recipe
- [Realtime security](https://next-dj.readthedocs.io/en/stable/content/security/realtime.html)
