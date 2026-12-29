"""The startup wiring of form actions and the ports the pages read them by."""

from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.core.signals import request_started

from next.identity import mark_signing
from next.manifest import Bind, Manifest
from next.ports import action_owners_slot, form_routes_slot

from . import checks, codes, signals
from .autodiscover import declare_before_request
from .manager import form_action_manager
from .nodes import FormNode, form_reads
from .ports import ActionOwnersImpl


manifest = Manifest(
    "forms",
    ports=(
        Bind(action_owners_slot, ActionOwnersImpl()),
        Bind(form_routes_slot, form_action_manager),
    ),
    connects=(
        (request_started, declare_before_request),
        (user_logged_in, mark_signing),
        (user_logged_out, mark_signing),
    ),
    reads=((FormNode, form_reads),),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
