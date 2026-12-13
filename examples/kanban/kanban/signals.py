import base64

from django import forms as django_forms
from django.dispatch import receiver
from django.http import HttpRequest
from next_dj_examples_shared.vite import dev_origin, prepend_dev_client

from kanban.realtime import board_pk, board_topic
from next.assets import AssetCollector, CollectedAsset
from next.assets.signals import collector_finalized
from next.forms.signals import action_dispatched
from next.partial import Patches
from next.realtime import TopicSocket, publish
from next.signals import stream_unsubscribed


BOARD_ACTIONS = {"move_card_form": "target_column", "create_card_form": "column"}


@receiver(action_dispatched)
def broadcast_board_change(
    *,
    action_name: str,
    form: django_forms.BaseForm | None,
    request: HttpRequest,
    **_: object,
) -> None:
    """Ask every other tab of the board to refresh it once the change commits.

    A refused card never dispatches, so the signal alone means a committed change.
    """
    field = BOARD_ACTIONS.get(action_name)
    if field is None or form is None:
        return
    column = form.cleaned_data[field]
    publish(board_topic(column.board_id), Patches(request).refresh(zone="board"))


@receiver(stream_unsubscribed, sender=TopicSocket)
def release_socket_drags(
    *, connection: TopicSocket, topics: tuple[str, ...], **_: object
) -> None:
    """Tell every board a closed socket watched to drop the cards it still held."""
    detail = {"from": connection.connection_id}
    for topic in topics:
        if board_pk(topic) is not None:
            event = Patches(None).event("board:released", detail)
            publish(topic, event, on_commit=False)


def _react_refresh_preamble(origin: str) -> CollectedAsset:
    """Return the module React Refresh needs installed before any jsx module runs."""
    code = (
        f'import RefreshRuntime from "{origin}/@react-refresh";'
        "RefreshRuntime.injectIntoGlobalHook(window);"
        "window.$RefreshReg$ = () => {};"
        "window.$RefreshSig$ = () => (type) => type;"
        "window.__vite_plugin_react_preamble_installed__ = true;"
    )
    encoded = base64.b64encode(code.encode()).decode()
    return CollectedAsset(url=f"data:text/javascript;base64,{encoded}", kind="module")


@receiver(collector_finalized)
def inject_vite_dev_assets(*, collector: AssetCollector, **_: object) -> None:
    """Put the React Refresh preamble and the Vite HMR client before jsx modules.

    Without a dev origin the page runs the built bundle and gets neither.
    """
    origin = dev_origin()
    prepend_dev_client(collector, origin, "jsx", _react_refresh_preamble(origin))
