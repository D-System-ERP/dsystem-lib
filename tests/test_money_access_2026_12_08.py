import json

import jwt
import pytest

from dsystem.money_access import HideMoneyMiddleware, holds_money, sees_money, strip_money, without_money
from dsystem.permissions import RESOURCES
from dsystem.role_templates import TEMPLATES, template_grants

SECRET = "test-secret"


def test_without_money_nulls_money_and_keeps_counts_and_quantities():
    body = {
        "items": [{"unit_price": "3500.00", "quantity": "4", "total": "14000.00", "name": "Bolt"}],
        "total": 1,
        "totals": {"total_base": "14000", "quantity": "4", "balance": {"net_base": 12.5}},
        "value": "Retail",
    }
    assert without_money(body) == {
        "items": [{"unit_price": None, "quantity": "4", "total": None, "name": "Bolt"}],
        "total": 1,
        "totals": {"total_base": None, "quantity": "4", "balance": {"net_base": None}},
        "value": "Retail",
    }


def test_strip_money_drops_sent_money_keys():
    sent = {"quantity": "2", "unit_price": None, "lines": [{"price": "5", "product_id": "x"}], "total": 3}
    assert strip_money(sent) == {"quantity": "2", "lines": [{"product_id": "x"}]}


def test_holds_money_reads_the_view_scope():
    assert holds_money({"p": {"price": "a___"}})
    assert not holds_money({"p": {"price": "____"}})
    assert not holds_money({"p": {}})
    assert holds_money({"is_superuser": True})


def test_templates_without_money():
    assert "price" in RESOURCES
    for name in ("Warehouse", "Production", "KTO", "Loader"):
        assert ("price", "view") not in template_grants(TEMPLATES[name])
    for name in ("Admin", "Sales", "Purchase", "Accountant", "HR"):
        assert ("price", "view") in template_grants(TEMPLATES[name])


def _token(scopes: str | None) -> str:
    payload = {"type": "access", "p": {"price": scopes} if scopes else {}}
    return jwt.encode(payload, SECRET, algorithm="HS256")


async def _call(token: str, request_body: dict) -> tuple[dict, dict, bool]:
    seen: dict = {}

    async def app(scope, receive, send):
        message = await receive()
        seen["body"] = json.loads(message["body"])
        seen["sees"] = sees_money()
        payload = json.dumps({"price": "10.5", "quantity": "3", "total": 7}).encode()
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
        return {"type": "http.request", "body": json.dumps(request_body).encode(), "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "headers": [(b"authorization", f"Bearer {token}".encode()), (b"content-type", b"application/json")],
    }
    await HideMoneyMiddleware(app, SECRET)(scope, receive, send)
    body = json.loads(b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))
    length = dict(sent[0]["headers"])[b"content-length"]
    assert int(length) == len(b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))
    return seen["body"], body, seen["sees"]


@pytest.mark.asyncio
async def test_middleware_hides_money_from_a_caller_without_price_view():
    received, answered, sees = await _call(_token(None), {"unit_price": None, "quantity": "1"})
    assert received == {"quantity": "1"}
    assert answered == {"price": None, "quantity": "3", "total": 7}
    assert sees is False


@pytest.mark.asyncio
async def test_middleware_passes_a_caller_with_price_view():
    received, answered, sees = await _call(_token("a___"), {"unit_price": "5"})
    assert received == {"unit_price": "5"}
    assert answered == {"price": "10.5", "quantity": "3", "total": 7}
    assert sees is True


def test_strip_money_drops_integers_too():
    assert strip_money({"unit_price": 5, "operations": [{"hour_rate": 1}], "name": "x"}) == {
        "operations": [{}],
        "name": "x",
    }


@pytest.mark.asyncio
async def test_middleware_reads_a_lowercase_scheme():
    seen: dict = {}

    async def app(scope, receive, send):
        seen["sees"] = sees_money()
        seen["body"] = json.loads((await receive())["body"])

    async def receive():
        return {"type": "http.request", "body": b'{"price": "1"}', "more_body": False}

    scope = {"type": "http", "headers": [(b"authorization", f"bearer  {_token(None)}".encode())]}
    await HideMoneyMiddleware(app, SECRET)(scope, receive, lambda m: None)
    assert seen == {"sees": False, "body": {}}


def test_export_leaves_out_money_columns():
    from datetime import UTC, datetime

    from dsystem.export.columns import MONEY, QUANTITY, Column
    from dsystem.export.sheet import Sheet, shown_to_caller
    from dsystem.money_access import _sees_money

    sheet = Sheet(
        title="t",
        columns=[Column("name", 10), Column("price", 10, MONEY), Column("quantity", 10, QUANTITY)],
        rows=[],
        lang="ru",
        zone=UTC,
        generated_at=datetime.now(UTC),
    )
    assert len(shown_to_caller(sheet, [["a", 1, 2]]).columns) == 3
    token = _sees_money.set(False)
    try:
        shown = shown_to_caller(sheet, [["a", 1, 2]])
    finally:
        _sees_money.reset(token)
    assert [column.key for column in shown.columns] == ["name", "quantity"]
    assert shown.rows == [["a", 2]]


def test_a_map_of_amounts_is_masked_whole():
    from dsystem.money_access import without_money

    body = {"by_currency": {"USD": "10.00", "UZS": "120000.00"}, "amounts": {"a": "5.00"}, "old_unit_cost": "3.50"}
    assert without_money(body) == {
        "by_currency": {"USD": None, "UZS": None},
        "amounts": {"a": None},
        "old_unit_cost": None,
    }


def test_an_unreadable_response_is_withheld():
    from dsystem.money_access import _rewrite, without_money

    assert _rewrite(b"not json", without_money, b"null") == b"null"
