from typing import ClassVar

from django import forms as django_forms
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.db.models import QuerySet
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)

from kanban.deps import CARD_PARAM, DCard
from kanban.models import Board, Card, Column
from kanban.services import (
    ColumnFullError,
    add_column,
    create_card,
    move_card,
    rename_board,
    set_archived,
)
from kanban.snapshots import board_snapshot
from next.deps import Depends, DObject
from next.forms import ComponentWidget, Form, ModelForm
from next.partial import Patches, is_partial_request
from next.urls import page_reverse, with_query


BOARD_PAGE = "board/[int:board]"
BOARD_SETTINGS_PAGE = "board/[int:board]/settings"
WIP_LIMIT_REACHED = "Column has reached its WIP limit."


class MoveCardForm(Form):
    """Move a card to a target column at a chosen position.

    The target column is narrowed to the moved card's own board.
    """

    target_column = django_forms.ModelChoiceField(
        queryset=Column.objects.none(), widget=django_forms.HiddenInput
    )
    target_position = django_forms.IntegerField(
        min_value=0, widget=django_forms.HiddenInput
    )

    class Meta:
        transport = "any"
        public = True

    def __init__(
        self, *args: object, targets: QuerySet[Column] | None = None, **kwargs: object
    ) -> None:
        """Offer `targets` as the columns the card may land in, none without them."""
        super().__init__(*args, **kwargs)
        if targets is not None:
            self.fields["target_column"].queryset = targets

    @classmethod
    def get_form_kwargs(
        cls,
        request: HttpRequest,
        user: AbstractBaseUser | AnonymousUser = Depends("scope"),
    ) -> dict[str, object]:
        """Hand the constructor the columns of the visible board the card sits on."""
        card_pk = request.POST.get(CARD_PARAM, "")
        visible = Board.objects.visible_to(user)
        is_pk = card_pk.isascii() and card_pk.isdigit()
        boards = visible.filter(columns__cards=card_pk) if is_pk else visible.none()
        targets = Column.objects.filter(board__in=boards)
        return {**super().get_form_kwargs(request), "targets": targets}

    def on_valid(self, request: HttpRequest, card: DCard[Card]) -> HttpResponse:
        """Move the card, answering the island with the board it now reads."""
        target_column = self.cleaned_data["target_column"]
        move_card(card, target_column, self.cleaned_data["target_position"])
        if is_partial_request(request):
            snapshot = board_snapshot(target_column.board)
            return Patches(request).context(board=snapshot).response()
        return HttpResponseRedirect(
            with_query(
                page_reverse(BOARD_PAGE, board=target_column.board_id), moved=card.pk
            )
        )


class CreateCardForm(Form):
    """Create a card at the tail of a column subject to its WIP limit."""

    column = django_forms.ModelChoiceField(
        queryset=Column.objects.none(), widget=django_forms.HiddenInput
    )
    title = django_forms.CharField(max_length=200, widget=ComponentWidget("input"))
    body = django_forms.CharField(
        required=False, widget=ComponentWidget("textarea", rows=4)
    )

    class Meta:
        public = True

    def __init__(
        self, *args: object, columns: QuerySet[Column] | None = None, **kwargs: object
    ) -> None:
        """Offer `columns` as the columns a card may land in, none without them."""
        super().__init__(*args, **kwargs)
        if columns is not None:
            self.fields["column"].queryset = columns

    @classmethod
    def get_form_kwargs(
        cls,
        request: HttpRequest,
        user: AbstractBaseUser | AnonymousUser = Depends("scope"),
    ) -> dict[str, object]:
        """Hand the constructor the columns of every board the visitor may see."""
        columns = Column.objects.filter(board__in=Board.objects.visible_to(user))
        return {**super().get_form_kwargs(request), "columns": columns}

    def clean(self) -> dict[str, object]:
        """Reject creation when the column is at its WIP limit.

        Best effort, the authoritative check runs in `create_card` under a row lock.
        """
        cleaned = super().clean() or {}
        column = cleaned.get("column")
        if column is not None and column.is_full():
            raise django_forms.ValidationError(WIP_LIMIT_REACHED)
        return cleaned

    def on_valid(self, request: HttpRequest) -> HttpResponse:
        """Append the card through the service, which rechecks the limit under lock."""
        column = self.cleaned_data["column"]
        try:
            card = create_card(
                column,
                title=self.cleaned_data["title"],
                body=self.cleaned_data.get("body", ""),
            )
        except ColumnFullError:
            return HttpResponseBadRequest(
                WIP_LIMIT_REACHED, content_type="text/plain; charset=utf-8"
            )
        # The redirect names the new row as move_card does, so a fetch learns the id.
        return HttpResponseRedirect(
            with_query(page_reverse(BOARD_PAGE, board=column.board_id), created=card.pk)
        )


class CreateColumnForm(Form):
    """Append a new column to the board whose settings page posted the form."""

    title = django_forms.CharField(max_length=120, widget=ComponentWidget("input"))
    wip_limit = django_forms.IntegerField(
        required=False, min_value=1, widget=ComponentWidget("input", type="number")
    )

    class Meta:
        public = True

    def on_valid(
        self, request: HttpRequest, board: DObject[Board]
    ) -> HttpResponseRedirect:
        """Append a column to the board through the service."""
        add_column(
            board,
            title=self.cleaned_data["title"],
            wip_limit=self.cleaned_data.get("wip_limit"),
        )
        return HttpResponseRedirect(page_reverse(BOARD_SETTINGS_PAGE, board=board.pk))


class BoardSettingsForm(ModelForm):
    """Base of the board settings forms, abstract so it registers no action itself."""

    class Meta:
        abstract = True
        public = True

    @classmethod
    def get_initial(cls, board: DObject[Board]) -> Board:
        """Bind the board the settings page names, loaded through `visible_to`."""
        return board


class RenameBoardForm(BoardSettingsForm):
    """Rename a board, preserving its slug."""

    class Meta:
        model = Board
        fields: ClassVar = ["title"]

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Rename the board through the service and return to settings."""
        rename_board(self.instance, title=self.cleaned_data["title"])
        return HttpResponseRedirect(
            page_reverse(BOARD_SETTINGS_PAGE, board=self.instance.pk)
        )


class ArchiveBoardForm(BoardSettingsForm):
    """Toggle the archived flag on a board."""

    class Meta:
        model = Board
        fields: ClassVar = ["archived"]

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Set the archived flag through the service and redirect."""
        set_archived(self.instance, archived=self.cleaned_data["archived"])
        if self.instance.archived:
            return HttpResponseRedirect(page_reverse())
        return HttpResponseRedirect(
            page_reverse(BOARD_SETTINGS_PAGE, board=self.instance.pk)
        )


class SignInForm(Form):
    """Sign a demo member in, so the board can name who is watching it."""

    username = django_forms.CharField(max_length=150, widget=ComponentWidget("input"))
    password = django_forms.CharField(widget=ComponentWidget("input", type="password"))

    class Meta:
        public = True

    def clean(self) -> dict[str, object]:
        """Reject a username and password pair that names no active account."""
        cleaned = super().clean() or {}
        self.user = authenticate(
            username=cleaned.get("username"), password=cleaned.get("password")
        )
        if self.user is None:
            msg = "Unknown username or password."
            raise django_forms.ValidationError(msg)
        return cleaned

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Start the session and go back to the board list."""
        login(request, self.user)
        return HttpResponseRedirect(page_reverse())


class SignOutForm(Form):
    """End the session of the signed-in member."""

    class Meta:
        login_required = True

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Log out and go back to the board list."""
        logout(request)
        return HttpResponseRedirect(page_reverse())
