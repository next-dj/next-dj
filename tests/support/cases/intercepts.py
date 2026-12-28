from __future__ import annotations

from dataclasses import dataclass

from next.pages.lineage import LineRole


def zone_body(*names: str) -> str:
    """Return a template body declaring each of `names` as an own standalone zone."""
    return "".join(f'{{% zone "{name}" %}}{name}{{% endzone %}}' for name in names)


def guarded_zone_body(name: str) -> str:
    """Return a body whose zone `name` sits in a condition, so no request renders it."""
    return f'{{% if flag %}}{{% zone "{name}" %}}{name}{{% endzone %}}{{% endif %}}'


@dataclass(frozen=True, slots=True)
class PickCase:
    """One target body, the bodies of the intercepts over it and the zones asked for.

    `winner` is the index of the rule that serves them, `None` when the target does.
    """

    id: str
    target: str
    rules: tuple[str, ...]
    zones: tuple[str, ...]
    winner: int | None


PICK_CASES: tuple[PickCase, ...] = (
    PickCase("a_rule_declares_the_zone", "", (zone_body("a"),), ("a",), 0),
    PickCase("no_zone_asked", "", (zone_body("a"),), (), None),
    PickCase(
        "the_target_declares_the_zone", zone_body("a"), (zone_body("a"),), ("a",), None
    ),
    PickCase(
        "the_target_declares_one_of_two",
        zone_body("a"),
        (zone_body("a", "b"),),
        ("a", "b"),
        None,
    ),
    PickCase(
        "a_guarded_target_zone_is_no_declaration",
        guarded_zone_body("a"),
        (zone_body("a"),),
        ("a",),
        0,
    ),
    PickCase("no_rule_declares_the_zone", "", (zone_body("b"),), ("a",), None),
    PickCase(
        "a_guarded_rule_zone_is_skipped", "", (guarded_zone_body("a"),), ("a",), None
    ),
    PickCase(
        "the_first_rule_declaring_all_wins",
        "",
        (zone_body("a"), zone_body("a")),
        ("a",),
        0,
    ),
    PickCase(
        "a_rule_declaring_some_is_skipped",
        "",
        (zone_body("a"), zone_body("a", "b")),
        ("a", "b"),
        1,
    ),
    PickCase(
        "no_rule_declares_all", "", (zone_body("a"), zone_body("b")), ("a", "b"), None
    ),
)


@dataclass(frozen=True, slots=True)
class OrderCase:
    """One request to a pair of target and intercept pages and the status it earns.

    `user` names who asks, `target` and `intercept` the rule each page declares.
    """

    id: str
    user: str
    status: int
    target: str = "open"
    intercept: str = "open"
    zone: str = "peek"
    version: str | None = None
    dynamic: bool = False


ORDER_CASES: tuple[OrderCase, ...] = (
    OrderCase("both_admit", "both", 200),
    OrderCase("target_denies", "adder", 403, target="view", intercept="add"),
    OrderCase("intercept_denies", "viewer", 403, target="view", intercept="add"),
    OrderCase("both_deny", "visitor", 403, target="view", intercept="add"),
    OrderCase("anonymous_on_a_closed_target", "anonymous", 302, target="view"),
    OrderCase(
        "anonymous_before_a_stale_version",
        "anonymous",
        302,
        target="view",
        version="stale",
    ),
    OrderCase(
        "anonymous_before_an_unknown_zone",
        "anonymous",
        302,
        target="view",
        zone="ghost",
    ),
    OrderCase(
        "target_denial_before_a_stale_version",
        "visitor",
        403,
        target="view",
        version="stale",
    ),
    OrderCase(
        "target_denial_before_an_unknown_zone",
        "visitor",
        403,
        target="view",
        zone="ghost",
    ),
    OrderCase(
        "intercept_denial_before_a_stale_version",
        "viewer",
        403,
        target="view",
        intercept="add",
        version="stale",
    ),
    OrderCase("anonymous_on_a_closed_intercept", "anonymous", 302, intercept="login"),
    OrderCase("a_stale_version", "both", 409, version="stale"),
    OrderCase("an_unknown_zone", "both", 400, target="view", zone="ghost"),
    OrderCase("a_dynamic_target_serves", "both", 200, dynamic=True),
    OrderCase(
        "a_dynamic_target_denies",
        "adder",
        403,
        target="view",
        intercept="add",
        dynamic=True,
    ),
    OrderCase(
        "a_dynamic_intercept_denies",
        "viewer",
        403,
        target="view",
        intercept="add",
        dynamic=True,
    ),
    OrderCase("a_dynamic_anonymous", "anonymous", 302, target="view", dynamic=True),
    OrderCase("a_dynamic_stale_version", "both", 409, dynamic=True, version="stale"),
    OrderCase("a_dynamic_unknown_zone", "both", 400, dynamic=True, zone="ghost"),
)

PLAIN_ORDER_CASES: tuple[OrderCase, ...] = (
    OrderCase(
        "anonymous_before_a_stale_version",
        "anonymous",
        302,
        target="view",
        version="stale",
    ),
    OrderCase(
        "anonymous_before_an_unknown_zone",
        "anonymous",
        302,
        target="view",
        zone="ghost",
    ),
    OrderCase(
        "anonymous_before_a_dynamic_body", "anonymous", 302, target="view", dynamic=True
    ),
    OrderCase(
        "denial_before_a_stale_version", "visitor", 403, target="view", version="stale"
    ),
    OrderCase(
        "denial_before_an_unknown_zone", "visitor", 403, target="view", zone="ghost"
    ),
    OrderCase(
        "denial_before_a_dynamic_body", "visitor", 403, target="view", dynamic=True
    ),
    OrderCase(
        "a_dynamic_body_before_a_stale_version",
        "both",
        400,
        dynamic=True,
        version="stale",
    ),
    OrderCase(
        "a_stale_version_before_an_unknown_zone",
        "both",
        409,
        zone="ghost",
        version="stale",
    ),
)
"""Requests to a target no intercept serves, each `intercept` left unused."""


@dataclass(frozen=True, slots=True)
class ObjectCase:
    """One user asking for a group row through a target and an intercept.

    Each page declares an object permission or none, `None` leaves the page open.
    """

    id: str
    user: str
    status: int
    target: str | None = None
    intercept: str | None = None
    group: str = "t:ada"


OBJECT_CASES: tuple[ObjectCase, ...] = (
    ObjectCase("intercept_only_admits", "ada", 200, intercept="auth.edit_group"),
    ObjectCase("intercept_only_refuses", "bob", 403, intercept="auth.edit_group"),
    ObjectCase("target_only_admits", "ada", 200, target="auth.edit_group"),
    ObjectCase("target_only_refuses", "bob", 403, target="auth.edit_group"),
    ObjectCase(
        "both_admit", "ada", 200, target="auth.edit_group", intercept="auth.view_group"
    ),
    ObjectCase(
        "both_refused_by_the_target",
        "bob",
        403,
        target="auth.edit_group",
        intercept="auth.view_group",
        group="t:ada",
    ),
    ObjectCase(
        "both_refused_by_the_intercept",
        "eve",
        403,
        target="auth.edit_group",
        intercept="auth.view_group",
        group="t:eve",
    ),
    ObjectCase(
        "a_row_the_scope_hides", "ada", 404, intercept="auth.edit_group", group="x:ada"
    ),
)


@dataclass(frozen=True, slots=True)
class JoinedRuleCase:
    """One target rule, one intercept rule and the rule its host passes down.

    `words` spells each requirement of the intercept rule as `<file> <ask>` in order.
    """

    target: str
    intercept: str
    host: str
    words: tuple[str, ...]
    public: bool = False

    @property
    def id(self) -> str:
        """Return the three rules the case joins."""
        return f"{self.target}-{self.intercept}-{self.host}"


JOINED_RULE_CASES: tuple[JoinedRuleCase, ...] = (
    JoinedRuleCase("public", "none", "none", (), public=True),
    JoinedRuleCase("public", "none", "login", ("host login",)),
    JoinedRuleCase("public", "public", "none", (), public=True),
    JoinedRuleCase("public", "public", "login", (), public=True),
    JoinedRuleCase("public", "login", "none", ("intercept login",)),
    JoinedRuleCase("public", "login", "login", ("host login", "intercept login")),
    JoinedRuleCase("public", "add", "none", ("intercept add_user",)),
    JoinedRuleCase("public", "add", "login", ("host login", "intercept add_user")),
    JoinedRuleCase("login", "none", "none", ("target login",)),
    JoinedRuleCase("login", "none", "login", ("target login", "host login")),
    JoinedRuleCase("login", "public", "none", ("target login",)),
    JoinedRuleCase("login", "public", "login", ("target login",)),
    JoinedRuleCase("login", "login", "none", ("target login", "intercept login")),
    JoinedRuleCase(
        "login", "login", "login", ("target login", "host login", "intercept login")
    ),
    JoinedRuleCase("login", "add", "none", ("target login", "intercept add_user")),
    JoinedRuleCase(
        "login", "add", "login", ("target login", "host login", "intercept add_user")
    ),
    JoinedRuleCase("view", "none", "none", ("target view_user",)),
    JoinedRuleCase("view", "none", "login", ("target view_user", "host login")),
    JoinedRuleCase("view", "public", "none", ("target view_user",)),
    JoinedRuleCase("view", "public", "login", ("target view_user",)),
    JoinedRuleCase("view", "login", "none", ("target view_user", "intercept login")),
    JoinedRuleCase(
        "view", "login", "login", ("target view_user", "host login", "intercept login")
    ),
    JoinedRuleCase("view", "add", "none", ("target view_user", "intercept add_user")),
    JoinedRuleCase(
        "view", "add", "login", ("target view_user", "host login", "intercept add_user")
    ),
    JoinedRuleCase("open", "none", "none", ()),
    JoinedRuleCase("open", "public", "none", ()),
    JoinedRuleCase("open", "public", "login", ()),
)
"""Every target and intercept rule, with and without a login the host passes down."""


@dataclass(frozen=True, slots=True)
class TargetHintCase:
    """One tree whose intercept targets no routed page and the hint it earns.

    Each `files` entry maps a path under the tree root to its source.
    """

    id: str
    files: tuple[tuple[str, str], ...]
    hint: str


_ROUTED = 'template = "ok"\n'
_PLAIN = "from next.pages import page\n\n"

TARGET_HINT_CASES: tuple[TargetHintCase, ...] = (
    TargetHintCase(
        "no_page_at_the_trail",
        (("feed/(.)photo/page.py", _ROUTED),),
        "Point the marker at a directory that serves a page",
    ),
    TargetHintCase(
        "a_target_without_a_body",
        (("feed/photo/page.py", _PLAIN), ("feed/(.)photo/page.py", _ROUTED)),
        "Point the marker at a directory that serves a page",
    ),
    TargetHintCase(
        "the_parameters_spelled_differently",
        (
            ("feed/photo/[int:id]/page.py", _ROUTED),
            ("feed/photo/(.)[id]/page.py", _ROUTED),
        ),
        "'feed/photo/[int:id]', which spells the same parameters differently",
    ),
    TargetHintCase(
        "a_literal_sibling_of_the_same_depth",
        (("feed/video/page.py", _ROUTED), ("feed/(.)photo/page.py", _ROUTED)),
        "Point the marker at a directory that serves a page",
    ),
    TargetHintCase(
        "a_marker_one_level_short",
        (("photo/page.py", _ROUTED), ("feed/(.)photo/page.py", _ROUTED)),
        "Point the marker at a directory that serves a page",
    ),
)


@dataclass(frozen=True, slots=True)
class SharedZoneCase:
    """One target body, the bodies of its intercepts and the intercepts flagged.

    `flagged` lists the trails of the intercepts the check errors on, in file order.
    """

    id: str
    target: str
    intercepts: tuple[tuple[str, str], ...]
    flagged: tuple[str, ...]
    layout: str | None = None


_SHELL = '{% zone "shell" %}{% template %}{% endzone %}'

SHARED_ZONE_CASES: tuple[SharedZoneCase, ...] = (
    SharedZoneCase(
        "the_target_declares_the_zone",
        zone_body("a"),
        (("(.)photo", zone_body("a")),),
        ("(.)photo",),
    ),
    SharedZoneCase(
        "the_target_declares_one_of_two",
        zone_body("a"),
        (("(.)photo", zone_body("a", "b")),),
        ("(.)photo",),
    ),
    SharedZoneCase(
        "the_target_zone_sits_in_a_condition",
        guarded_zone_body("a"),
        (("(.)photo", zone_body("a")),),
        (),
    ),
    SharedZoneCase(
        "an_intercept_zone_in_a_condition_is_no_claim",
        zone_body("a"),
        (("(.)photo", guarded_zone_body("a") + zone_body("b")),),
        (),
    ),
    SharedZoneCase(
        "two_intercepts_share_a_zone_one_holds_in_a_condition",
        "",
        (
            ("(.)photo", guarded_zone_body("a") + zone_body("b")),
            ("feed/(..)photo", zone_body("a")),
        ),
        (),
    ),
    SharedZoneCase(
        "two_intercepts_share_a_zone",
        "",
        (("(.)photo", zone_body("a")), ("feed/(..)photo", zone_body("a"))),
        ("feed/(..)photo",),
    ),
    SharedZoneCase(
        "two_intercepts_share_one_of_two",
        "",
        (("(.)photo", zone_body("a", "b")), ("feed/(..)photo", zone_body("b", "c"))),
        ("feed/(..)photo",),
    ),
    SharedZoneCase(
        "distinct_zones",
        zone_body("a"),
        (("(.)photo", zone_body("b")), ("feed/(..)photo", zone_body("c"))),
        (),
    ),
    SharedZoneCase(
        "a_layout_zone_is_not_counted",
        "",
        (("(.)photo", zone_body("peek")), ("feed/(..)photo", zone_body("other"))),
        (),
        layout=_SHELL,
    ),
    SharedZoneCase(
        "a_layout_zone_beside_a_shared_own_zone",
        "",
        (("(.)photo", zone_body("peek")), ("feed/(..)photo", zone_body("peek"))),
        ("feed/(..)photo",),
        layout=_SHELL,
    ),
)


@dataclass(frozen=True, slots=True)
class BodyCase:
    """One intercept `page.py` and body and whether `next.partial.E013` flags it.

    `wording` is the part of the message the error is told apart by.
    """

    id: str
    source: str
    body: str | None
    flagged: bool
    wording: str = ""


_HEAD = "from next.pages import page\n\n"

BODY_CASES: tuple[BodyCase, ...] = (
    BodyCase("no_body", _HEAD, None, True, "neither a template.djx nor a template"),
    BodyCase("no_zone", _HEAD, "<p>x</p>", True, "declares no zone it can render"),
    BodyCase(
        "a_guarded_zone", _HEAD, guarded_zone_body("peek"), True, "declares no zone"
    ),
    BodyCase("a_standalone_zone", _HEAD, zone_body("peek"), False),
    BodyCase(
        "a_template_string", f"{_HEAD}template = '{zone_body('peek')}'\n", None, False
    ),
    BodyCase(
        "a_guarded_beside_a_standalone_zone",
        _HEAD,
        guarded_zone_body("a") + zone_body("b"),
        False,
    ),
    BodyCase(
        "no_body_passing_its_access_down",
        f"{_HEAD}page.login_required(inherit=True)\n",
        None,
        False,
    ),
    BodyCase(
        "no_body_passing_its_context_down",
        (
            "from next.pages import context\n\n\n"
            '@context("pk", inherit_context=True)\n'
            "def pk() -> int:\n    return 1\n"
        ),
        None,
        False,
    ),
)


@dataclass(frozen=True, slots=True)
class ZonelessFormCase:
    """One form in an intercept zone, whether the target guards, and the E023 verdict."""

    id: str
    form: str
    guarded: bool
    flagged: bool


ZONELESS_FORM_CASES: tuple[ZonelessFormCase, ...] = (
    ZonelessFormCase("own_action_without_zone", '{% form "peek_save" %}', True, True),
    ZonelessFormCase(
        "own_action_with_zone", '{% form "peek_save" zone="peek" %}', True, False
    ),
    ZonelessFormCase(
        "target_action_without_zone", '{% form "save_note" %}', True, False
    ),
    ZonelessFormCase("unguarded_target", '{% form "peek_save" %}', False, False),
    ZonelessFormCase("variable_name", "{% form chosen %}", True, False),
)


@dataclass(frozen=True, slots=True)
class PostRefusalCase:
    """A modal POST refused by the rule of `ruled`, `target` or `intercept`.

    `announced` names each signal sent as its kind, its file and its target file, all
    carrying `status`, and `answered` is the status the runtime receives.
    """

    id: str
    user: str
    group: str
    ruled: str
    zone: str | None
    status: int
    answered: int
    announced: tuple[tuple[str, str, str | None], ...]


_BY_INTERCEPT = (("page", "intercept", None), ("intercept", "intercept", "target"))

POST_REFUSAL_CASES: tuple[PostRefusalCase, ...] = (
    PostRefusalCase(
        "login", "anonymous", "t:ada", "intercept", "peek", 302, 200, _BY_INTERCEPT
    ),
    PostRefusalCase(
        "refused", "bob", "t:ada", "intercept", "peek", 403, 403, _BY_INTERCEPT
    ),
    PostRefusalCase(
        "hidden", "ada", "x:ada", "intercept", "peek", 404, 400, _BY_INTERCEPT
    ),
    PostRefusalCase(
        "unserved",
        "bob",
        "t:ada",
        "target",
        None,
        403,
        403,
        (("page", "target", None),),
    ),
)


@dataclass(frozen=True, slots=True)
class RuleForCase:
    """The intercepts published as target and file trails, the file asked, the match.

    `expected` is the index of the published rule found, `None` when none is.
    """

    id: str
    published: tuple[tuple[str, str], ...]
    asked: str
    expected: int | None


RULE_FOR_CASES: tuple[RuleForCase, ...] = (
    RuleForCase("published", (("feed", "feed/(.)photo"),), "feed/(.)photo", 0),
    RuleForCase("target", (("feed", "feed/(.)photo"),), "feed", None),
    RuleForCase("unknown", (("feed", "feed/(.)photo"),), "blog", None),
    RuleForCase(
        "second_over_one_target",
        (("feed", "feed/(.)alpha"), ("feed", "feed/(.)zeta")),
        "feed/(.)zeta",
        1,
    ),
)

_INHERITED = LineRole.INHERITED
_BASE = LineRole.BASE
_OWN = LineRole.OWN


@dataclass(frozen=True, slots=True)
class LineCase:
    """The rules published, the page asked for, its line by trail and its target.

    Each rule pairs a target trail with the trail of the intercept over it.
    """

    id: str
    rules: tuple[tuple[str, str], ...]
    trail: str
    expected: tuple[tuple[str, int, LineRole], ...]
    target: str | None


LINE_CASES: tuple[LineCase, ...] = (
    LineCase(
        "routed_page",
        (),
        "a/b",
        (("", 2, _INHERITED), ("a", 1, _INHERITED), ("a/b", -1, _OWN)),
        None,
    ),
    LineCase(
        "target_of_an_intercept",
        (("feed/[id]", "feed/(.)[id]"),),
        "feed/[id]",
        (("", 2, _INHERITED), ("feed", 1, _INHERITED), ("feed/[id]", -1, _OWN)),
        None,
    ),
    LineCase(
        "intercept_in_its_marked_directory",
        (("feed/[id]", "feed/(.)[id]"),),
        "feed/(.)[id]",
        (
            ("", -1, _INHERITED),
            ("feed", -1, _INHERITED),
            ("feed/[id]", -1, _BASE),
            ("feed/(.)[id]", -1, _OWN),
        ),
        "feed/[id]",
    ),
    LineCase(
        "host_pages_above_the_marker_left_out",
        (("photo/[id]", "shop/(...)photo/[id]"),),
        "shop/(...)photo/[id]",
        (
            ("", -1, _INHERITED),
            ("photo", -1, _INHERITED),
            ("photo/[id]", -1, _BASE),
            ("shop/(...)photo", 1, _INHERITED),
            ("shop/(...)photo/[id]", -1, _OWN),
        ),
        "photo/[id]",
    ),
    LineCase(
        "carriers_through_a_group",
        (("photo/[id]", "(.)photo/(g)/[id]"),),
        "(.)photo/(g)/[id]",
        (
            ("", -1, _INHERITED),
            ("photo", -1, _INHERITED),
            ("photo/[id]", -1, _BASE),
            ("(.)photo", 2, _INHERITED),
            ("(.)photo/(g)", 1, _INHERITED),
            ("(.)photo/(g)/[id]", -1, _OWN),
        ),
        "photo/[id]",
    ),
    LineCase(
        "no_marked_directory_carries_nothing",
        (("photo/[id]", "wide"),),
        "wide",
        (
            ("", -1, _INHERITED),
            ("photo", -1, _INHERITED),
            ("photo/[id]", -1, _BASE),
            ("wide", -1, _OWN),
        ),
        "photo/[id]",
    ),
)


@dataclass(frozen=True, slots=True)
class SectionCase:
    """An intercept with the files above its marker and the kwargs their URLs part in.

    `pages` runs from the outermost file to the one beside the marked directory.
    """

    id: str
    target: str
    file: str
    pages: tuple[str, ...]
    lost: frozenset[str] = frozenset()
    foreign: frozenset[str] = frozenset()


SECTION_CASES: tuple[SectionCase, ...] = (
    SectionCase(
        "beside_the_target",
        "feed/[int:id]",
        "feed/(.)[int:id]",
        ("", "feed"),
        foreign=frozenset({"id"}),
    ),
    SectionCase(
        "a_segment_both_start_with",
        "[slug:org]/photo/[id]",
        "[slug:org]/feed/(..)photo/[id]",
        ("", "[slug:org]", "[slug:org]/feed"),
        foreign=frozenset({"id"}),
    ),
    SectionCase(
        "the_same_segment_through_two_groups",
        "(main)/[slug:org]/photo",
        "(app)/[slug:org]/(...)[slug:org]/photo",
        ("", "(app)", "(app)/[slug:org]"),
    ),
    SectionCase(
        "a_segment_of_the_section_alone",
        "photo/[int:photo-id]",
        "album/[int:album-id]/[[rest]]/(...)photo/[int:photo-id]",
        ("", "album", "album/[int:album-id]", "album/[int:album-id]/[[rest]]"),
        lost=frozenset({"album_id", "rest"}),
        foreign=frozenset({"photo_id"}),
    ),
    SectionCase(
        "one_name_in_two_places",
        "photo/[int:pk]",
        "album/[int:pk]/(...)photo/[int:pk]",
        ("", "album", "album/[int:pk]"),
        lost=frozenset({"pk"}),
        foreign=frozenset({"pk"}),
    ),
    SectionCase(
        "one_name_and_a_tail_in_two_places",
        "photo/[int:pk]/side",
        "album/[int:pk]/side/(...)photo/[int:pk]/side",
        ("", "album", "album/[int:pk]", "album/[int:pk]/side"),
        lost=frozenset({"pk"}),
        foreign=frozenset({"pk"}),
    ),
    SectionCase(
        "a_target_above_its_section",
        "deck",
        "deck/side/(..)(..)deck",
        ("", "deck", "deck/side"),
    ),
)
