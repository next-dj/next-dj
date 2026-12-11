.. _ref-transactions:

Transactions reference
======================

Module summary
--------------

``next.transactions`` is the package of the transaction rule of next.dj views and the lazy savepoint an error boundary guards its subtree with.
The ``TRANSACTIONS`` and ``BOUNDARIES`` scopes are in :doc:`settings`, and :doc:`/content/howto/run-a-page-in-a-transaction` walks through a page in a transaction.

Public API
----------

.. autoclass:: next.transactions.AtomicOverride

.. autoclass:: next.transactions.AtomicScope

.. autofunction:: next.transactions.atomic_scope

.. autofunction:: next.transactions.request_atomic

.. autofunction:: next.transactions.skip_atomic_requests

.. autofunction:: next.transactions.on_commit

.. py:data:: next.transactions.AtomicMode

   ``True``, ``False``, or ``"writes"``, the one vocabulary of every transaction choice.
   ``TRANSACTIONS["SAFE"]`` and ``TRANSACTIONS["UNSAFE"]``, ``page.transaction()``, ``@action(atomic=...)``, ``Meta.atomic`` on a form class, ``AtomicOverride.atomic``, and ``BOUNDARIES["ATOMIC"]`` all take it.
   For a view, ``True`` opens the transaction on entry, before any statement, ``"writes"`` opens it right before the first write or ``next.transactions.on_commit`` hook on each alias, and ``False`` opens none.
   Inside an error boundary that runs in autocommit, ``True`` opens the subtree's transaction before its first statement, ``"writes"`` before its first write, and ``False`` never.
   Inside a transaction every mode behaves alike.
   The outermost boundary on a connection takes its savepoint on entry, and a boundary inside it takes one before its first write.

.. py:data:: next.transactions.TransactionRule

   The callable ``TRANSACTIONS["RULE"]`` names, taking the ``HttpRequest`` and the ``RequestKind`` of ``next.requests`` and returning either the iterable of database aliases to wrap on entry or an ``AtomicOverride`` that names the mode and the aliases.

Boundary savepoints
-------------------

An error boundary guards its subtree with a :func:`~django.db.transaction.atomic` block.
Inside a transaction the outermost boundary on a connection enters that block as the boundary opens, and a boundary inside it enters its own before its first write.
In autocommit the block waits for the moment ``BOUNDARIES["ATOMIC"]`` names, so a subtree that runs no query costs no round trip.
Django nests that block like any other, so a rollback of the subtree drops the :func:`~django.db.transaction.on_commit` hooks registered after the block opened, as a rolled back ``atomic`` block does.
The block has caveats that follow from the transaction a request is in.

In autocommit, a write in an atomic block opened before the boundary's transaction commits with that block, not with the subtree.
A durable block opened once the subtree entered its block raises the ``RuntimeError`` Django raises for a nested durable block.
Under Django's ``TestCase`` the subtree's block carries the test case mark of the block below it, so a durable block nests in it wherever it nests in the test case alone.
A hook registered with Django's ``on_commit`` before the subtree's block opened belongs to the transaction around the subtree, or runs at once in autocommit, while ``next.transactions.on_commit`` enters the subtree's block first, so its hook goes with the subtree.
An inner boundary whose first write runs inside a foreign ``atomic(savepoint=False)`` block takes no savepoint of its own and hands its rollback to the boundary above.
Django opens such a block in ``bulk_create``, ``bulk_update``, a cascading delete, and the save of a multi-table inherited model, among others.
Once a write lands in the boundary's own transaction, a database error the subtree catches dooms that transaction.

See also
--------

.. seealso::

   :doc:`boundaries` for the error boundary that takes the savepoint.
   :doc:`pages` for ``page.transaction()``.
   :doc:`views` for the ``RequestKind`` a transaction rule receives.
