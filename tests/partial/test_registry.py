from pathlib import Path

import pytest
from django.template import Context
from django.template.base import Template
from django.test import RequestFactory

from next.partial import register_patch_op, zone_requested
from next.partial.errors import BuiltinPatchOpError
from next.partial.registry import (
    BUILTIN_OPS,
    PatchOpRegistry,
    ZoneInfo,
    patch_op_registry,
    zones_of,
)
from next.partial.signals import patch_op_registered, zone_registered
from next.partial.zone import ZoneOptions
from next.testing import capture_signals


_PAGE = Path("/srv/pages/page.py")


class TestBuiltinOps:
    """The registry seeds itself with the built-in protocol verbs."""

    def test_morph_is_builtin(self) -> None:
        assert "morph" in BUILTIN_OPS

    def test_core_verbs_present(self) -> None:
        for verb in ("replace", "inner", "remove", "event", "toast", "meta"):
            assert verb in BUILTIN_OPS

    def test_layer_verbs_present(self) -> None:
        assert "layer.open" in BUILTIN_OPS
        assert "layer.close" in BUILTIN_OPS

    def test_fresh_registry_knows_builtins(self) -> None:
        registry = PatchOpRegistry()
        assert all(verb in registry for verb in BUILTIN_OPS)
        assert registry.custom_names() == frozenset()


class TestRegisterPatchOp:
    """Registering a custom verb makes it known and announces it."""

    def test_register_makes_verb_known(self) -> None:
        registry = PatchOpRegistry()
        assert "confetti" not in registry
        registry.register("confetti")
        assert "confetti" in registry

    def test_register_emits_signal(self) -> None:
        with capture_signals(patch_op_registered) as recorded:
            PatchOpRegistry().register("confetti")
        assert len(recorded) == 1
        event = recorded.first_for(patch_op_registered)
        assert event.sender is PatchOpRegistry
        assert event.kwargs["name"] == "confetti"

    def test_register_records_the_name_with_no_receiver_connected(self) -> None:
        registry = PatchOpRegistry()
        registry.register("quiet")
        assert "quiet" in registry

    @pytest.mark.usefixtures("restored_op_registry")
    def test_facade_register_uses_global_registry(self) -> None:
        register_patch_op("spark")
        assert "spark" in patch_op_registry

    def test_custom_names_reports_what_the_project_registered(self) -> None:
        registry = PatchOpRegistry()
        registry.register("confetti")
        assert registry.custom_names() == frozenset({"confetti"})

    @pytest.mark.parametrize("verb", sorted(BUILTIN_OPS))
    def test_a_builtin_verb_is_refused_at_registration(self, verb: str) -> None:
        registry = PatchOpRegistry()
        version = registry.version
        with pytest.raises(BuiltinPatchOpError) as caught:
            registry.register(verb)
        assert caught.value.name == verb
        assert registry.custom_names() == frozenset()
        assert registry.version == version

    def test_clear_drops_every_custom_verb(self) -> None:
        registry = PatchOpRegistry()
        registry.register("confetti")
        registry.clear()
        assert "confetti" not in registry
        assert registry.custom_names() == frozenset()

    def test_reset_moves_the_version(self) -> None:
        registry = PatchOpRegistry()
        registry.register("confetti")
        version = registry.version
        registry.reset()
        assert registry.version > version
        assert registry.custom_names() == frozenset()

    def test_a_refused_builtin_sends_no_signal(self) -> None:
        with (
            capture_signals(patch_op_registered) as recorded,
            pytest.raises(BuiltinPatchOpError),
        ):
            PatchOpRegistry().register("meta")
        assert len(recorded) == 0

    @pytest.mark.usefixtures("restored_op_registry")
    def test_the_facade_refuses_a_builtin_verb(self) -> None:
        with pytest.raises(BuiltinPatchOpError, match='"morph" is built in'):
            register_patch_op("morph")
        assert "morph" not in patch_op_registry.custom_names()


class TestRegistryRecords:
    """The registry keeps a name index and a version behind the names it reports."""

    def test_a_fresh_registry_holds_nothing_at_a_version_of_its_own(self) -> None:
        registry = PatchOpRegistry()
        assert registry.custom_names() == frozenset()
        assert registry.version != PatchOpRegistry().version

    def test_custom_names_stays_an_unordered_frozenset(self) -> None:
        registry = PatchOpRegistry()
        registry.register("zeta")
        registry.register("alpha")
        assert registry.custom_names() == frozenset({"zeta", "alpha"})

    def test_a_new_verb_bumps_the_version(self) -> None:
        registry = PatchOpRegistry()
        seen = [registry.version]
        registry.register("confetti")
        seen.append(registry.version)
        registry.register("sparkle")
        seen.append(registry.version)
        assert seen == sorted(set(seen))

    def test_re_registering_a_held_verb_leaves_the_version_alone(self) -> None:
        # a reload re-runs every register() call, so a bump would drop consumer caches
        registry = PatchOpRegistry()
        registry.register("confetti")
        version = registry.version
        registry.register("confetti")
        assert registry.version == version

    def test_re_registering_a_held_verb_does_not_duplicate_it(self) -> None:
        registry = PatchOpRegistry()
        registry.register("confetti")
        registry.register("confetti")
        assert registry.custom_names() == frozenset({"confetti"})

    def test_re_registering_a_held_verb_still_announces_it(self) -> None:
        # the signal tells a late subscriber the verb exists, so a repeat call fires it
        registry = PatchOpRegistry()
        registry.register("confetti")
        with capture_signals(patch_op_registered) as recorded:
            registry.register("confetti")
        assert [event.kwargs["name"] for event in recorded] == ["confetti"]


def _zoned_template() -> Template:
    source = (
        'x {% zone "first" %}<p>{{ a }}</p>{% endzone %} '
        '{% zone "second" tag="tbody" reload="loading" %}'
        "body{% endzone %}"
    )
    return Template(source)


class TestZonesOf:
    """`zones_of` derives the named zones of a compiled template."""

    def test_indexes_zones_by_name(self) -> None:
        zones = zones_of(_zoned_template(), _PAGE)
        assert set(zones) == {"first", "second"}
        assert isinstance(zones["first"], ZoneInfo)

    def test_carries_tag_and_reload(self) -> None:
        zones = zones_of(_zoned_template(), _PAGE)
        assert zones["first"].tag == "div"
        assert zones["first"].options.reload == "keep"
        assert zones["second"].tag == "tbody"
        assert zones["second"].options.reload == "loading"

    def test_zone_info_carries_structured_options(self) -> None:
        zones = zones_of(_zoned_template(), _PAGE)
        assert zones["first"].options == ZoneOptions()
        assert zones["second"].options == ZoneOptions(tag="tbody", reload="loading")

    def test_zone_info_scalars_delegate_to_options(self) -> None:
        zones = zones_of(_zoned_template(), _PAGE)
        info = zones["second"]
        assert info.tag == info.options.tag

    def test_zone_info_options_carry_the_wrapper_attrs(self) -> None:
        template = Template('{% zone "z" poll="5s" %}b{% endzone %}')
        info = zones_of(template, _PAGE)["z"]
        assert info.options == ZoneOptions(poll=5000)
        assert info.options.fixed == ' data-next-poll="5000"'

    def test_empty_template_has_no_zones(self) -> None:
        assert zones_of(Template("plain {{ x }}"), _PAGE) == {}

    def test_memoised_per_object(self) -> None:
        template = _zoned_template()
        assert zones_of(template, _PAGE) is zones_of(template, _PAGE)

    def test_distinct_objects_get_distinct_entries(self) -> None:
        first = zones_of(_zoned_template(), _PAGE)
        second = zones_of(_zoned_template(), _PAGE)
        assert first is not second
        assert set(first) == set(second)

    def test_partial_renders_standalone(self) -> None:
        zones = zones_of(_zoned_template(), _PAGE)
        out = zones["first"].partial.render(Context({"a": "deep"}))
        assert out == "<p>deep</p>"


def _nested_template() -> Template:
    source = (
        '{% zone "outer" %}<p>{{ a }}</p>'
        '{% zone "inner" %}<b>{{ b }}</b>'
        '{% zone "deep" %}<i>{{ c }}</i>{% endzone %}'
        "{% endzone %}"
        "{% endzone %}"
    )
    return Template(source)


class TestZoneInfoNested:
    """`ZoneInfo.nested` names the zones declared inside the zone body."""

    def test_leaf_zone_has_no_nested_names(self) -> None:
        zones = zones_of(_nested_template(), _PAGE)
        assert zones["deep"].nested == frozenset()

    def test_zone_names_its_direct_child(self) -> None:
        zones = zones_of(_nested_template(), _PAGE)
        assert zones["inner"].nested == frozenset({"deep"})

    def test_nesting_is_transitive(self) -> None:
        zones = zones_of(_nested_template(), _PAGE)
        assert zones["outer"].nested == frozenset({"inner", "deep"})

    def test_plain_zone_map_carries_empty_nested(self) -> None:
        zones = zones_of(_zoned_template(), _PAGE)
        assert zones["first"].nested == frozenset()
        assert zones["second"].nested == frozenset()


_ROWS = '{% zone "rows" %}<p>r</p>{% endzone %}'
_MORE = '{% more zone="rows" next=2 %}More{% endmore %}'
_LESS = '{% more zone="rows" previous=1 %}Less{% endmore %}'


class TestZoneInfoLinks:
    """`ZoneInfo.links` names the `{% more %}` zones that page a list, as declared."""

    @pytest.mark.parametrize(
        ("source", "links"),
        [
            pytest.param(_ROWS, (), id="none"),
            pytest.param(_ROWS + _MORE, ("rows-more",), id="below"),
            pytest.param(_LESS + _ROWS, ("rows-less",), id="above"),
            pytest.param(
                _LESS + _ROWS + _MORE, ("rows-less", "rows-more"), id="around"
            ),
            pytest.param(
                _ROWS + '{% zone "rows-more" %}x{% endzone %}', (), id="a-name-alone"
            ),
        ],
    )
    def test_a_list_names_the_links_its_template_declares(
        self, source: str, links: tuple[str, ...]
    ) -> None:
        zones = zones_of(Template(source), _PAGE)
        assert zones["rows"].links == links
        assert all(zones[link].links == () for link in links)


class TestZoneRegisteredSignal:
    """`zone_registered` fires once per source on the first read."""

    def test_fires_once_per_object(self) -> None:
        template = _zoned_template()
        with capture_signals(zone_registered) as recorded:
            zones_of(template, _PAGE)
            zones_of(template, _PAGE)
        names = sorted(str(event.kwargs["zone_name"]) for event in recorded)
        assert names == ["first", "second"]

    def test_sends_the_reload_kwarg_and_no_poll(self) -> None:
        with capture_signals(zone_registered) as recorded:
            zones_of(Template('{% zone "z" poll="5s" %}b{% endzone %}'), _PAGE)
        assert len(recorded) == 1
        event = recorded.first_for(zone_registered)
        assert event.kwargs["zone_name"] == "z"
        assert event.kwargs["reload"] == "keep"
        assert "poll" not in event.kwargs

    def test_quiet_without_receivers(self) -> None:
        assert zones_of(_zoned_template(), _PAGE)


class TestZoneRequested:
    """`zone_requested` reads the partial intent of the request."""

    def test_named_zone_is_requested(self) -> None:
        request = RequestFactory().get(
            "/", HTTP_X_NEXT_REQUEST="1", HTTP_X_NEXT_ZONE="first, second"
        )
        assert zone_requested(request, "first") is True
        assert zone_requested(request, "missing") is False

    def test_non_partial_request_names_nothing(self) -> None:
        request = RequestFactory().get("/")
        assert zone_requested(request, "first") is False
