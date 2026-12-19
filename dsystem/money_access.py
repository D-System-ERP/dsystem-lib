"""Who sees money: prices, sums, costs, totals, stock value, payments, margins, debts.

2026-12-08, the owner: the KTO, production and warehouse roles must see no money anywhere — lists, documents,
specifications, stock, projects, pickers, exports, print forms. Seeing it is the ``price.view`` grant; their
templates do not hold it and a role of their kind cannot be given it (auth clamps a kind role to its template).

A caller without it gets every money field of a JSON response as ``null`` — the key stays, so a client reads the
same shape — and every money field of a JSON request body dropped, so a form that loaded those nulls and sends
them back changes no price. Quantities stay. Money is told by the key and by the value: a money value is a decimal
string (or a float), so an integer ``total`` — a page's row count — is never touched: every service serialises its
decimals as strings. A map of amounts (``MONEY_CONTAINERS``) is masked whole. A response body the mask cannot read —
not JSON, or compressed — is withheld (``null``), never passed on. An export leaves out its
money columns (``dsystem.export``).
"""

import json
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

import jwt

MONEY_KEYS = frozenset(
    {
        # prices
        "price",
        "unit_price",
        "unit_price_base",
        "original_unit_price",
        "min_price",
        "min_unit_price",
        "offer_price",
        "offer_unit_price",
        "start_price",
        "calculated_cost_unit_price",
        "cost_unit_price",
        # costs
        "cost",
        "cost_price",
        "unit_cost",
        "previous_unit_cost",
        "material_cost",
        "total_cost",
        "cost_total",
        "cost_base",
        "cost_amount",
        "priced_cost_amount",
        "extra_cost",
        "operations_cost",
        "production_cost",
        "quoted_cost",
        "logistics_cost",
        "inherited_logistics_cost",
        "start_cost",
        "hour_rate",
        "materials",
        "operations",
        "extra",
        # amounts and totals
        "amount",
        "amount_base",
        "amount_in_base",
        "amount_out_base",
        "base_amount",
        "allocated_amount",
        "allocated_in_base",
        "allocated_out_base",
        "unallocated_amount",
        "unallocated_in_base",
        "unallocated_out_base",
        "document_amount",
        "partner_amount",
        "gross_amount",
        "gross_amount_base",
        "subtotal",
        "total",
        "total_base",
        "total_amount_base",
        "total_with_tax",
        "total_with_tax_base",
        "tax_amount",
        "tax_amount_base",
        "tax_base",
        "manual_amount",
        "manual_tax_amount",
        "fixed_amount",
        "unit_base",
        "discount_amount",
        "discount_amount_base",
        "shipping_amount",
        "logistics_amount",
        "logistics_amount_base",
        "logistics_base",
        "copied_amount",
        "closed_amount",
        "open_amount",
        "credited_amount",
        "credited_amount_base",
        "due_amount",
        "due_amount_base",
        "due_total",
        "paid_amount",
        "paid_amount_base",
        "paid_total",
        "invoiced_total",
        "rounding_adjustment",
        "exchange_diff_base",
        "expected_amount",
        "expected_amount_base",
        "offer_amount",
        "offer_amount_base",
        "margin_amount",
        "min_amount",
        "credit_limit",
        # partners, balances, ledgers
        "balance_negative_base",
        "balance_positive_base",
        "closed_base",
        "open_base",
        "closed_total_base",
        "open_total_base",
        "net_base",
        "payable_base",
        "payable_change_base",
        "payable_decrease_base",
        "payable_increase_base",
        "receivable_base",
        "receivable_change_base",
        "receivable_decrease_base",
        "receivable_increase_base",
        "opening_payable_base",
        "opening_receivable_base",
        "opening_base",
        "closing_base",
        "purchases_base",
        "sales_base",
        "received_base",
        "shipped_base",
        "returned_by_customer_base",
        "returned_to_vendor_base",
        "credit",
        "debit",
        "credit_total",
        "debit_total",
        "increase_base",
        "decrease_base",
        "income_base",
        "expense_base",
        # stock value
        "value",
        "value_in",
        "value_out",
        "in_value",
        "out_value",
        "opening_value",
        "closing_value",
        "stock_value_base",
        "stock_sale_value_base",
        # a cost adjustment's revaluation, margins
        "old_cost",
        "old_unit_cost",
        "new_unit_cost",
        "delta_value",
        "sold_share_delta",
        "per_unit",
        "markup_percent",
        "margin_percent",
    }
)

# Keys whose whole value is money however deep it goes: a map of ids or currencies to amounts.
MONEY_CONTAINERS = frozenset(
    {"amounts", "by_currency", "unit_prices", "operation_costs", "expenses", "billed", "invoiced", "in_base"}
)

_sees_money: ContextVar[bool] = ContextVar("sees_money", default=True)


def sees_money() -> bool:
    """False while a request of a caller without ``price.view`` is served."""
    return _sees_money.get()


def holds_view(payload: dict, resource: str) -> bool:
    """A decoded access token's ``<resource>.view``: superusers always; ``p`` holds a resource's four action scopes,
    the first of them the view (``_`` none)."""
    if payload.get("is_superuser"):
        return True
    scopes = (payload.get("p") or {}).get(resource) or ""
    return bool(scopes) and scopes[0] != "_"


_TOKEN_ACTIONS = ("view", "create", "update", "delete")


def holds_action(payload: dict, resource: str, action: str) -> bool:
    """A decoded access token's ``<resource>.<action>``, read as ``holds_view`` reads the view: superusers always, else
    that action's place of the four in ``p``."""
    if payload.get("is_superuser"):
        return True
    scopes = (payload.get("p") or {}).get(resource) or ""
    place = _TOKEN_ACTIONS.index(action)
    return len(scopes) > place and scopes[place] != "_"


def holds_money(payload: dict) -> bool:
    """A decoded access token's ``price.view``."""
    return holds_view(payload, "price")


def _is_money(value: Any) -> bool:
    if isinstance(value, bool) or isinstance(value, int):
        return False
    if isinstance(value, float):
        return True
    if isinstance(value, str):
        try:
            float(value)
        except ValueError:
            return False
        return True
    return False


def _all_money(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _all_money(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_all_money(item) for item in value]
    return None if _is_money(value) else value


def without_money(value: Any) -> Any:
    """A response body with every money value ``null``."""
    if isinstance(value, dict):
        return {
            key: (
                _all_money(item)
                if key in MONEY_CONTAINERS
                else None
                if key in MONEY_KEYS and _is_money(item)
                else without_money(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [without_money(item) for item in value]
    return value


def strip_money(value: Any) -> Any:
    """A request body without its money keys."""
    if isinstance(value, dict):
        return {key: strip_money(item) for key, item in value.items() if key not in MONEY_KEYS or not _sent(item)}
    if isinstance(value, list):
        return [strip_money(item) for item in value]
    return value


def _sent(item: Any) -> bool:
    return item is None or (isinstance(item, int) and not isinstance(item, bool)) or _is_money(item)


Message = dict
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


def _json(content_type: bytes | None, absent: bool) -> bool:
    """A JSON body: any ``*/json`` or ``*+json`` type, in any case — and, for a request, none at all, which FastAPI
    reads as JSON too."""
    if not content_type:
        return absent
    kind = content_type.split(b";", 1)[0].strip().lower()
    return kind.endswith(b"/json") or kind.endswith(b"+json")


def _rewrite(body: bytes, change: Callable[[Any], Any], unreadable: bytes | None = None) -> bytes:
    """The body changed; one that is not JSON stays as it is — or, for a response, becomes ``unreadable``: a body the
    mask cannot read is never passed through (fail closed)."""
    if not body:
        return body
    try:
        return json.dumps(change(json.loads(body)), ensure_ascii=False, separators=(",", ":")).encode()
    except (ValueError, UnicodeDecodeError):
        return body if unreadable is None else unreadable


def _header(scope: Message, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", ()):
        if key == name:
            return value
    return None


Passes = Callable[[Message, dict], bool]


class HideMoneyMiddleware:
    """Masks money for a bearer token without ``price.view``; any other request passes untouched.

    ``passes`` lets a service send one route's money to a caller who holds a narrower grant for it: it hears the
    request's scope and the decoded token, and a True leaves that request unmasked (2026-12-19: the KTO's
    ``project_price.view`` on a project's material prices, and ``project_price.update`` on writing them). The route
    itself still checks the grant.
    """

    def __init__(self, app, jwt_secret: str, jwt_algorithm: str = "HS256", passes: Passes | None = None):
        self.app = app
        self.jwt_secret = jwt_secret
        self.jwt_algorithm = jwt_algorithm
        self.passes = passes

    def _hides(self, scope: Message) -> bool:
        scheme, _, credentials = (_header(scope, b"authorization") or b"").decode("latin-1").strip().partition(" ")
        if scheme.lower() != "bearer" or not credentials.strip():
            return False
        try:
            payload = jwt.decode(credentials.strip(), self.jwt_secret, algorithms=[self.jwt_algorithm])
        except jwt.PyJWTError:
            return False
        if payload.get("type") != "access" or holds_money(payload):
            return False
        return self.passes is None or not self.passes(scope, payload)

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._hides(scope):
            await self.app(scope, receive, send)
            return
        token = _sees_money.set(False)
        try:
            await self.app(scope, self._receive(scope, receive), self._send(send))
        finally:
            _sees_money.reset(token)

    def _receive(self, scope: Message, receive: Receive) -> Receive:
        if not _json(_header(scope, b"content-type"), absent=True):
            return receive
        done = False

        async def stripped() -> Message:
            nonlocal done
            if done:
                return await receive()
            body = b""
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    return message
                body += message.get("body", b"")
                if not message.get("more_body", False):
                    break
            done = True
            body = _rewrite(body, strip_money)
            return {"type": "http.request", "body": body, "more_body": False}

        return stripped

    def _send(self, send: Send) -> Send:
        start: Message | None = None
        chunks: list[bytes] = []

        async def masked(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                headers = dict(message.get("headers") or [])
                if not _json(headers.get(b"content-type"), absent=False):
                    start = None
                    await send(message)
                    return
                start = message
                return
            if start is None or message["type"] != "http.response.body":
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body", False):
                return
            body = b"".join(chunks)
            encoding = dict((k.lower(), v) for k, v in start.get("headers") or []).get(b"content-encoding", b"identity")
            # A compressed body cannot be read: it is withheld rather than passed on unmasked.
            body = (
                b"null"
                if encoding.strip().lower() not in (b"", b"identity")
                else _rewrite(body, without_money, b"null")
            )
            headers = [
                (k, v)
                for k, v in start.get("headers") or []
                if k.lower() not in (b"content-length", b"content-encoding")
            ]
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body, "more_body": False})

        return masked
