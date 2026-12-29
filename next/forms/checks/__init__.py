"""System checks for the forms subsystem.

Importing the package registers every check.
"""

from .actions import (
    check_action_applied_to_class,
    check_action_guard_permissions,
    check_component_action_objects,
    check_declarations_without_page,
    check_empty_branches,
    check_form_action_collisions,
    check_forms_outside_base_dir,
    check_instance_from_url_on_non_model_form,
    check_instance_from_url_unknown_field,
    check_instance_from_url_unscoped,
    check_invalid_action_transport,
    check_invalid_form_meta_scope,
    check_outside_actions,
    check_public_actions,
    check_shared_action_name_collisions,
    check_success_message_framework,
    check_tunneled_cookie_messages,
)
from .caches import check_form_caches, check_form_claim_room, check_form_claims
from .config import (
    check_form_action_backends_configuration,
    check_form_action_shapers,
    check_form_anchor_files,
    check_form_run_backend,
    check_form_wizard_backend,
    check_render_invalid_page_signature,
)
from .csrf import check_action_routes_csrf, check_shared_page_forms
from .protocol import check_forms_outside_protocol
from .tags import check_unknown_form_actions
from .widgets import (
    check_component_widget_components,
    check_component_widget_field_types,
)
from .wizards import (
    check_form_wizard_sessions,
    check_form_wizard_steps,
    check_wizard_step_actions,
    check_wizard_step_field_collisions,
    check_wizard_step_file_fields,
    check_wizard_step_formsets,
    check_wizard_url_param_route,
)


__all__ = [
    "check_action_applied_to_class",
    "check_action_guard_permissions",
    "check_action_routes_csrf",
    "check_component_action_objects",
    "check_component_widget_components",
    "check_component_widget_field_types",
    "check_declarations_without_page",
    "check_empty_branches",
    "check_form_action_backends_configuration",
    "check_form_action_collisions",
    "check_form_action_shapers",
    "check_form_anchor_files",
    "check_form_caches",
    "check_form_claim_room",
    "check_form_claims",
    "check_form_run_backend",
    "check_form_wizard_backend",
    "check_form_wizard_sessions",
    "check_form_wizard_steps",
    "check_forms_outside_base_dir",
    "check_forms_outside_protocol",
    "check_instance_from_url_on_non_model_form",
    "check_instance_from_url_unknown_field",
    "check_instance_from_url_unscoped",
    "check_invalid_action_transport",
    "check_invalid_form_meta_scope",
    "check_outside_actions",
    "check_public_actions",
    "check_render_invalid_page_signature",
    "check_shared_action_name_collisions",
    "check_shared_page_forms",
    "check_success_message_framework",
    "check_tunneled_cookie_messages",
    "check_unknown_form_actions",
    "check_wizard_step_actions",
    "check_wizard_step_field_collisions",
    "check_wizard_step_file_fields",
    "check_wizard_step_formsets",
    "check_wizard_url_param_route",
]
