from __future__ import annotations

import pathlib
import re
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.management import call_command
from django.db import transaction
from flags.cache import FLAG_PREFIX, get_cached_flag
from flags.deps import WRITE_GATE_FLAG
from flags.metrics import render_counts
from flags.models import Flag
from flags.signals import access_denied_count

from next.forms.codes import W_FORMS_ACTION_ACCESS_UNDECLARED
from next.testing import (
    assert_metadata,
    find_anchor,
    find_form,
    hidden_fields,
    render_component_by_name,
    resolve_action_url,
)


pytestmark = pytest.mark.django_db(transaction=True)


class TestSeededDatabase:
    """The seeded flags leave every page populated and the toggle gate open."""

    def test_home_lists_the_seeded_flags(self, next_client, demo_data) -> None:
        body = next_client.get("/").content.decode()
        assert "beta_checkout" in body
        assert "dark_sidebar" in body
        assert "No flags are enabled" not in body
        assert "Nothing disabled" not in body

    def test_admin_lists_every_seeded_flag(self, next_client, demo_data) -> None:
        body = next_client.get("/admin/").content.decode()
        assert "No flags defined yet" not in body
        for name in ("beta_checkout", "dark_sidebar", "ai_suggestions", "admin_writes"):
            assert f'value="{name}"' in body

    def test_demo_shows_the_seeded_guarded_content(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/demo/").content.decode()
        assert 'data-feature-guard="beta_checkout"' in body
        assert 'data-feature-guard="dark_sidebar"' not in body

    def test_bulk_toggle_is_allowed_out_of_the_box(
        self, next_client, demo_data
    ) -> None:
        response = next_client.post_action(
            "bulk_toggle_form",
            {"enabled_names": [WRITE_GATE_FLAG, "dark_sidebar"]},
            origin="/admin/",
        )

        assert response.status_code == 302
        assert Flag.objects.get(name="dark_sidebar").enabled is True
        assert Flag.objects.get(name="beta_checkout").enabled is False


class TestHome:
    """The index lists enabled and disabled flags in two columns."""

    def test_enabled_and_disabled_are_partitioned(self, next_client, make_flag) -> None:
        make_flag("on_flag", label="Enabled", enabled=True)
        make_flag("off_flag", label="Disabled", enabled=False)
        response = next_client.get("/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Enabled" in body
        assert "Disabled" in body
        assert "on_flag" in body
        assert "off_flag" in body

    def test_empty_state_renders_both_placeholders(self, next_client) -> None:
        response = next_client.get("/")
        body = response.content.decode()
        assert "No flags are enabled" in body
        assert "Nothing disabled" in body


ADMIN_PAGE = pathlib.Path("flags/pages/admin/page.py")

BADGE_RE = re.compile(
    r'<span class="inline-flex items-center rounded-full[^"]*">\s*(\w+)\s*</span>'
)


def _badge_text(fragment: str) -> str:
    match = BADGE_RE.search(fragment)
    assert match is not None, fragment
    return match.group(1)


def _badge_texts(html: str) -> list[str]:
    return BADGE_RE.findall(html)


def _flag_row(html: str) -> tuple[str, str]:
    match = re.search(
        r'<label[^>]*>\s*(<input type="checkbox"[^>]*>)(.*?)</label>', html, re.DOTALL
    )
    assert match is not None
    return match.group(1), match.group(2)


class TestAdminBulkToggle:
    """Bulk-toggle form updates flags and invalidates each cached entry on save."""

    def test_admin_renders_form_with_checkboxes(self, next_client, make_flag) -> None:
        make_flag("beta", label="Beta")
        response = next_client.get("/admin/")
        body = response.content.decode()
        assert "Flag administration" in body
        assert 'name="enabled_names"' in body
        assert 'value="beta"' in body
        form = find_form(body, action=resolve_action_url("bulk_toggle_form"))
        assert 'name="enabled_names"' in form
        assert re.search(r"<fieldset.*<legend[^>]*>\s*Enabled flags", form, re.DOTALL)

    @pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
    def test_a_checkbox_is_ticked_when_its_flag_is_on(
        self, next_client, make_flag, enabled
    ) -> None:
        make_flag("beta", label="Beta", enabled=enabled)
        box, _text = _flag_row(next_client.get("/admin/").content.decode())
        assert bool(re.search(r"\schecked(?=[\s>])", box)) is enabled

    @pytest.mark.parametrize(
        ("description", "titles"),
        [("", []), ('Gate for "beta".', ["Gate for &quot;beta&quot;."])],
        ids=["without", "with"],
    )
    def test_an_option_carries_the_label_and_the_description_of_its_flag(
        self, next_client, make_flag, description, titles
    ) -> None:
        make_flag("beta", label="Beta flag", description=description)
        box, text = _flag_row(next_client.get("/admin/").content.decode())
        assert re.findall(r'\stitle="([^"]*)"', box) == titles
        assert re.findall(r">([^<>\s][^<>]*)</", text) == ["Beta flag", "beta", *titles]

    def test_an_unknown_name_is_refused_and_nothing_toggles(
        self, next_client, write_gate, make_flag
    ) -> None:
        write_gate(enabled=True)
        make_flag("beta", label="Beta")

        response = next_client.post_action(
            "bulk_toggle_form", {"enabled_names": ["beta", "ghost"]}, origin="/admin/"
        )

        assert response.status_code == 200
        body = response.content.decode()
        assert "Select a valid choice. ghost is not one of" in body
        assert Flag.objects.get(name="beta").enabled is False

    def test_toggle_preview_reads_the_flag_state(self, make_flag) -> None:
        on_badge = render_component_by_name(
            "toggle_preview",
            at=ADMIN_PAGE,
            props={"flag": make_flag("on_flag", label="On", enabled=True)},
        )
        off_badge = render_component_by_name(
            "toggle_preview",
            at=ADMIN_PAGE,
            props={"flag": make_flag("off_flag", label="Off")},
        )
        assert _badge_text(on_badge) == "on"
        assert _badge_text(off_badge) == "off"

    def test_admin_renders_one_toggle_preview_per_flag(
        self, next_client, make_flag
    ) -> None:
        make_flag("on_flag", label="On", enabled=True)
        make_flag("off_flag", label="Off")
        body = next_client.get("/admin/").content.decode()
        assert _badge_texts(body) == ["off", "on"]

    def test_posting_toggles_on_and_off(
        self, next_client, write_gate, make_flag
    ) -> None:
        write_gate(enabled=True)
        make_flag("beta", label="Beta")
        make_flag("alpha", label="Alpha", enabled=True)

        response = next_client.post_action(
            "bulk_toggle_form", {"enabled_names": ["beta"]}, origin="/admin/"
        )

        assert response.status_code == 302
        assert response["Location"] == "/admin/"
        assert Flag.objects.get(name="beta").enabled is True
        assert Flag.objects.get(name="alpha").enabled is False

    def test_save_flashes_success_message(
        self, next_client, write_gate, make_flag
    ) -> None:
        write_gate(enabled=True)
        make_flag("beta", label="Beta")

        response = next_client.post_action(
            "bulk_toggle_form",
            {"enabled_names": ["beta"]},
            follow=True,
            origin="/admin/",
        )

        assert "Flag toggles saved." in response.content.decode()

    def test_other_boxes_from_an_old_page_are_refused_with_the_reason(
        self, next_client, write_gate, make_flag
    ) -> None:
        write_gate(enabled=True)
        make_flag("beta", label="Beta")
        make_flag("alpha", label="Alpha")
        url = resolve_action_url("bulk_toggle_form")
        page = next_client.get("/admin/").content.decode()
        old = hidden_fields(find_form(page, action=url))

        saved, refused = [
            next_client.post_action(
                "bulk_toggle_form",
                {**old, "enabled_names": [WRITE_GATE_FLAG, name]},
                origin="/admin/",
            )
            for name in ("beta", "alpha")
        ]

        assert saved.status_code == 302
        form = find_form(refused.content.decode(), action=url)
        assert "This form has already been submitted." in form
        assert Flag.objects.get(name="beta").enabled is True
        assert Flag.objects.get(name="alpha").enabled is False

    def test_save_invalidates_cache(self, next_client, write_gate, make_flag) -> None:
        write_gate(enabled=True)
        make_flag("beta", label="Beta", enabled=True)
        assert get_cached_flag("beta").enabled is True
        assert cache.get(f"{FLAG_PREFIX}beta") is not None

        next_client.post_action(
            "bulk_toggle_form", {"enabled_names": []}, origin="/admin/"
        )

        assert cache.get(f"{FLAG_PREFIX}beta") is None
        assert get_cached_flag("beta").enabled is False

    def test_empty_admin_shows_empty_state(self, next_client) -> None:
        response = next_client.get("/admin/")
        body = response.content.decode()
        assert "No flags defined yet" in body

    def test_unchanged_flag_is_not_resaved(
        self, next_client, write_gate, make_flag
    ) -> None:
        write_gate(enabled=True)
        flag = make_flag("beta", label="Beta", enabled=True)
        original_updated = flag.updated_at

        next_client.post_action(
            "bulk_toggle_form", {"enabled_names": ["beta"]}, origin="/admin/"
        )

        flag.refresh_from_db()
        assert flag.updated_at == original_updated


class TestWriteGate:
    """The check_permissions hook gates the toggle action on the admin_writes flag."""

    @pytest.mark.parametrize(
        ("gate", "status", "toggled"),
        [(False, 403, False), (True, 302, True)],
        ids=["gate_off_denies", "gate_on_allows"],
    )
    def test_the_gate_decides_whether_the_toggle_lands(
        self, next_client, write_gate, make_flag, gate, status, toggled
    ) -> None:
        write_gate(enabled=gate)
        make_flag("beta", label="Beta")

        response = next_client.post_action(
            "bulk_toggle_form", {"enabled_names": ["beta"]}, origin="/admin/"
        )

        assert response.status_code == status
        assert Flag.objects.get(name="beta").enabled is toggled

    def test_gate_absent_denies_toggle(self, next_client, make_flag) -> None:
        make_flag("beta", label="Beta", enabled=True)

        response = next_client.post_action(
            "bulk_toggle_form", {"enabled_names": []}, origin="/admin/"
        )

        assert response.status_code == 403
        assert Flag.objects.get(name="beta").enabled is True

    def test_denial_is_counted_on_metrics_page(
        self, next_client, write_gate, make_flag
    ) -> None:
        write_gate(enabled=False)
        make_flag("beta", label="Beta")
        next_client.post_action(
            "bulk_toggle_form", {"enabled_names": ["beta"]}, origin="/admin/"
        )

        body = next_client.get("/admin/metrics/").content.decode()
        assert "form permission denials" in body
        assert access_denied_count() == 1


class TestDemoPage:
    """The demo page renders `feature_guard` components for several flags."""

    def test_enabled_flag_renders_banner(self, next_client, make_flag) -> None:
        make_flag(
            "beta_checkout",
            label="Beta checkout",
            description="Use the new checkout flow.",
            enabled=True,
        )
        response = next_client.get("/demo/")
        assert response.status_code == 200
        body = response.content.decode()
        assert 'data-feature-guard="beta_checkout"' in body
        assert "Beta checkout" in body
        assert "Use the new checkout flow." in body

    def test_disabled_flag_renders_empty(self, next_client, make_flag) -> None:
        make_flag("beta_checkout", label="Beta")
        response = next_client.get("/demo/")
        body = response.content.decode()
        assert 'data-feature-guard="beta_checkout"' not in body

    def test_unknown_flag_is_treated_as_disabled(self, next_client) -> None:
        Flag.objects.filter(name="ai_suggestions").delete()
        response = next_client.get("/demo/")
        body = response.content.decode()
        assert 'data-feature-guard="ai_suggestions"' not in body

    def test_enabled_without_description_falls_back(
        self, next_client, make_flag
    ) -> None:
        make_flag("dark_sidebar", label="Dark sidebar", enabled=True)
        response = next_client.get("/demo/")
        body = response.content.decode()
        assert "No description provided." in body

    def test_demo_lists_all_known_flag_states(self, next_client, make_flag) -> None:
        make_flag("beta_checkout", label="Beta checkout", enabled=True)
        response = next_client.get("/demo/")
        body = response.content.decode()
        assert "beta_checkout" in body
        assert "dark_sidebar" in body
        assert "ai_suggestions" in body


class TestMetricsPage:
    """The page_rendered receiver records counts visible on the metrics page."""

    def test_metrics_page_shows_per_page_counts(self, next_client) -> None:
        next_client.get("/")
        next_client.get("/")
        next_client.get("/admin/")
        next_client.get("/admin/metrics/")
        response = next_client.get("/admin/metrics/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Renders" in body
        assert set(render_counts()) == {"/", "admin", "admin/metrics"}

    def test_metrics_empty_state(self, next_client) -> None:
        response = next_client.get("/admin/metrics/")
        body = response.content.decode()
        assert "No renders recorded yet." in body


CURRENT_PAGE = 'aria-current="page"'
ANCESTOR = 'data-next-current="ancestor"'


class TestActiveNav:
    """The router marks the links of each nav, which `nav_link` styles from the marks."""

    def test_admin_link_marks_an_ancestor_on_admin_metrics(self, next_client) -> None:
        body = next_client.get("/admin/metrics/").content.decode()
        anchor = find_anchor(body, href="/admin/", text="Admin")
        assert ANCESTOR in anchor
        assert CURRENT_PAGE not in anchor

    def test_admin_link_is_unmarked_on_home(self, next_client) -> None:
        body = next_client.get("/").content.decode()
        anchor = find_anchor(body, href="/admin/", text="Admin")
        assert "data-next-current" not in anchor

    def test_the_home_link_marks_only_home(self, next_client) -> None:
        home = next_client.get("/").content.decode()
        metrics = next_client.get("/admin/metrics/").content.decode()
        assert CURRENT_PAGE in find_anchor(home, href="/", text="Active")
        assert "data-next-current" not in find_anchor(metrics, href="/", text="Active")

    def test_admin_subnav_metrics_active_only_on_metrics(self, next_client) -> None:
        body = next_client.get("/admin/metrics/").content.decode()
        metrics = find_anchor(body, href="/admin/metrics/", text="Render metrics")
        flags = find_anchor(body, href="/admin/", text="Flags")
        assert CURRENT_PAGE in metrics
        assert CURRENT_PAGE not in flags


def _switch_off_then_fail(flag: Flag) -> None:
    with transaction.atomic():
        flag.enabled = False
        flag.save()
        raise RuntimeError


class TestInvalidationWaitsForTheCommit:
    """A cache entry is dropped when the write commits, never inside its transaction."""

    def test_delete_drops_cached_entry(self, make_flag) -> None:
        flag = make_flag("beta", label="Beta", enabled=True)
        get_cached_flag("beta")
        assert cache.get(f"{FLAG_PREFIX}beta") is not None

        flag.delete()

        assert cache.get(f"{FLAG_PREFIX}beta") is None

    def test_the_entry_outlives_the_open_transaction(self, make_flag) -> None:
        flag = make_flag("beta", label="Beta", enabled=True)
        get_cached_flag("beta")
        with transaction.atomic():
            flag.enabled = False
            flag.save()
            assert cache.get(f"{FLAG_PREFIX}beta") is not None
        assert cache.get(f"{FLAG_PREFIX}beta") is None
        assert get_cached_flag("beta").enabled is False

    def test_a_rolled_back_save_keeps_the_entry(self, make_flag) -> None:
        flag = make_flag("beta", label="Beta", enabled=True)
        get_cached_flag("beta")
        with pytest.raises(RuntimeError):
            _switch_off_then_fail(flag)
        assert get_cached_flag("beta").enabled is True


class TestPageMetadata:
    """Each panel names its tab, the admin subtree inherits `noindex` from its root."""

    @pytest.mark.parametrize(
        ("path", "title", "noindex"),
        [
            ("/", "next.dj — Feature flags admin", False),
            ("/demo/", "Guard demo · next.dj flags", False),
            ("/admin/", "Flag admin · next.dj flags", True),
            ("/admin/metrics/", "Metrics · next.dj flags", True),
        ],
        ids=["home", "demo", "admin", "metrics"],
    )
    def test_each_panel_carries_its_title_and_robots(
        self, next_client, path: str, title: str, *, noindex: bool
    ) -> None:
        assert_metadata(
            next_client.get(path), title=title, robots="noindex" if noindex else None
        )


OPEN_ACTIONS = frozenset({"bulk_toggle_form"})


class TestOpenActions:
    """Nobody signs in here, so every page with an action declares itself public."""

    def test_the_permission_table_lists_the_actions_as_public(self) -> None:
        out = StringIO()
        call_command("permissions", stdout=out)
        _header, *lines = out.getvalue().splitlines()
        rows = (re.split(r"\s{2,}", line.strip()) for line in lines)
        access = {
            name.partition(" ")[0]: rule
            for kind, name, rule, _sources in rows
            if kind == "action"
        }
        assert {name: access[name] for name in OPEN_ACTIONS} == dict.fromkeys(
            OPEN_ACTIONS, "public"
        )

    def test_the_declared_access_leaves_no_action_unguarded(self) -> None:
        assert W_FORMS_ACTION_ACCESS_UNDECLARED.id not in {
            message.id for message in run_checks()
        }
