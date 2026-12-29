# dsystem (shared lib) — Claude notes

Installed into every service with `pip install -e ../lib`. A change here lands in all six at once — run the
service suites, not just `lib`'s.

## Layout

`dsystem/` — `models/` (Base, mixins, replica models), `repositories/base.py` (`TenantRepository`,
`_base_query` = org filter + soft delete), `schemas/` (AppSchema, values, file refs), `dependencies/`
(`auth.py` JWT + `Requires` + role-version checks, `service_auth.py`, `guards.py` `or_404`/`check_version`),
`events/` (publisher, consumer with DLQ, outbox relay, envelope, `schemas.py` contract registry,
`replica_sync.py` + partner/legal-entity/user sync), `middleware/` (audit, idempotency, rate limit, cancel-on-disconnect),
`handlers.py` (error envelope + i18n), `i18n.py`, `observability.py` (Sentry + Prometheus), `storage.py` /
`public_storage.py` (R2), `money.py`, `uom.py`, `sequences.py`, `permissions.py`, `role_templates.py`,
`locale/` (the 31 generic keys every service copies), `chat.py` + `record_chat.py` (a record's notes as a chat:
`<@id>`/`<@all>` parsing, who hears what, reactions, pins, read marks, `feed.*` events — `RecordChat` is subclassed
per record kind in crm and operations).

## Rules that bite

- This is a **port of TheCargo's `thecargo` lib**: keep its structure and naming, adapt only the domain. The
  15 comments left in `dependencies/auth.py`, `middleware/audit.py`, `models/__init__.py` and `permissions.py`
  are inherited — do not add new ones.
- `events/schemas.py` is the contract registry. A new event needs an entry there *and* a payload builder test
  in the publishing service (`test_event_contracts.py`).
- Middleware answers before the app's exception handlers, so anything that returns a JSON error from a
  middleware translates itself (`_error` in `middleware/idempotency.py` is the pattern).
- `observability.setup_metrics(app)` is installed once per process and is idempotent; the collector names are
  fixed by `infra/monitoring` — changing them breaks the dashboards and alerts.
- The outbox relay reports `dsystem_outbox_pending` every 12 ticks (≈1 min); the backlog alert has no other
  signal.
- Cache writes that touch more than one key go through `cache_set_many` (one pipeline), not a loop.
- `locale/` here is the baseline every service copies; a new generic key must be added to all five locale
  directories, or the services' `test_i18n.py` will not see it.
- `business_process.view` (2026-12-21) opens «Бизнес-процессы» — the sale-kind projects — apart from `project.view`;
  every template that holds `project.view` holds it too, so a static role keeps the page until it is switched off.
- `role_assignment.update` (2026-12-22) lets its holder give and change people's roles beyond their own grants — auth
  still refuses the Admin role and any role that manages roles; `user_info` (view/update) opens a person's information
  and files. The Admin and HR templates hold both.
- `mcp` (2026-12-29) is a person's own Claude connected over MCP: `view` reads, `update` writes, always within the role's
  other grants. Every template holds both; the company's switch is auth's (`settings.mcp_enabled`), off by default.
- The Purchase template changes every partner (`partner.update: all`, 2026-12-28, the owner), and deletes one, writes
  its bank accounts and changes payment terms only as `own`. A template change reaches existing roles only through an
  auth migration (`5d6e7f8a9b0c`).
- An `Idempotency-Key` never keeps a `401` (2026-12-24): the client refreshes its session and repeats the request under
  the same key. Nor a crash, nor a body that is not text.
- `closed_session_key(sid)` (2026-12-24): auth sets it when one session ends, `get_current_user` refuses that session's
  access token with `401 token_revoked`; without it the token lived on for up to half an hour.
- **Every request is counted** (2026-12-25, gofur; `middleware/rate_limit.py`, `rate_counter.py`). By **user** when the
  token is ours, by address only without one: a whole office shares an address. Per service: 600 a minute and 6000 an
  hour for a person, 300 / 3000 for an address, 30 / 300 for `.xlsx` and `.pdf`;
  `RATE_LIMIT_USER|ADDRESS|FILES|ENABLED` in a service's `.env` change them. A path of its own goes in `rules` in
  `app/main.py` (crm: `/push/`). It sits inside CORS and outside `IdempotencyMiddleware`, whose keys never keep a
  `429`. A valid `X-Service-Secret` is not counted. Redis away, each worker counts for itself.
- The caller's address is `utils/client_address.py`: the LAST of `X-Forwarded-For`. The first is what the caller wrote.
- `RateCounter` counts on arrival and gives back (auth's sign-ins): a check before and a count after let a burst through.
- A `*_file_id` a request names goes through `files.require_own_file` before it is saved (2026-12-24): reads answer it
  as a signed URL, so an id taken as sent opened another organization's file.
- A null in a column that takes none is `422 validation.field_required` naming the column, and a number or a text a
  column cannot hold, sent in a save, is `422 common.value_out_of_range` (2026-12-24): both were a `500`. A read that
  overflows stays a `500`: that is ours. `handlers.py`, `integrity_exception_handler` / `database_exception_handler`.
- `notification.decided` (2026-12-25, gofur: an accepted request turns green): a service says what its notifications
  asked for was answered — by `target_id`, not by the notification's id, which no producer keeps. crm alone reads it.

## Verify

`make lint && make test`, then at minimum `cd ../auth && make test` (JWT, role version, i18n) and
`cd ../operations && make test` (outbox, replicas, money).
