from dsystem.permissions import RESOURCE_SET, actions_for, ui_resource_keys
from dsystem.role_templates import TEMPLATES


def _holders(key: str) -> set[str]:
    return {name for name, template in TEMPLATES.items() if key in template}


def test_role_assignment_is_one_switch_of_admin_and_hr():
    assert actions_for("role_assignment") == ("update",)
    assert _holders("role_assignment.update") == {"Admin", "HR"}


def test_a_persons_information_is_read_and_written_by_admin_and_hr_alone():
    assert actions_for("user_info") == ("view", "update")
    assert _holders("user_info.view") == _holders("user_info.update") == {"Admin", "HR"}


def test_hr_still_makes_no_roles():
    assert not {f"role.{action}" for action in ("create", "update", "delete")} & set(TEMPLATES["HR"])


def test_both_are_rows_of_the_role_editor():
    assert {"role_assignment", "user_info"} <= RESOURCE_SET & ui_resource_keys()
