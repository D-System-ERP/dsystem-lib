import json

import jwt
import pytest

from dsystem.money_access import HideMoneyMiddleware, holds_action, holds_view, sees_money
from dsystem.permissions import RESOURCES, actions_for, ui_resource_keys
from dsystem.role_templates import TEMPLATES, template_grants

SECRET = "test-secret"
MATERIALS = "/api/v1/projects/p-1/pricing/materials"


def _token(grants: dict[str, str]) -> str:
    return jwt.encode({"type": "access", "p": grants}, SECRET, algorithm="HS256")


def _materials_only(scope: dict, payload: dict) -> bool:
    return (
        scope.get("method") == "GET"
        and scope.get("path", "").endswith("/pricing/materials")
        and holds_view(payload, "project_price")
    )


async def _answer(token: str, path: str, passes=None) -> tuple[dict, bool]:
    seen: dict = {}

    async def app(scope, receive, send):
        seen["sees"] = sees_money()
        payload = json.dumps({"unit_price": "12.50", "quantity": "3"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": payload, "more_body": False})

    sent: list = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": path, "headers": [(b"authorization", f"Bearer {token}".encode())]}
    await HideMoneyMiddleware(app, SECRET, passes=passes)(scope, receive, send)
    body = json.loads(b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))
    return body, seen["sees"]


def test_project_price_is_seen_and_written_in_the_matrix():
    assert "project_price" in RESOURCES
    assert actions_for("project_price") == ("view", "update")
    assert "project_price" in ui_resource_keys()


def test_kto_and_admin_templates_hold_project_price_and_no_money():
    kto = template_grants(TEMPLATES["KTO"])
    assert ("project_price", "view") in kto and ("project_price", "update") in kto
    assert ("price", "view") not in kto
    admin = template_grants(TEMPLATES["Admin"])
    assert ("project_price", "view") in admin and ("project_price", "update") in admin
    others = [name for name in TEMPLATES if name not in ("KTO", "Admin")]
    assert "Production" in others and "Warehouse" in others
    for name in others:
        grants = template_grants(TEMPLATES[name])
        assert ("project_price", "view") not in grants and ("project_price", "update") not in grants, name


def test_holds_view_reads_any_resource():
    assert holds_view({"p": {"project_price": "a___"}}, "project_price")
    assert not holds_view({"p": {"project_price": "____"}}, "project_price")
    assert not holds_view({"p": {"price": "a___"}}, "project_price")


@pytest.mark.asyncio
async def test_passes_lets_the_material_prices_through_for_project_price():
    body, sees = await _answer(_token({"project_price": "a___"}), MATERIALS, _materials_only)
    assert body == {"unit_price": "12.50", "quantity": "3"}
    assert sees is True


@pytest.mark.asyncio
async def test_passes_keeps_every_other_route_masked():
    body, sees = await _answer(_token({"project_price": "a___"}), "/api/v1/projects/p-1/pricing", _materials_only)
    assert body == {"unit_price": None, "quantity": "3"}
    assert sees is False


@pytest.mark.asyncio
async def test_passes_masks_the_material_prices_without_project_price():
    body, _ = await _answer(_token({}), MATERIALS, _materials_only)
    assert body == {"unit_price": None, "quantity": "3"}


@pytest.mark.asyncio
async def test_no_passes_masks_as_before():
    body, _ = await _answer(_token({"project_price": "a___"}), MATERIALS)
    assert body == {"unit_price": None, "quantity": "3"}


def test_holds_action_reads_each_place_of_the_four():
    assert holds_action({"p": {"project_price": "a_a_"}}, "project_price", "update")
    assert not holds_action({"p": {"project_price": "a___"}}, "project_price", "update")
    assert holds_action({"p": {"project_price": "a___"}}, "project_price", "view")
    assert not holds_action({"p": {}}, "project_price", "view")
    assert holds_action({"is_superuser": True, "p": {}}, "project_price", "update")
