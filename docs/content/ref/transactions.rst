.. _ref-transactions:

Transactions reference
======================

Module summary
--------------

``next.transactions`` is the package of the transaction rule of next.dj views and the lazy savepoint an error boundary guards its subtree with.
The ``TRANSACTIONS`` scope is in :doc:`settings`, and :doc:`/content/howto/run-a-page-in-a-transaction` walks through a page in a transaction.

Public API
----------

A view that opens the transaction itself names it with ``atomic_scope(request, kind, override)``, opens it with ``request_atomic(scope)``, and applies ``skip_atomic_requests`` to its final callable so ``ATOMIC_REQUESTS`` leaves it alone, see :doc:`/content/howto/write-a-form-action-backend`.

.. autoclass:: next.transactions.AtomicOverride

.. autoclass:: next.transactions.AtomicScope

.. autofunction:: next.transactions.atomic_scope

.. autofunction:: next.transactions.request_atomic

.. autofunction:: next.transactions.skip_atomic_requests

.. autofunction:: next.transactions.on_commit

.. autofunction:: next.transactions.on_rollback

``on_rollback`` belongs to the code of a form action, see :ref:`topics-forms-actions-on-rollback` for the outcomes that run its hooks and those that do not.
It works in a page that opens a transaction too, a ``render()`` that answers a POST for one, and runs its hooks when the page raises.
A failure an ``error.djx`` contains runs the hooks of the failed part, once the transaction is over.
In any other code, a deferred component or page boundary included, it raises :class:`~django.db.transaction.TransactionManagementError`.

.. autofunction:: next.transactions.block_hooks

``block`` is the context manager that opens the transaction, as ``request_atomic(scope)`` returns it.
``failed`` receives the hook, the database alias whose commit ran it or ``None`` for a rollback hook, and the exception.
Without ``failed`` a hook that raises is logged alone, as in a page.
The ``with`` statement yields an object whose ``undone`` tells after the block whether the work of the block is gone.
It is true after an exception, a failed commit, and a block that ends while its transaction is marked for rollback, which raises nothing.
Only a custom form backend that runs the handler itself calls ``block_hooks``, see :doc:`/content/howto/write-a-form-action-backend`.
The bundled dispatch already does, and sends ``action_hook_failed`` from ``failed``, see :doc:`signals`.

.. py:data:: next.transactions.AtomicMode

   ``True``, ``False``, or ``"writes"``, the mode of every transaction choice.
   ``page.transaction()``, ``@action(atomic=...)``, ``Meta.atomic`` on a form class, and ``AtomicOverride.atomic`` take it, and ``TRANSACTIONS["SAFE"]`` and ``TRANSACTIONS["UNSAFE"]`` take it or ``"auto"``.
   ``True`` opens the transaction on entry, before any statement, ``"writes"`` opens it right before the first write or ``next.transactions.on_commit`` hook on each alias, and ``False`` opens none.
   Once open, the transaction lasts until the view returns, a call to another service included, so its row locks and its connection are held for all of that time.

.. py:data:: next.transactions.TransactionRule

   The callable ``TRANSACTIONS["RULE"]`` names, taking the ``HttpRequest`` and the ``RequestKind`` of ``next.requests`` and returning either the iterable of database aliases to wrap on entry or an ``AtomicOverride`` that names the mode and the aliases.

Boundary savepoints
-------------------

Inside a transaction an error boundary guards its subtree with a :func:`~django.db.transaction.atomic` block, and in autocommit it opens none.
The outermost boundary on a connection enters that block as the boundary opens, and a boundary inside it enters its own before its first write.
In a ``"writes"`` view whose transaction has not opened yet, the outermost boundary waits for the first write too.
Django nests that block like any other, so a rollback of the subtree drops the :func:`~django.db.transaction.on_commit` hooks registered after the block opened, as a rolled back ``atomic`` block does.
The block has caveats that follow from the transaction a request is in.

In a ``"writes"`` view still waiting for its first write, a write in an atomic block commits with that block, not with the subtree.
A durable block opened once the subtree entered its block raises the ``RuntimeError`` Django raises for a nested durable block.
Under Django's ``TestCase`` the subtree's block carries the test case mark of the block below it, so a durable block nests in it wherever it nests in the test case alone.
A hook registered with Django's ``on_commit`` before the subtree's block opened belongs to the transaction around the subtree, or runs at once in a view still waiting to open one, while ``next.transactions.on_commit`` enters the subtree's block first, so its hook goes with the subtree.
An inner boundary whose first write runs inside a foreign ``atomic(savepoint=False)`` block takes no savepoint of its own and hands its rollback to the boundary above.
Django opens such a block in ``bulk_create``, ``bulk_update``, a cascading delete, and the save of a multi-table inherited model, among others.
An ORM write that fails outside an ``atomic`` block of its own dooms the block of its subtree, so a subtree that catches the error still loses its writes.

Checks
------

:checkcode:`next.transactions.E001` reports a ``page.transaction()`` outside a ``page.py`` or an action ``atomic`` value that applies nothing.
:checkcode:`next.transactions.W001` reports an alias whose ``ATOMIC_REQUESTS`` a ``TRANSACTIONS`` choice overrides.
:checkcode:`next.transactions.W002` reports an alias of ``TRANSACTIONS["ALIASES"]`` that ``DATABASES`` does not declare.
See :doc:`system-checks` for the full condition of each.

See also
--------

.. seealso::

   :doc:`boundaries` for the error boundary that takes the savepoint.
   :doc:`pages` for ``page.transaction()``.
   :doc:`views` for the ``RequestKind`` a transaction rule receives.
   :doc:`/content/howto/write-a-form-action-backend` for a view that opens the transaction itself.
