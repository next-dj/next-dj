"""System checks for the partial-rendering subsystem.

Importing the package registers every check.
"""

from .backends import (
    check_asset_version_moves_between_deploys,
    check_manifest_version_has_manifest_storage,
    check_partial_backend_builds,
    check_partial_backend_implements_stream_data,
    check_partial_backend_names_a_path,
    check_partial_backend_paths,
    check_partial_backend_sse_options,
    check_partial_backends_is_a_list,
    check_single_partial_backend,
)
from .forms import (
    check_form_backend_partial_aware,
    check_intercept_forms_name_a_zone,
    check_repeated_form_has_key,
)
from .intercepts import check_intercept_bodies, check_intercept_zones_unique
from .more import (
    check_more_has_page_window,
    check_more_zone_exists,
    check_pager_params_unique,
)
from .ops import check_custom_patch_ops_well_formed
from .templates import check_composed_templates_compile
from .zones import (
    check_duplicate_zone_names,
    check_no_zone_in_component,
    check_with_directly_over_zone,
    check_zone_not_in_has_perm,
    check_zone_not_in_if,
    check_zone_not_in_loop,
    check_zone_outside_protocol,
    check_zone_reads_declared,
    check_zone_skeletons_have_zones,
    check_zone_skeletons_shown,
)


__all__ = [
    "check_asset_version_moves_between_deploys",
    "check_composed_templates_compile",
    "check_custom_patch_ops_well_formed",
    "check_duplicate_zone_names",
    "check_form_backend_partial_aware",
    "check_intercept_bodies",
    "check_intercept_forms_name_a_zone",
    "check_intercept_zones_unique",
    "check_manifest_version_has_manifest_storage",
    "check_more_has_page_window",
    "check_more_zone_exists",
    "check_no_zone_in_component",
    "check_pager_params_unique",
    "check_partial_backend_builds",
    "check_partial_backend_implements_stream_data",
    "check_partial_backend_names_a_path",
    "check_partial_backend_paths",
    "check_partial_backend_sse_options",
    "check_partial_backends_is_a_list",
    "check_repeated_form_has_key",
    "check_single_partial_backend",
    "check_with_directly_over_zone",
    "check_zone_not_in_has_perm",
    "check_zone_not_in_if",
    "check_zone_not_in_loop",
    "check_zone_outside_protocol",
    "check_zone_reads_declared",
    "check_zone_skeletons_have_zones",
    "check_zone_skeletons_shown",
]
