"""Exceptions the partial pipeline raises when a caller breaks a wire contract."""

from typing import TYPE_CHECKING, ClassVar

from django.core.exceptions import DisallowedRedirect, PermissionDenied


if TYPE_CHECKING:
    from pathlib import Path


class UnknownZoneError(LookupError):
    """Raised when a partial request names a zone the page does not declare.

    The unified view turns it into a 400 whose message names the declared zones.
    """

    def __init__(self, zone_name: str, declared: tuple[str, ...] = ()) -> None:
        """Store the unknown zone name and the declared zone names available."""
        self.zone_name = zone_name
        self.declared = declared
        if declared:
            names = ", ".join(repr(name) for name in declared)
            message = f'Unknown zone "{zone_name}". Declared zones: {names}.'
        else:
            message = f'Unknown zone "{zone_name}".'
        super().__init__(message)


class UndeclaredReadError(RuntimeError):
    """Raised when a zone render reads a key whose callable its reads left out.

    A node in the zone reads more than its class declares, which loud failures surface.
    """

    def __init__(self, key: str, zones: tuple[str, ...], step: str) -> None:
        """Store the key, the zones of the render and the callable providing the key."""
        self.key = key
        self.zones = zones
        self.step = step
        names = ", ".join(f'"{zone}"' for zone in zones)
        super().__init__(
            f'A render of zone {names} reads "{key}", which the context callable '
            f"{step} provides, yet no node of the zone declares that read, so the "
            "render left the callable out. Declare the reads of the tag with "
            "register_node_reads."
        )


class OriginUnavailableError(RuntimeError):
    """Raised when an operation needs a page origin the request cannot supply."""

    def __init__(
        self,
        message: str = (
            "This render helper needs a request-bound builder whose page origin "
            "resolves to a page. A stream or background builder has no page origin "
            "and does not resolve to a page. Build a refresh or event patch instead."
        ),
    ) -> None:
        """Explain why the request origin is unavailable to the operation."""
        super().__init__(message)


class RelativeHrefError(OriginUnavailableError):
    """Raised when a navigation sink takes a relative href on a request naming no page.

    An unsafe request without a posted origin has only the action endpoint as its URL.
    """

    def __init__(self, href: str) -> None:
        """Store the relative href and name it in the message."""
        self.href = href
        super().__init__(
            f'href "{href}" is relative and the request names no origin page to '
            "resolve it against, pass an absolute path."
        )


class UnknownPatchOpError(LookupError):
    """Raised when the builder is asked to emit an unregistered verb.

    A verb named only at runtime escapes every check, so this guard is the last one.
    """

    def __init__(self, name: str) -> None:
        """Store the unknown verb name and build a readable message."""
        self.name = name
        super().__init__(
            f'Patch op "{name}" is not registered. Register it with '
            "register_patch_op() before emitting it."
        )


class PatchValueError(ValueError):
    """Raised when a `Patches` method is given a value the envelope cannot carry.

    The call raises rather than the response, so the traceback names the author's line.
    """

    template: ClassVar[str] = (
        "{where} got a value JSON cannot carry. {reason}. {advice}"
    )

    def __init__(self, where: str, reason: object, advice: str = "") -> None:
        """Store the argument as the call names it and why it was refused.

        `advice` closes the message, as no setting reaches a value the framework writes.
        """
        self.where = where
        self.reason = reason
        super().__init__(
            self.template.format(
                where=where, reason=str(reason).rstrip("."), advice=advice
            )
        )


class PatchArgumentError(PatchValueError):
    """Raised when an argument of a `Patches` method is of the wrong kind.

    Its `reason` says what the argument takes, as no serializer would help.
    """

    template = "{where} takes {reason}."


class ReservedPatchKeyError(ValueError):
    """Raised when a custom op payload names a structural wire key.

    The `op`, `target`, and `html` keys carry the patch structure.
    """

    def __init__(self, op: str, reserved: frozenset[str]) -> None:
        """Store the offending verb and the reserved keys it collided with."""
        self.op = op
        self.keys = reserved
        names = ", ".join(sorted(reserved))
        super().__init__(
            f'Patch op "{op}" payload names the reserved wire key(s) {names}. '
            "Use a different payload key, op/target/html are structural."
        )


class BuiltinPatchOpError(ValueError):
    """Raised when `register_patch_op` or the generic `op()` channel names a built-in.

    A built-in verb owns typed wire keys and travels only through its typed builder.
    """

    def __init__(self, name: str) -> None:
        """Store the built-in verb name and build a readable message."""
        self.name = name
        super().__init__(
            f'Patch op "{name}" is built in. Emit it through its typed Patches '
            "method, and register a custom verb under a different name."
        )


class ReservedEventNameError(ValueError):
    """Raised when `event()` names a framework-owned client-bus event.

    Events `ready`, `context-updated` and prefixes `partial:`/`next:` are reserved.
    """

    def __init__(self, name: str) -> None:
        """Store the reserved name and build a readable message."""
        self.name = name
        super().__init__(
            f'Event name "{name}" is reserved by the framework client bus. '
            "Use your own application event name instead."
        )


class ForeignPageNotAuthorizedError(PermissionDenied):
    """Raised when a zone morph names a page that denies the request.

    A handler that lets it propagate answers 403, as the action may already have run.
    """

    def __init__(self, page_path: "Path", status_code: int) -> None:
        """Store the page path and the short-circuit status code."""
        self.page_path = page_path
        self.status_code = status_code
        super().__init__(
            f"Page {page_path} did not authorize a zone morph, its body "
            f"resolution short-circuited with status {status_code}. The zone "
            "of a page whose view never ran is rendered only when that page "
            "would have served the request."
        )


class DynamicForeignPageError(ValueError):
    """Raised when an OOB morph names a foreign page with a `render()` body.

    A `render()` body never reaches the composed-template cache, so it has no source.
    """

    def __init__(self, page_path: "Path") -> None:
        """Store the page path and build a readable message."""
        self.page_path = page_path
        super().__init__(
            f"Page {page_path} resolves a dynamic render() body, which has no "
            "zone to morph out of band. A foreign zone morph needs a page "
            "whose body is a static template."
        )


class UnknownContextNameError(LookupError):
    """Raised when `context()` names a value that is not a serialize provider.

    Only names of registered `serialize=True` providers may travel in a context patch.
    """

    def __init__(self, name: str, available: tuple[str, ...] = ()) -> None:
        """Store the rejected name and the available serialize provider names."""
        self.name = name
        self.available = available
        message = (
            f'Context name "{name}" is not a registered serialize=True '
            "provider on the origin page. Mark its @context provider "
            "serialize=True or drop it from the patch."
        )
        if available:
            names = ", ".join(repr(provider) for provider in available)
            message = f"{message} Available serialize providers: {names}."
        super().__init__(message)


class ReservedContextKeyError(ValueError):
    """Raised when `context()` names a key the init payload owns.

    Such a patch would leave the client store disagreeing with the page it patches.
    """

    def __init__(self, reserved: frozenset[str]) -> None:
        """Store the reserved keys the call collided with."""
        self.keys = reserved
        names = ", ".join(sorted(reserved))
        super().__init__(
            f"Context patch names the reserved init-payload key(s) {names}. "
            "The framework owns those keys on every render, rename the "
            "serialize provider instead."
        )


class UnknownDedupeError(ValueError):
    """Raised when a merge op names a dedupe strategy the client cannot apply.

    The client keys a merge row by `data-next-key` then `id`, its only meaningful pair.
    """

    def __init__(self, dedupe: str) -> None:
        """Store the rejected dedupe value and build a readable message."""
        self.dedupe = dedupe
        super().__init__(
            f'Dedupe strategy "{dedupe}" is not supported, use "key" or "id".'
        )


class CrossSiteHrefError(ValueError):
    """Raised when a builder href sink names a cross-site URL.

    In-app sinks refuse it, and `redirect(external=True)` is the deliberate escape.
    """

    def __init__(self, href: str) -> None:
        """Store the rejected href and build a readable message."""
        self.href = href
        super().__init__(
            f'href "{href}" is not same-site, for a server-authored external '
            "destination use redirect(external=True)."
        )


class UnsafeHrefError(DisallowedRedirect, ValueError):
    """Raised when a visit off the site names an href that is no http or https URL.

    A browser following a Location never runs a `javascript:` URL but a visit would.
    """

    def __init__(self, href: str) -> None:
        """Store the rejected href and build a readable message."""
        self.href = href
        super().__init__(
            f'href "{href}" leaves the site, so it must be an http or https URL '
            "that names its host."
        )


class LayerHrefWithoutZoneError(ValueError):
    """Raised when a layer seeds an href but names no zone to load it into.

    The client fetch needs a zone to pull the fragment, else it opens an empty modal.
    """

    def __init__(self, href: str) -> None:
        """Store the rejected href and build a readable message."""
        self.href = href
        super().__init__(
            f'href "{href}" needs a zone to load into, name the page zone that '
            'receives the content, for example layer_open(href=..., zone="record").'
        )


__all__ = [
    "BuiltinPatchOpError",
    "CrossSiteHrefError",
    "DynamicForeignPageError",
    "ForeignPageNotAuthorizedError",
    "LayerHrefWithoutZoneError",
    "OriginUnavailableError",
    "PatchArgumentError",
    "PatchValueError",
    "RelativeHrefError",
    "ReservedContextKeyError",
    "ReservedEventNameError",
    "ReservedPatchKeyError",
    "UndeclaredReadError",
    "UnknownContextNameError",
    "UnknownDedupeError",
    "UnknownPatchOpError",
    "UnknownZoneError",
    "UnsafeHrefError",
]
