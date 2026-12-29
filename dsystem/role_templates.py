"""Default role blueprints seeded into every new organization.

Keys are ``"<resource>.<action>"`` and values the scope — or the scope and the
document stages it is limited to (``role_permissions.stage_filter``); anything
absent is no access. ``Admin`` is the organization's own administrator role (see
``ORG_ADMIN_ROLE_NAME``) — not the platform ``is_superuser`` flag.
"""

from typing import Final

from dsystem.permissions import ACTIONS, RESOURCES, actions_for

Grant = str | tuple[str, tuple[str, ...]]


def _full(*resources: str, scope: str = "all") -> dict[str, str]:
    return {f"{r}.{a}": scope for r in resources for a in actions_for(r)}


def _view(*resources: str, scope: str = "all") -> dict[str, str]:
    return {f"{r}.view": scope for r in resources}


def _staged(scope: str, stages: tuple[str, ...], *keys: str) -> dict[str, Grant]:
    return {key: (scope, stages) for key in keys}


ADMIN: Final[dict[str, str]] = {f"{r}.{a}": "all" for r in RESOURCES for a in actions_for(r)}

SALES: Final[dict[str, str]] = {
    # «Бизнес-процессы» is a grant of its own beside «Проекты» (2026-12-21, the owner: «role larga biznes protsessni yoqib
    # o'chiradigan qilishimiz kerak»): a role that sees the projects sees them as before until it is switched off.
    "business_process.view": "all",
    **_full("partner", "bank_account", "opportunity", "project", "activity", "task", scope="own"),
    **_view("partner", "opportunity", "activity", "board", "task", "notification", "contract"),
    **{
        "partner.create": "all",
        "opportunity.create": "all",
        "project.create": "all",
        "activity.create": "all",
        "task.create": "all",
    },
    # A seller runs the whole sale flow, a colleague's draft too (2026-11-05, the owner: «sales flow dagi hamma narsani
    # to'liq control»).
    **_full("sale"),
    "supply_request.create": "all",
    # A seller asks production and the buyers for what a sale lacks, and sees only the requests they sent (2026-11-04,
    # the owner).
    **_staged("own", ("request",), "manufacture.view", "manufacture.create", "purchase.view", "purchase.create"),
    **_view("product", "packaging", "warehouse", "stock", "cost_adjustment", "uom", "price_list"),
    # A seller adds and changes products wherever a product is picked or listed, and a partner's group and industry
    # from their pickers (2026-11-30, the owner).
    "product.create": "all",
    "product.update": "all",
    "lookup.create": "all",
    "lookup.update": "all",
    # A seller adds a sale contract and changes their own, and prints its number on the offer (2026-12-01, the owner:
    # «sales manager rolida contract qosholishi va korolishi kerak»).
    "contract.create": "all",
    "contract.update": "own",
    # «Налоги», «Скидки», «Платёжные условия», «Этапы» and «ИИ» are grants of their own (2026-12-11, gofur: a role could
    # not switch the tab off) — each held as its parent grant (product, partner, opportunity) was.
    **_full("payment_term", "opportunity_stage", scope="own"),
    **{"payment_term.view": "all", "payment_term.create": "all"},
    **{"opportunity_stage.view": "all", "opportunity_stage.create": "all"},
    **_full("tax", "discount"),
    "currency.view": "all",
    "price.view": "all",
    "dashboard.view": "own",
    "report.view": "own",
    "lookup.view": "all",
    "legal_entity.view": "own",
    "user.view": "all",
    "team.view": "all",
}

PURCHASE: Final[dict[str, Grant]] = {
    "project.view": "own",
    "business_process.view": "all",
    **_full("partner", "bank_account", "activity", "task", scope="own"),
    **_view("partner", "activity", "board", "task", "notification", "contract"),
    **{"partner.create": "all", "activity.create": "all", "task.create": "all"},
    # A buyer changes every partner, a colleague's too; deletes only their own (2026-12-28, the owner: «zakup rolidagi
    # odam kontragentni faqat ozi qoshganini emas qolganlar qoshganini ham ozgartirolishi kerak»).
    "partner.update": "all",
    # A buyer runs the whole purchase flow (2026-11-05, the owner).
    **_full("purchase"),
    # A receipt's invoice is a `sale` document at the `invoice` stage (operations `RESOURCE_BY_KIND`): the buyer
    # makes it, reads it under Purchase's «Исходящие платежи» and deletes a draft of theirs.
    **_staged("own", ("invoice",), "sale.view", "sale.create", "sale.update", "sale.delete"),
    **_view("product", "packaging", "warehouse", "stock", "cost_adjustment", "uom", "price_list", "payment"),
    # A buyer brings a product the catalogue lacks as an alternative to a specification's material (2026-11-09, the
    # owner: «buyerga + button ham qoshamiz yangi tovarni qoshib ketaolishi uchun»).
    "product.create": "all",
    # As a seller: changes products, and adds and changes a partner's group and industry (2026-11-30, the owner).
    "product.update": "all",
    "lookup.create": "all",
    "lookup.update": "all",
    # As a seller: «Платёжные условия», «Налоги» and «Скидки» held as `partner` and `product` are (2026-12-11).
    **_full("payment_term", scope="own"),
    **{"payment_term.view": "all", "payment_term.create": "all"},
    **_full("tax", "discount"),
    "cost.view": "all",
    "price.view": "all",
    "dashboard.view": "own",
    "report.view": "own",
    "lookup.view": "all",
    "legal_entity.view": "own",
    "user.view": "all",
    "team.view": "all",
}

WAREHOUSE: Final[dict[str, Grant]] = {
    "project.view": "own",
    "business_process.view": "all",
    **_full("warehouse", "stock", "cost_adjustment", "inventory_count", "transfer", "write_off"),
    # «Задачи» and «Выдача материалов» are grants of their own (2026-12-10, gofur: a role could not switch them off).
    **_full("warehouse_task", "material_release"),
    **_view(
        "partner",
        "sale",
        "purchase",
        "manufacture",
        "product",
        "packaging",
        "uom",
        "bom",
        "price_list",
        "notification",
        "board",
        "task",
        "payment_term",
        "tax",
        "discount",
    ),
    "sale.update": "all",
    "purchase.update": "all",
    # The warehouse makes and confirms the receipts and shipments, and asks for what is short (2026-11-04, the owner).
    **_staged("all", ("shipment",), "sale.create"),
    **_staged("all", ("request", "receipt"), "purchase.create"),
    "task.create": "all",
    "task.update": "own",
    "dashboard.view": "all",
    "report.view": "all",
    "lookup.view": "all",
    "legal_entity.view": "own",
    "user.view": "all",
    "team.view": "all",
}

ACCOUNTANT: Final[dict[str, Grant]] = {
    "project.view": "own",
    "business_process.view": "all",
    **_full("payment", "contract", "manual_entry", "currency", "bank_account"),
    **_view(
        "partner",
        "sale",
        "purchase",
        "manufacture",
        "product",
        "warehouse",
        "stock",
        "cost_adjustment",
        "inventory_count",
        "price_list",
        "notification",
        "tax",
        "discount",
    ),
    # Everything of the money, the invoices too (2026-11-04, the owner): an invoice is a `sale` at the `invoice` stage.
    **_staged("all", ("invoice",), "sale.create", "sale.update"),
    "employee.view": "all",
    "cost.view": "all",
    "price.view": "all",
    # An accountant adds and changes partners (2026-11-25, the owner).
    "partner.create": "all",
    "partner.update": "all",
    **{f"payment_term.{a}": "all" for a in ("view", "create", "update")},
    "legal_entity.view": "own",
    "legal_entity.update": "own",
    "dashboard.view": "all",
    "report.view": "all",
    "audit.view": "all",
    "lookup.view": "all",
    "user.view": "all",
    "team.view": "all",
}

PRODUCTION: Final[dict[str, Grant]] = {
    "project.view": "own",
    "business_process.view": "all",
    **_full("manufacture", "bom"),
    **_view(
        "product",
        "packaging",
        "warehouse",
        "stock",
        "cost_adjustment",
        "uom",
        "transfer",
        "notification",
        "board",
        "task",
        "tax",
        "discount",
    ),
    "transfer.create": "all",
    "transfer.update": "own",
    # Scrap is written off from its production (`write_off:create`) and read in «Отчёт по браку» (`write_off:view`).
    "write_off.create": "all",
    "write_off.view": "own",
    # The raw materials a production lacks go to the buyers as a purchase request (2026-11-04, the owner).
    **_staged("all", ("request",), "purchase.view", "purchase.create"),
    **_staged("own", ("request",), "purchase.update"),
    "task.create": "all",
    "task.update": "own",
    "dashboard.view": "all",
    "report.view": "own",
    "lookup.view": "all",
    "legal_entity.view": "own",
    "user.view": "all",
    "team.view": "all",
}

LOADER: Final[dict[str, str]] = {
    "project.view": "own",
    "business_process.view": "all",
    **_view(
        "sale",
        "purchase",
        "transfer",
        "product",
        "warehouse",
        "warehouse_task",
        "stock",
        "cost_adjustment",
        "notification",
        "task",
        "tax",
        "discount",
    ),
    "sale.update": "all",
    "purchase.update": "all",
    "transfer.update": "all",
    "task.update": "own",
    "user.view": "all",
    "team.view": "all",
}

# The people: employees, their payslips and debts, and the users they sign in as (2026-11-04, the owner).
HR: Final[dict[str, str]] = {
    **_full("employee", "payslip", "employee_debt", "user"),
    # HR gives and changes a person's role, one wider than their own too, never makes a role (2026-12-22, the owner: «hr
    # rolida odamni qoshib o'zgartirolishi kerak role qoshishi va rolini ham o'zgartirolsin»), and keeps what is written
    # of the person — skills, experience, certificates — which only HR, an admin and the person read.
    **_full("role_assignment", "user_info"),
    **_view("team", "role", "notification", "board", "task", "price"),
    "task.create": "all",
    "task.update": "own",
    "dashboard.view": "own",
    "report.view": "own",
    "lookup.view": "all",
    "legal_entity.view": "own",
}

# The design office («КТО», 2026-11-04, the owner): only the specifications, the stock levels, the catalogue and the
# projects — our product for each tender row, a new product or raw material, its specification and materials.
KTO: Final[dict[str, str]] = {
    **_full("bom"),
    **{f"product.{a}": "all" for a in ("view", "create", "update")},
    **_full("tax", "discount"),
    **{f"project.{a}": "all" for a in ("view", "update")},
    "business_process.view": "all",
    # The KTO reads the prices the buyers put on a project's raw materials, beside those materials and nowhere else
    # (2026-12-19, the owner) — every other money stays hidden without `price.view` — and types them there too (the
    # owner, the same evening: «kto da projectdagi narxlar korinsin va edit qilaolsin»).
    "project_price.view": "all",
    "project_price.update": "all",
    # The KTO starts projects too, tenders and business processes alike (2026-12-07, the owner: «kto role da project
    # qoshish ni permissionini ochish kerak»); the customer is picked from `/partners/options`, which `project.create`
    # opens, so no partner grant comes with it.
    "project.create": "all",
    **_view("packaging", "uom", "stock", "notification"),
    # The KTO adds units and changes them, as the specifications need (2026-12-01, the owner: «kto role dagi odam uom ni
    # change qilaolishi va qosholishi kerak»).
    "uom.create": "all",
    "uom.update": "all",
    # The project's KTO picks one of the alternatives a buyer offers for a material, inside the purchase document
    # (2026-11-09, the owner): `own` reaches the documents that ask them (operations `attrs.reviewer_ids`).
    **_staged("own", ("request", "order", "purchase"), "purchase.view"),
    "lookup.view": "all",
    "legal_entity.view": "own",
    "user.view": "all",
    "team.view": "all",
}

# Everybody may connect their own Claude (2026-12-29, gofur): it does what the role allows and nothing more, and only in a
# company that switched MCP on. A role loses it, or keeps reading only, in the role's own table.
_MCP: Final[dict[str, Grant]] = _full("mcp")

_TEMPLATES: Final[dict[str, dict[str, Grant]]] = {
    "Admin": ADMIN,
    "Sales": SALES,
    "Purchase": PURCHASE,
    "Warehouse": WAREHOUSE,
    "Accountant": ACCOUNTANT,
    "Production": PRODUCTION,
    "Loader": LOADER,
    "HR": HR,
    "KTO": KTO,
}
TEMPLATES: Final[dict[str, dict[str, Grant]]] = {name: {**grants, **_MCP} for name, grants in _TEMPLATES.items()}

# A static role's kind and the template its grants are cut from (2026-11-04, the owner: a role is one of these, or
# its own — a role with no kind keeps the grants it is given).
ROLE_KINDS: Final[dict[str, str]] = {
    "admin": "Admin",
    "sale": "Sales",
    "purchase": "Purchase",
    "manufacture": "Production",
    "warehouse": "Warehouse",
    "accountant": "Accountant",
    "hr": "HR",
    "kto": "KTO",
}


def template_grants(template: dict[str, Grant]) -> dict[tuple[str, str], tuple[str, tuple[str, ...] | None]]:
    """Every grant of a template as ``{(resource, action): (scope, stages)}`` — ``stages`` None for every stage."""
    grants: dict[tuple[str, str], tuple[str, tuple[str, ...] | None]] = {}
    for key, grant in template.items():
        resource, action = key.split(".", 1)
        grants[(resource, action)] = (grant, None) if isinstance(grant, str) else grant
    return grants


def expand_template(template: dict[str, Grant]) -> dict[str, dict[str, str | None]]:
    nested: dict[str, dict[str, str | None]] = {r: {a: None for a in ACTIONS} for r in RESOURCES}
    for (resource, action), (scope, _) in template_grants(template).items():
        if resource in nested and action in nested[resource]:
            nested[resource][action] = scope
    return nested
