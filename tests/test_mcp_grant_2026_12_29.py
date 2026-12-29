from dsystem.permissions import RESOURCES, actions_for, ui_resource_keys
from dsystem.role_templates import TEMPLATES, template_grants


def test_mcp_is_a_grant_to_read_and_to_write():
    assert RESOURCES.index("mcp") == RESOURCES.index("ai_settings") + 1
    assert actions_for("mcp") == ("view", "update")
    assert "mcp" in ui_resource_keys()


def test_every_template_may_connect_claude():
    for name, template in TEMPLATES.items():
        grants = template_grants(template)
        assert grants[("mcp", "view")] == ("all", None), name
        assert grants[("mcp", "update")] == ("all", None), name
