from django.core.exceptions import ValidationError
from django.db import transaction

from kanban.models import Board, Card, Column


WIP_LIMIT_REACHED = "Column has reached its WIP limit."


def move_card(card: Card, target_column: Column, target_position: int) -> Card:
    """Detach the card and re-insert it at the requested slot, renumbering both."""
    with transaction.atomic():
        source_column = card.column
        siblings = list(
            source_column.cards.exclude(pk=card.pk).order_by("position", "id")
        )
        for index, sibling in enumerate(siblings):
            if sibling.position != index:
                sibling.position = index
                sibling.save(update_fields=["position"])
        targets = list(
            target_column.cards.exclude(pk=card.pk).order_by("position", "id")
        )
        position = min(target_position, len(targets))
        targets.insert(position, card)
        for index, sibling in enumerate(targets):
            if sibling.pk == card.pk:
                card.column = target_column
                card.position = index
                card.save(update_fields=["column", "position"])
            elif sibling.position != index:
                sibling.position = index
                sibling.save(update_fields=["position"])
    return card


def create_card(column: Column, *, title: str, body: str) -> Card:
    """Append a card at the tail of `column` under a row lock, refusing a full one."""
    with transaction.atomic():
        locked = Column.objects.select_for_update().get(pk=column.pk)
        if locked.is_full():
            raise ValidationError(WIP_LIMIT_REACHED, code="wip_limit")
        return Card.objects.create(
            column=locked, title=title, body=body, position=locked.cards.count()
        )


def add_column(board: Board, *, title: str, wip_limit: int | None) -> Column:
    """Append a column to `board` at the next free position."""
    return board.columns.create(
        title=title, position=board.columns.count(), wip_limit=wip_limit
    )


def rename_board(board: Board, *, title: str) -> Board:
    """Give `board` a new title, leaving its slug as it is."""
    board.title = title
    board.save()
    return board


def set_archived(board: Board, *, archived: bool) -> Board:
    """Archive `board` or bring it back."""
    board.archived = archived
    board.save()
    return board
