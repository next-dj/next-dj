from functools import partial

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction

from myapp.models import Item
from myapp.signals import item_created


def save_item(item: Item) -> Item:
    """Validate and store `item`, announcing a new one once the write commits.

    A receiver that mails or publishes must never act on a row a rollback takes back.
    """
    is_new = item._state.adding
    with transaction.atomic():
        item.full_clean()
        item.save()
        if is_new:
            announce = partial(
                item_created.send, sender=Item, item=item, user=item.owner
            )
            transaction.on_commit(announce)
    return item


def create_item(user: AbstractBaseUser, *, title: str) -> Item:
    """Create an item owned by `user` through `save_item`."""
    return save_item(Item(owner=user, title=title))


def rename_item(user: AbstractBaseUser, *, item_id: int, title: str) -> Item:
    """Rename an item `user` may see, raising `Item.DoesNotExist` for any other."""
    with transaction.atomic():
        item = Item.objects.visible_to(user).select_for_update().get(pk=item_id)
        item.title = title
        return save_item(item)
