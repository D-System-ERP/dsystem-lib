from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from dsystem.events.schemas import CONTRACTS, PartnerV1, UserV1, dump_payload, validate_payload


def test_every_contract_has_a_versioned_model():
    for key, model in CONTRACTS.items():
        assert model.__name__.endswith("V1"), key


def test_unknown_fields_are_ignored_and_types_coerced():
    payload = validate_payload(
        "user.created",
        {"id": str(uuid4()), "organization_id": str(uuid4()), "email": "a@b.uz", "future_field": 1},
    )
    assert isinstance(payload, UserV1)
    assert not hasattr(payload, "future_field")


def test_missing_required_field_fails():
    with pytest.raises(ValidationError):
        validate_payload("user.created", {"id": str(uuid4())})


def test_dump_is_json_safe():
    partner = PartnerV1(id=uuid4(), organization_id=uuid4(), code="P10001", name="Acme", credit_limit="1000.5")
    dumped = dump_payload(partner)
    assert dumped["credit_limit"] == "1000.5"
    assert isinstance(dumped["id"], str)


def test_unknown_routing_key_passes_through():
    assert validate_payload("something.else", {"a": 1}) == {"a": 1}


def test_operations_contracts_registered():
    for key in (
        "product.created",
        "product.updated",
        "product.deleted",
        "warehouse.created",
        "warehouse.updated",
        "warehouse.deleted",
        "uom.created",
        "uom.updated",
        "price_list.updated",
        "stock.moved",
        "stock.reserved",
        "stock.unreserved",
        "stock.revalued",
        "stock.snapshot_taken",
        "cost_price.changed",
        "payment_term.updated",
        "opportunity.won",
        "document.created",
        "document.confirmed",
        "document.shipped",
        "document.fulfilment_changed",
        "payment.confirmed",
        "payment.cancelled",
        "payment.over_allocated",
        "balance.changed",
        "balance.snapshot_taken",
        "document.invoiced",
        "document.credited",
        "document.reopened",
        "efaktura.status_changed",
        "contract.created",
        "manual_entry.confirmed",
    ):
        assert key in CONTRACTS, key


def test_stock_moved_decimals_survive_round_trip():
    from dsystem.events.schemas import StockMovedV1

    org, product, warehouse, document = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(tz=timezone.utc)
    payload = dump_payload(
        StockMovedV1(
            id=uuid4(),
            organization_id=org,
            product_id=product,
            product_name="Bolt",
            warehouse_id=warehouse,
            warehouse_name="Main",
            document_id=document,
            document_kind="purchase",
            document_stage="receipt",
            direction="in",
            reason="document",
            quantity=Decimal("10.5"),
            unit_cost=Decimal("2.333333"),
            value=Decimal("24.5"),
            occurred_at=now,
            document_date=now,
        )
    )
    checked = validate_payload("stock.moved", payload)
    assert checked.quantity == Decimal("10.5") and checked.unit_cost == Decimal("2.333333")


def test_notification_carries_translation_keys_and_stays_readable_without_them():
    base = {"id": str(uuid4()), "organization_id": str(uuid4()), "title": "SA-1 confirmed", "kind": "document"}
    plain = validate_payload("notification.created", base)
    assert plain.title_key is None and plain.params == {}
    keyed = validate_payload(
        "notification.created", {**base, "title_key": "notification.document.confirmed", "params": {"code": "SA-1"}}
    )
    assert keyed.title_key == "notification.document.confirmed" and keyed.params == {"code": "SA-1"}


def test_closed_header_carries_an_optional_partner_amount():
    header = {
        "id": str(uuid4()),
        "organization_id": str(uuid4()),
        "code": "SA10008",
        "kind": "sale",
        "stage": "sale",
        "status": "closed",
        "version": 3,
        "legal_entity_id": str(uuid4()),
        "currency_code": "UZS",
        "total": "425600",
        "total_base": "425600",
        "document_date": datetime(2026, 10, 2, tzinfo=timezone.utc).isoformat(),
    }
    assert validate_payload("document.closed", header).partner_amount is None
    closed = validate_payload("document.closed", {**header, "partner_amount": "106400"})
    assert closed.partner_amount == Decimal("106400")
    confirmed = validate_payload("document.confirmed", header)
    assert confirmed.partner_amount == Decimal("0")


def test_project_events_carry_the_project_and_its_step_or_status():
    from dsystem.events.schemas import ProjectStatusChangedV1, ProjectStepV1, contract_for

    assert contract_for("project.step_done") is ProjectStepV1
    assert contract_for("project.step_undone") is ProjectStepV1
    assert contract_for("project.status_changed") is ProjectStatusChangedV1
    step = ProjectStepV1.model_validate(
        {"organization_id": str(uuid4()), "project_id": str(uuid4()), "step": "specification", "extra": 1}
    )
    assert step.step == "specification" and step.actor_id is None
    status = ProjectStatusChangedV1.model_validate(
        {"organization_id": str(uuid4()), "project_id": str(uuid4()), "status": "lost"}
    )
    assert status.previous_status is None


def test_a_decided_notification_names_its_target_and_outcome():
    target = uuid4()
    payload = validate_payload(
        "notification.decided",
        {
            "organization_id": str(uuid4()),
            "target_id": str(target),
            "outcome": "accepted",
            "at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert payload.target_id == target and payload.title_keys is None and payload.params == {}
