.. _howto-write-a-broker-backend:

Write a broker backend
======================

Problem
-------

Topic messages have to travel through a message system the shipped brokers do not speak, or reach Redis in a way ``RedisBroker`` does not cover, such as through Sentinel.

Solution
--------

Subclass ``BrokerBackend`` for a new transport.
Give it ``replay`` and ``areplay`` so reconnecting streams catch up from its log.
Give it the methods of ``PresenceBroker`` so streams can report who is attending.
For another way into Redis, subclass ``RedisBroker`` and override ``create_client`` and ``topic_key``.
Select the class in ``NEXT_FRAMEWORK['REALTIME']['BROKER']['BACKEND']``.

Walkthrough
-----------

Implement the broker contract
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``BrokerBackend`` is the abstract root of every broker.
A subclass implements ``publish``, ``apublish``, ``subscribe``, ``positions``, and ``apositions``, and may override ``close`` and ``aclose``.
For the async side it either implements ``open_feed(probe)`` or overrides ``asubscribe``.
``open_feed`` returns a ``BrokerFeed`` of ``next.realtime.hub``, one multiplexed subscription that the hub of each event loop reads for every stream on that loop, listening to a topic only while a stream reads it.
The hub decodes each message once and hands it to a bounded queue per stream, ``QUEUE_SIZE`` long, where a full queue drops its oldest message and sends ``message_dropped``.
The constructor receives the whole ``BROKER`` entry and exposes its ``OPTIONS`` as ``self.options``, and ``manage.py check`` hands them to the ``check_options`` classmethod of the backend.
``check_options(options)`` receives the ``OPTIONS`` mapping and returns a list of Django system check messages, one for each option outside its shape in ``option_section``, where ``QUEUE_SIZE`` is declared.
The constructor refuses the same values, so a server that runs no checks never starts on them.
A third-party broker adds its keys to ``option_section``, and overrides ``check_options`` with a call to ``super()`` for what a shape cannot express, such as a missing option.
``check_deployment(options)`` takes the same mapping under ``manage.py check --deploy`` alone and returns the warnings for a setting that works in development but not in production, empty by default.
One instance serves the process, so every method runs from many threads and event loops at once.

The rules that matter most are these.

- ``publish`` calls ``validate_publication`` first, then assigns the next ``seq`` of the topic and fans the message out.
  Its ``gap`` keyword numbers the message that many past the next ``seq``, which the framework passes for publications the broker refused before, so subscribers see the hole and resynchronise.
- The counter and its epoch live together, and the broker draws a new random epoch whenever the counter starts again.
- A subscription is live once its context is entered, and a wait longer than ``timeout`` yields ``None``.
- Every transport failure surfaces as ``BrokerConnectionError``.

:ref:`ref-realtime` carries the full contract and a skeleton ``QueueBroker`` built on a project message queue, which the next step extends.

Add a replay log
~~~~~~~~~~~~~~~~

``ReplayingBroker`` is a runtime-checkable ``Protocol``, so a broker supports replay by defining ``replay(topic, after)`` and ``areplay(topic, after)``.
Both return a ``Replay`` of the logged messages after the ``Position`` cursor, with ``complete`` set when they close the whole gap to the current position.
A stream discards an incomplete answer and resynchronises the client from ``hello`` instead.

``replay_window()`` in ``next.realtime.replay`` reads and validates ``REALTIME['REPLAY']`` as a ``(size, ttl)`` pair.
``replay_after(after, current, logged)`` cuts an ascending log down to the messages after the cursor, so a broker only has to read its counter and its log.
It answers ``INCOMPLETE`` unless the cut holds every ``seq`` from the cursor to the current position in the current epoch, one each and in order.
``INCOMPLETE`` is the shared ``Replay`` with no messages and ``complete`` unset, the answer of a broker whose log cannot close the gap.

.. code-block:: python
   :caption: realtime/brokers.py

   from collections.abc import Mapping

   from next.realtime import Message, Position, Replay
   from next.realtime.replay import INCOMPLETE, replay_after, replay_window

   class ReplayingQueueBroker(QueueBroker):
       """Fan topics out through the project queue and keep a log of each topic."""

       def __init__(self, config: Mapping[str, object] | None = None) -> None:
           super().__init__(config)
           self.replay_size, self.replay_ttl = replay_window()

       def replay(self, topic: str, after: Position) -> Replay:
           if not self.replay_size:
               return INCOMPLETE
           row, logged = self.store.read_counter_and_log(topic)
           return self._replay(after, row, logged)

       async def areplay(self, topic: str, after: Position) -> Replay:
           if not self.replay_size:
               return INCOMPLETE
           row, logged = await self.store.aread_counter_and_log(topic)
           return self._replay(after, row, logged)

       def _replay(self, after: Position, row, logged) -> Replay:
           current = Position("", 0) if row is None else Position(row.epoch, row.seq)
           messages = [Message.from_dict(entry) for entry in logged]
           return replay_after(after, current, messages)

The log has to be written in the same atomic step that numbers and fans out a message, the way the ``RedisBroker`` publish script does.
A log written afterwards can miss a message or hold two in the wrong order, and ``replay_after`` then reports the gap rather than replaying a broken run.
Keep at most ``replay_size`` entries per topic, expire the log ``replay_ttl`` seconds after its last write, and clear it when the topic starts a new epoch.
Read the counter and the log in one atomic read too, so the current position and the log describe the same moment.
A replay that fails on the transport raises ``BrokerConnectionError``, and the stream then skips replay for that topic.

Without these methods and with a nonzero ``REPLAY['SIZE']``, ``manage.py check`` warns with :checkcode:`next.realtime.W003` that every reconnect resynchronises.

Add presence
~~~~~~~~~~~~

``PresenceBroker`` is a runtime-checkable ``Protocol`` too, so a broker reports attendance by defining ``join``, ``leave``, ``touch``, ``touch_all``, ``presence``, and their ``ajoin``, ``aleave``, ``atouch``, ``atouch_all``, and ``apresence`` twins.
``join(topic, connection, member, ttl)`` records a connection until ``ttl`` seconds pass without a touch.
``touch`` pushes the deadline out and returns ``False`` when the record is gone, and the stream then joins again.
``touch_all(topics, connection, ttl)`` touches every topic of one connection at once and returns the topics whose record is gone, so a store with a batched call refreshes a connection in one round trip.
``leave`` forgets the connection, and ``presence`` returns a ``Presence`` of the live connections without any expired one.

The helpers live in ``next.realtime.roster``.
``encode_member(member, limit)`` returns the canonical JSON to store, ``None`` for no member, and raises ``InvalidMemberError`` for a member that is not a mapping with string keys, holds a value JSON or UTF-8 cannot carry such as a lone surrogate, or encodes above ``limit`` bytes.
Store that string as the identity of the member, because connections with an equal string are one member.
``decode_member`` reads it back and skips a malformed row.

``PresenceWindow`` is the mixin the shipped brokers share.
``keep_presence(limits, schedule)`` reads ``REALTIME['PRESENCE']`` into ``self.presence_limits`` when ``limits`` is ``None`` and builds ``self.presence_schedule``, the ``PresenceSchedule`` that calls ``announce_presence(topic)`` on a daemon thread once a window closes.
``schedule`` is ``None`` for that default, or a callable that receives the hook and returns a schedule, which is how a test runs windows by hand.
``announce_presence`` is the abstract hook that every presence broker implements, and ``announce(broker, topic)`` is its usual body, reading the current snapshot and sending it through ``broker.broadcast``.
``aannounce_presence`` is its asynchronous twin, which runs ``announce_presence`` on ``next.bridge.workers.shared_pool`` by default, and a broker with an asynchronous client overrides it and awaits ``presence_schedule.aclose(self.aannounce_presence)`` in ``aclose``.
Override ``broadcast`` to deliver the snapshot to live subscribers without a sequence, since the default raises ``NotImplementedError`` and a snapshot never enters the replay log.

A change claims the coalescing window of its topic, and the claim has to be atomic across processes, as a ``SET NX PX`` is on Redis.
Only the process that wins the claim calls ``schedule_presence(topic)``, so one window produces one event.
A join of a new connection and a leave or expiry that removes a whole member are the changes that claim.
``touch`` prunes expired records as well, so it claims a window when its prune removed a member, and the store returns both answers from one atomic step.

A claim alone loses the snapshot when the process that won it dies before the window closes.
Keep a version per topic in the store, raise it on every change, and record the version a snapshot announced.
A join, a touch, or a leave that finds the version unannounced claims a free window without a change of its own, so the next refresh of any connection heals a lost window.
A leave that empties its topic sees no later refresh, so when another process holds the window the store answers how long it stays held and the broker schedules the snapshot for then.

``announce(broker, topic)`` reads the snapshot and broadcasts it in separate steps, which orders the snapshots of one process only.
Two processes that announce one topic can interleave, and an older snapshot read first may leave last and stay on every page.
When more than one process announces, read the snapshot, record its version, and fan it out in one atomic step of the store, as the announce script of ``RedisBroker`` does.

.. code-block:: python
   :caption: realtime/brokers.py

   import time
   from collections.abc import Mapping

   from next.partial import Envelope
   from next.realtime import Message, Presence
   from next.realtime.roster import (
       PresenceWindow,
       Scheduler,
       announce,
       decode_member,
       encode_member,
   )

   class PresenceQueueBroker(ReplayingQueueBroker, PresenceWindow):
       """Keep the attendance of each topic in the project store."""

       def __init__(
           self,
           config: Mapping[str, object] | None = None,
           *,
           schedule: Scheduler | None = None,
       ) -> None:
           super().__init__(config)
           self.keep_presence(None, schedule)

       def join(self, topic, connection, member, ttl) -> None:
           limits = self.presence_limits
           encoded = encode_member(member, limits.member_bytes)
           if self.store.put_attendee(topic, connection, encoded, ttl, limits.window):
               self.schedule_presence(topic)

       def touch(self, topic, connection, ttl) -> bool:
           window = self.presence_limits.window
           present, claimed = self.store.refresh_attendee(topic, connection, ttl, window)
           if claimed:
               self.schedule_presence(topic)
           return present

       def leave(self, topic, connection) -> None:
           window = self.presence_limits.window
           claimed, held = self.store.drop_attendee(topic, connection, window)
           if claimed:
               self.schedule_presence(topic)
           elif held:
               self.presence_schedule.schedule(topic, held)

       def presence(self, topic) -> Presence:
           count, rows = self.store.read_attendees(topic, self.presence_limits.size)
           members = (decode_member(row) for row in rows)
           return Presence(count, tuple(m for m in members if m is not None))

       async def ajoin(self, topic, connection, member, ttl) -> None:
           self.join(topic, connection, member, ttl)

       def touch_all(self, topics, connection, ttl) -> tuple[str, ...]:
           return tuple(t for t in topics if not self.touch(t, connection, ttl))

       async def atouch(self, topic, connection, ttl) -> bool:
           return self.touch(topic, connection, ttl)

       async def atouch_all(self, topics, connection, ttl) -> tuple[str, ...]:
           return self.touch_all(topics, connection, ttl)

       async def aleave(self, topic, connection) -> None:
           self.leave(topic, connection)

       async def apresence(self, topic) -> Presence:
           return self.presence(topic)

       def broadcast(self, topic: str, envelope: Envelope) -> Message:
           envelope = self.validate_publication(topic, envelope)
           message = Message(topic, 0, envelope, time.time())
           self.store.fan_out(topic, message.as_dict())
           return message

       def announce_presence(self, topic: str) -> None:
           announce(self, topic)

       def close(self) -> None:
           self.presence_schedule.close()
           super().close()

The async twins call the synchronous methods, which suits a store that only touches memory, and a networked store awaits its own asynchronous client there instead.
``isinstance(broker, PresenceBroker)`` holds only once every method of the protocol exists, and a stream refuses presence on a broker without them.
The store methods above are the part a project writes, and each has to prune expired records and count each member once.
``Presence.count`` is the number of distinct members plus every connection without a member, and the list holds at most ``presence_limits.size`` of them.

A subclass of ``RedisBroker`` inherits presence whole.
An override of ``announce_presence`` observes or reroutes the snapshots the schedule publishes, and one of ``aannounce_presence`` those ``aclose`` flushes.
An override of ``topic_key`` has to return a distinct key for the kinds ``presence``, ``members``, ``window``, ``identified``, ``attendees``, ``holders``, ``state``, and ``order`` too, all under one hash tag, since the scripts touch them together.

Without these methods a stream that passes ``presence`` fails to start with ``ImproperlyConfigured``, and ``presence()`` and ``apresence()`` raise it too.
With an explicit ``REALTIME['PRESENCE']`` setting, ``manage.py check`` warns with :checkcode:`next.realtime.W004` that the broker keeps no presence.

Reach Redis another way
~~~~~~~~~~~~~~~~~~~~~~~

``RedisBroker`` needs the ``broker`` extra, which installs ``redis`` 8 or newer.
It builds every client through ``create_client(url, options, *, asynchronous)``.
``options`` holds the merged ``CLIENT`` keywords, ``decode_responses`` forced on, and an override passes them on to whatever it builds.
``topic_key(kind, topic)`` names every key of a topic.
The kinds are ``seq`` for the counter and ``log`` for the replay log, and the presence kinds are listed in `Add presence`_.

The subclass below reaches the primary through Sentinel and names its keys without the hash tag.

.. code-block:: python
   :caption: realtime/brokers.py

   from collections.abc import Mapping

   from redis.asyncio.sentinel import Sentinel as AsyncSentinel
   from redis.sentinel import Sentinel

   from next.conf.shapes import Shape, text
   from next.realtime import RedisBroker

   def addresses(value: object) -> bool:
       return isinstance(value, list | tuple) and all(len(pair) == 2 for pair in value)

   class SentinelBroker(RedisBroker):
       """Reach the Redis primary through Sentinel under the untagged key names."""

       option_section = RedisBroker.option_section | {
           "SENTINELS": Shape(addresses, "a list of host and port pairs"),
           "SERVICE": Shape(text, "the name of a monitored primary"),
       }

       def create_client(
           self, url: str, options: Mapping[str, object], *, asynchronous: bool
       ) -> object:
           del url
           sentinels = [tuple(address) for address in self.options["SENTINELS"]]
           service = str(self.options["SERVICE"])
           if asynchronous:
               return AsyncSentinel(sentinels).master_for(service, **options)
           return Sentinel(sentinels).master_for(service, **options)

       def topic_key(self, kind: str, topic: str) -> str:
           prefix = str(self.options.get("PREFIX", "next")).rstrip(":")
           return f"{prefix}:{kind}:{topic}"

The default ``topic_key`` returns ``<PREFIX>:seq:{<topic>}`` and ``<PREFIX>:log:{<topic>}``.
The braces are a Redis Cluster hash tag that keeps the keys of a topic in one slot, since the publish script and the replay script touch them together.
The override drops the tag.
That suits a single primary behind Sentinel and breaks the script on Cluster.
An override for Cluster keeps ``{<topic>}`` in every key and returns a distinct key per ``kind``.
The broker refuses a ``PREFIX`` with ``{`` or ``}`` when it is created, since a brace would move the tag off the topic name.

The broker calls ``create_client`` twice per process and per event loop, once for commands and once for streams, and the stream call carries ``SUBSCRIBE_MAX_CONNECTIONS`` as ``max_connections`` when it is set.
The streams of one event loop share one connection of the stream pool through the hub feed, and each blocking stream outside a loop holds one of its own, so size ``SUBSCRIBE_MAX_CONNECTIONS`` for the event loops and blocking streams of a process.
The ``200`` in the registration below is an example value to size from measurement, see :ref:`deployment-capacity`.
An exhausted pool ends the stream with ``BrokerConnectionError``, see :ref:`ref-realtime` for the warning it logs.

Register the backend
~~~~~~~~~~~~~~~~~~~~

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "REALTIME": {
           "BROKER": {
               "BACKEND": "realtime.brokers.SentinelBroker",
               "OPTIONS": {
                   "PREFIX": "myapp:realtime",
                   "SENTINELS": [
                       ["sentinel-1.internal", 26379],
                       ["sentinel-2.internal", 26379],
                   ],
                   "SERVICE": "realtime",
                   "CLIENT": {"max_connections": 50},
                   "SUBSCRIBE_MAX_CONNECTIONS": 200,
               },
           },
           "REPLAY": {"SIZE": 100, "TTL": 300},
       },
   }

``option_section`` adds the two keys to the ones ``RedisBroker`` reads, so ``manage.py check`` and the constructor refuse a wrong value of either, and a mistyped key is reported as :checkcode:`next.conf.E001`.
A subclass that leaves the attribute alone has only the keys of ``RedisBroker`` checked and none reported as unknown.
A missing ``SENTINELS`` or ``SERVICE`` raises ``KeyError`` when the broker is created, unless the subclass overrides ``check_options`` to report it.
A publisher outside Django passes ``replay={"SIZE": 100, "TTL": 300}`` to the constructor, which then reads no replay setting.

.. _howto-write-a-broker-backend-tests:

Test the broker against the contract
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``next.testing`` ships no contract suite for a third-party broker, so the project keeps the module below beside its class.
It holds one test per rule of the contract and runs under ``pytest-django``, since the broker reads the ``REALTIME`` settings.
The ``broker`` fixture is parametrized over the entries of ``HARNESSES``, so a second broker class joins the suite with one more factory.

A harness pairs the broker with the ``restart`` and ``cut`` hooks the project writes for its store.
``restart`` forgets the counter of a topic, as a broker restart or an evicted key does, and ``cut`` drops the transport.
The ``forget_counter`` and ``disconnect`` store methods below stand for whatever does that in the project's store.

.. code-block:: python
   :caption: realtime/tests/test_brokers.py

   import itertools
   import re
   import time
   from collections.abc import Callable, Iterator
   from dataclasses import dataclass

   import pytest
   from realtime.brokers import PresenceQueueBroker

   from next.partial import Envelope, Patches
   from next.realtime import BrokerConnectionError, Message, Position
   from next.realtime.replay import INCOMPLETE, replay_window

   EPOCH = re.compile(r"[0-9a-f]{16}")

   @dataclass(frozen=True)
   class Harness:
       broker: PresenceQueueBroker
       restart: Callable[[str], None]
       cut: Callable[[], None]

   def queue_harness() -> Harness:
       broker = PresenceQueueBroker({"OPTIONS": {}})
       return Harness(broker, broker.store.forget_counter, broker.store.disconnect)

   HARNESSES = [queue_harness]

   @pytest.fixture(params=HARNESSES, ids=lambda factory: factory.__name__)
   def harness(request: pytest.FixtureRequest) -> Iterator[Harness]:
       built = request.param()
       yield built
       built.broker.close()

   @pytest.fixture
   def broker(harness: Harness) -> PresenceQueueBroker:
       return harness.broker

   def refresh() -> Envelope:
       return Patches(None).refresh(zone="score").envelope()

   def received(messages: Iterator[Message | None], count: int) -> list[int]:
       seqs: list[int] = []
       for message in itertools.islice(messages, 100):
           if message is not None:
               seqs.append(message.seq)
           if len(seqs) == count:
               break
       return seqs

   def test_each_topic_counts_from_one(broker: PresenceQueueBroker) -> None:
       first = broker.publish("room:1", refresh())
       other = broker.publish("room:2", refresh())
       second = broker.publish("room:1", refresh())
       assert (first.seq, other.seq, second.seq) == (1, 1, 2)
       assert broker.positions(["room:1", "room:2"]) == {
           "room:1": Position(first.epoch, 2),
           "room:2": Position(other.epoch, 1),
       }

   def test_an_unpublished_topic_reports_the_empty_position(broker: PresenceQueueBroker) -> None:
       assert broker.positions(["room:9"]) == {"room:9": Position("", 0)}

   def test_a_gap_skips_ahead_within_an_epoch(broker: PresenceQueueBroker) -> None:
       first = broker.publish("room:1", refresh(), gap=3)
       later = broker.publish("room:1", refresh(), gap=2)
       assert (first.seq, later.seq) == (1, 4)

   def test_a_restarted_counter_draws_a_new_epoch(harness: Harness) -> None:
       first = harness.broker.publish("room:1", refresh())
       harness.restart("room:1")
       again = harness.broker.publish("room:1", refresh())
       assert again.seq == 1
       assert again.epoch != first.epoch

   def test_an_epoch_is_sixteen_hex_digits(broker: PresenceQueueBroker) -> None:
       assert EPOCH.fullmatch(broker.publish("room:1", refresh()).epoch)

   def test_a_subscription_receives_in_order(broker: PresenceQueueBroker) -> None:
       with broker.subscribe(["room:1"], timeout=0.05) as messages:
           assert next(messages) is None
           broker.publish("room:1", refresh())
           broker.publish("room:1", refresh())
           assert received(messages, 2) == [1, 2]

   def test_replay_returns_the_logged_tail(broker: PresenceQueueBroker) -> None:
       first = broker.publish("room:1", refresh())
       broker.publish("room:1", refresh())
       broker.publish("room:1", refresh())
       replay = broker.replay("room:1", Position(first.epoch, 1))
       assert replay.complete
       assert [message.seq for message in replay.messages] == [2, 3]

   def test_replay_reports_a_gap_it_cannot_close(broker: PresenceQueueBroker) -> None:
       first = broker.publish("room:1", refresh())
       broker.publish("room:1", refresh(), gap=1)
       assert broker.replay("room:1", Position(first.epoch, 1)) == INCOMPLETE
       assert broker.replay("room:1", Position("0" * 16, 1)) == INCOMPLETE
       assert broker.replay("room:1", Position(first.epoch, 9)) == INCOMPLETE
       size, _ = replay_window()
       for _ in range(size + 1):
           broker.publish("room:1", refresh())
       assert broker.replay("room:1", Position(first.epoch, 3)) == INCOMPLETE

   def test_a_lost_transport_raises_broker_connection_error(harness: Harness) -> None:
       harness.cut()
       with pytest.raises(BrokerConnectionError):
           harness.broker.publish("room:1", refresh())
       with pytest.raises(BrokerConnectionError), harness.broker.subscribe(["room:1"], timeout=0.05) as messages:
           next(messages)
       with pytest.raises(BrokerConnectionError):
           harness.broker.replay("room:1", Position("", 0))

   def test_presence_counts_a_member_once_and_expires_a_silent_connection(broker: PresenceQueueBroker) -> None:
       broker.join("room:1", "tab-a", {"id": "7"}, 30)
       broker.join("room:1", "tab-b", {"id": "7"}, 30)
       broker.join("room:1", "tab-c", None, 0.05)
       assert broker.presence("room:1").count == 2
       time.sleep(0.1)
       assert broker.presence("room:1").count == 1

``memory_broker`` and ``capture_published`` of :doc:`/content/ref/testing` cover the page side, where a test asserts what a view published rather than how a broker numbered it.

Verification
------------

Run ``uv run python manage.py check`` and confirm it reports neither :checkcode:`next.realtime.E008` for the class, nor :checkcode:`next.realtime.W003` for the replay window, nor :checkcode:`next.realtime.W004` for the presence limits.

Open a single-topic stream page with an old cursor in ``Last-Event-ID``, for example with ``curl -N -H "Last-Event-ID: <epoch>:<seq>"`` and the session cookie of a signed-in user.
The messages after that cursor arrive with their ``id:`` lines before ``next-hello``, and a cursor the log cannot cover yields ``next-hello`` alone.

See also
--------

.. seealso::

   :doc:`/content/ref/realtime` for the broker contract, the replay order, and the SSE event ids.
   :doc:`/content/howto/fan-out-across-processes-with-redis` for the stock Redis setup.
   :doc:`/content/topics/realtime` for the delivery guarantees replay works within and the page side of presence.
