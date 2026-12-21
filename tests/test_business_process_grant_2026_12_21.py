from dsystem.permissions import RESOURCES, actions_for, ui_resource_keys
from dsystem.role_templates import TEMPLATES, template_grants


def test_business_process_is_a_view_only_resource_after_project():
    assert RESOURCES.index("business_process") == RESOURCES.index("project") + 1
    assert actions_for("business_process") == ("view",)
    assert "business_process" in ui_resource_keys()


def test_every_template_with_projects_holds_business_processes():
    for name, template in TEMPLATES.items():
        grants = template_grants(template)
        holds_projects = ("project", "view") in grants
        assert (("business_process", "view") in grants) == holds_projects, name
        if holds_projects:
            assert grants[("business_process", "view")][0] == "all", name


def test_hr_sees_neither():
    grants = template_grants(TEMPLATES["HR"])
    assert ("project", "view") not in grants and ("business_process", "view") not in grants
