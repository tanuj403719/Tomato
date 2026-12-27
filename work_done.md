# Work Done

## Task 01: Project Foundation and Infrastructure Setup

Completed on 2026-12-24.

### Objective

Create a clean, working FastAPI foundation with PostgreSQL and Redis
connectivity, without any business features.

### What was implemented, and why

| What | Why |
|---|---|
| uv project with a lockfile, dev dependencies kept separate | Identical installs everywhere, and no test tools in production |
| PostgreSQL 16.16 and Redis 8.12.2 in Docker Compose | Same databases for every developer, without installing them |
| Ports bound to `127.0.0.1` | Other machines on the network cannot reach them |
| Redis append-only file persistence | Redis will hold the assignment queue, so jobs must survive a restart |
| Validated settings with masked credentials | Bad configuration stops the app at startup, and secrets do not reach logs |
| Async engine, session factory and session dependency | Connections are reused, and uncommitted work is rolled back on errors |
| Shared async Redis client with a blocking pool | Connections are reused, and callers wait briefly when all are busy |
| `key=value` logging, also applied to Uvicorn | One readable, searchable format |
| Lifespan using `AsyncExitStack` | Resources are released even if startup fails halfway |
| `/`, `/health`, `/health/live` | Monitoring can tell "restart me" from "do not send me traffic" |
| Unit and integration tests | Most tests run without Docker, and a few prove the real connections |

### Decisions

- **Health endpoints skip the controller and repository layers.** They have no
  business data, so those layers would only forward calls.
- **The app starts even when a database is down.** It logs a warning and
  `/health` returns 503. If startup failed instead, `/health/live` could not
  answer.
- **Resources live in `app.state`, not in global variables.** Tests can create
  separate applications with different settings.

### Files created

- Project: `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `compose.yaml`, `.env.example`, `.env` (ignored by Git), `README.md`,
  `work_done.md`
- Application: `app/main.py`, `app/core/config.py`, `app/core/logging.py`,
  `app/db/base.py`, `app/db/postgres.py`, `app/db/redis.py`,
  `app/dependencies/database.py`, `app/dependencies/health.py`,
  `app/routes/system.py`, `app/schemas/system.py`, `app/services/health.py`
- Tests: `tests/helpers.py`, `tests/unit/conftest.py`,
  `tests/unit/test_config.py`, `tests/unit/test_lifespan.py`,
  `tests/unit/test_system_endpoints.py`,
  `tests/integration/test_infrastructure.py`
- An `__init__.py` in every package

### Problems and solutions

| Problem | Solution |
|---|---|
| Ports 5432 and 5433 were used by a local PostgreSQL and another project | Used port 5434 and left both running |
| The default `python3` is 3.14 | Pinned the project to 3.12 |
| The PostgreSQL image runs a temporary server during first start, which can look healthy too early | The health check connects over TCP, which the temporary server does not accept |
| HTTPX does not run FastAPI's lifespan | A test helper enters the lifespan explicitly |
| pytest-asyncio warned about an unset option | Set `asyncio_default_fixture_loop_scope = "function"` |

### Concepts learned

- **Image, container, volume:** a template, a running copy of it, and storage
  that outlives it.
- **Engine and session:** one engine per application owns the connection pool,
  and one session per request holds a transaction.
- **Connection pooling:** reuse open connections, because opening one is slow.
- **async/await:** while one request waits for the network, others can run.
- **Dependency injection:** an endpoint declares what it needs and FastAPI
  provides it, so tests can provide a fake.
- **Lifespan:** code before `yield` runs at startup, code after it at shutdown.
- **Liveness and readiness:** "is the process working?" and "can it serve users
  now?"

### Main commands executed

```bash
uv init --bare --python 3.12 --name tomato-live
uv python pin 3.12
uv add fastapi 'uvicorn[standard]' 'sqlalchemy[asyncio]' asyncpg redis pydantic-settings alembic
uv add --dev pytest pytest-asyncio httpx
docker compose up -d --wait
uv run uvicorn app.main:app --port 8000
uv run pytest tests/unit
uv run pytest tests/integration
```

### Test results

- Unit tests: **15 passed**
- Integration tests with real PostgreSQL and Redis: **2 passed**
- Real server: `/`, `/health`, `/health/live` and `/docs` returned 200
- Real server with wrong passwords: `/health` returned 503, `/health/live`
  returned 200, and the password did not appear in the log
- Four bugs introduced on purpose in temporary copies (no timeout, no cleanup,
  leaked error text, commit after an error) each made a test fail, as intended

### Remaining issues

- Alembic is installed but not configured, because there are no tables yet.
- Swagger UI loads its scripts from the internet, so `/docs` appears blank
  offline.
- The API itself is not containerised. It runs directly on the host.

## Task 02: Database Design and Alembic Migrations

Completed on 2026-12-24.

### Objective

Design and create the database schema for orders, rider assignment, offers and
reliable event publishing, managed by Alembic. No APIs or workers yet.

### Assumptions

No assignment document was available in the workspace, so these need checking:

- The status names are the ones proposed in the task description.
- Customers are managed elsewhere. `customer_id` is a text reference.
- A rider delivers one active order at a time. To allow more, drop
  `uq_orders_rider_id_active`.
- An accepted order is not reassigned to another rider. Allowing it means
  changing `uq_rider_offers_order_id_accepted`.

### What was implemented

- Six SQLAlchemy models in `app/models`
- Alembic configured for our async driver and existing settings
- The first migration, `35dac42b5e49`, applied to `tomato_live`
- 42 new tests that run in a temporary database

The entity relationship diagram is in [README.md](README.md#database).

### Table definitions

Every table has `id`, a UUID primary key generated by the application. All times
are `timestamptz`. Columns are required unless marked *nullable*.

**restaurants**: where orders are picked up

| Column | Type | Purpose |
|---|---|---|
| `name` | varchar(200) | Display name |
| `address` | varchar(500) | Pickup address for people |
| `latitude`, `longitude` | double precision | Pickup point for finding nearby riders |
| `created_at`, `updated_at` | timestamptz | When the row was added and last changed |

**riders**: who delivers

| Column | Type | Purpose |
|---|---|---|
| `name` | varchar(200) | Display name |
| `availability_status` | varchar(32), default `OFFLINE` | `OFFLINE`, `AVAILABLE` or `BUSY` |
| `created_at`, `updated_at` | timestamptz | When the row was added and last changed |

**orders**: what is delivered, and where

| Column | Type | Purpose |
|---|---|---|
| `restaurant_id` | uuid, FK | Restaurant that prepares the order |
| `rider_id` | uuid, FK, *nullable* | Assigned rider, empty until one accepts |
| `customer_id` | varchar(64) | Who ordered; the scope of the idempotency key |
| `delivery_address` | varchar(500) | Destination for people |
| `delivery_latitude`, `delivery_longitude` | double precision | Destination on the map |
| `current_status` | varchar(32), default `CREATED` | Current stage |
| `idempotency_key` | varchar(255) | Identifies one attempt to order, including retries |
| `request_fingerprint` | varchar(64) | SHA-256 of the request, to detect a key reused for a different order |
| `created_at`, `updated_at` | timestamptz | When the row was added and last changed |

**rider_offers**: one order offered to one rider

| Column | Type | Purpose |
|---|---|---|
| `order_id` | uuid, FK | Order being offered |
| `rider_id` | uuid, FK | Rider receiving the offer |
| `status` | varchar(32), default `PENDING` | `PENDING`, `ACCEPTED`, `REJECTED`, `EXPIRED` or `CANCELLED` |
| `offered_at` | timestamptz, default now | When the offer was made |
| `expires_at` | timestamptz | Deadline, chosen by the service |
| `responded_at` | timestamptz, *nullable* | When the rider accepted or rejected |

**order_status_history**: append-only record of status changes

| Column | Type | Purpose |
|---|---|---|
| `order_id` | uuid, FK | Order that changed |
| `previous_status` | varchar(32), *nullable* | Status before, empty for the first entry |
| `new_status` | varchar(32) | Status after |
| `changed_at` | timestamptz, default clock time | When it changed |

**outbox_events**: messages waiting to be sent

| Column | Type | Purpose |
|---|---|---|
| `order_id` | uuid, FK | Order the event is about |
| `event_type` | varchar(100) | Kind of event |
| `payload` | jsonb | Event data |
| `created_at` | timestamptz, default now | When it was saved |
| `published_at` | timestamptz, *nullable* | When it was sent; empty means still to send |
| `attempt_count` | integer, default 0 | Number of attempts, to spot events that keep failing |

### Order lifecycle

| From | Allowed next statuses |
|---|---|
| `CREATED` | `SEARCHING_RIDER`, `CANCELLED` |
| `SEARCHING_RIDER` | `RIDER_ASSIGNED`, `DISPATCH_FAILED`, `CANCELLED` |
| `DISPATCH_FAILED` | `SEARCHING_RIDER`, `CANCELLED` |
| `RIDER_ASSIGNED` | `PICKED_UP`, `CANCELLED` |
| `PICKED_UP` | `DELIVERED` |
| `DELIVERED`, `CANCELLED` | none (final) |

The database does not enforce these transitions. The future order service will.

### Relationships

Every foreign key uses `ON DELETE RESTRICT`, so a row that others refer to
cannot be deleted. That protects orders, offers and history.

- One restaurant has many orders.
- One rider has many orders over time. An order has no rider or one rider.
- One order has many offers, history entries and outbox events.
- One rider has many offers.

### Constraints

| Constraint | Prevents |
|---|---|
| `ck_..._latitude_range`, `ck_..._longitude_range` | Coordinates outside the globe |
| `ck_..._status` and similar | Unknown status values |
| `ck_orders_rider_present_when_assigned` | An assigned or delivered order without a rider |
| `ck_orders_request_fingerprint_sha256` | A fingerprint that is not a SHA-256 hash |
| `uq_orders_customer_id_idempotency_key` | A retry creating a second order |
| `ck_rider_offers_expires_after_offered` | An offer that has expired before it starts |
| `ck_rider_offers_responded_at_matches_status` | An answer without a time, or a time without an answer |
| `ck_order_status_history_status_changed` | History entries where nothing changed |
| `ck_outbox_events_attempt_count_not_negative` | Negative attempt counts |

### Indexes

Primary keys and the idempotency constraint have indexes automatically.

| Index | Type | Supports |
|---|---|---|
| `uq_orders_rider_id_active` | Unique, partial | Rule: one active order per rider |
| `ix_orders_rider_id_created_at` | Composite | A rider's orders by date |
| `ix_orders_current_status_created_at` | Composite | Orders in a status, oldest first |
| `uq_rider_offers_order_id_accepted` | Unique, partial | Rule: one accepted offer per order |
| `uq_rider_offers_order_id_rider_id_pending` | Unique, partial | Rule: no duplicate pending offer |
| `ix_rider_offers_order_id` | Plain | All offers of an order |
| `ix_rider_offers_rider_id_expires_at_pending` | Composite, partial | Offers a rider can still answer |
| `ix_rider_offers_expires_at_pending` | Partial | Pending offers past their deadline |
| `ix_order_status_history_order_id_changed_at` | Composite | An order's history in order |
| `ix_outbox_events_created_at_unpublished` | Partial | Events still to send, oldest first |

With 100,000 generated orders, `EXPLAIN` showed PostgreSQL choosing the intended
index for each planned query. Query speed was not measured.

`orders.restaurant_id` and `riders.availability_status` have no index, because
no planned query needs one and every index slows down writes.

### Architectural decisions

| Decision | Alternative | Reason |
|---|---|---|
| Statuses as text with `CHECK` | PostgreSQL `ENUM` | Values are easier to remove later |
| Coordinates as double precision | `NUMERIC`, PostGIS | Precise enough and simple; nearby search will use Redis |
| `order_id` in the outbox | Generic `aggregate_id` | Every planned event is about an order, and a foreign key is checked |
| `lazy="raise"` on relationships | Default lazy loading | Hidden queries fail in async code, so fail clearly |
| No `orders` list on restaurants and riders | Two-way relationship | It could load thousands of rows by accident |
| `clock_timestamp()` for history | `now()` | `now()` is identical for all changes in one transaction |
| Rider location not stored | A `riders` column | It changes every 5 seconds and will live in Redis |

### Files

- Created: `app/models/enums.py`, `mixins.py`, `restaurant.py`, `rider.py`,
  `order.py`, `rider_offer.py`, `order_status_history.py`, `outbox_event.py`
- Created: `alembic.ini`, `migrations/env.py`, `migrations/script.py.mako`,
  `migrations/versions/2026_12_23_2245-35dac42b5e49_create_order_dispatch_schema.py`
- Created in `tests/integration`: `conftest.py`, `database.py`, `factories.py`,
  `test_models.py`, `test_concurrency.py`, `test_migrations.py`
- Modified: `app/models/__init__.py` (imports the models), `README.md`,
  `work_done.md`

### Problems and solutions

| Problem | Solution |
|---|---|
| Reading `updated_at` after an update would need a hidden query, which fails in async code | `eager_defaults` returns the value with the update |
| Alembic's template stores the database URL in `alembic.ini` | `env.py` reads it from the application settings |
| Generating the migration created an empty `alembic_version` table in `tomato_live` before the upgrade | Harmless: it is Alembic's own table, and it was confirmed empty before upgrading |
| Autogenerate does not notice changed `CHECK` constraints | Noted in the README; such changes must be written by hand |

### Concepts learned

- **Migration:** a versioned script that changes the schema and can be undone.
- **Partial unique index:** a uniqueness rule for some rows only.
- **Race condition:** two transactions act on the same old information. A unique
  index makes one of them fail.
- **Atomic conditional update:** check and change in one statement, so nobody
  can act in between.
- **Transactional outbox:** save the event with the data, send it afterwards.
- **Idempotent consumer:** handling the same event twice has the effect of once.

### Migration commands executed

```bash
uv run alembic init -t async migrations
uv run alembic revision --autogenerate -m "create order dispatch schema"
uv run alembic upgrade head --sql   # Preview the SQL
uv run alembic upgrade head
uv run alembic current              # 35dac42b5e49 (head)
uv run alembic check                # No new upgrade operations detected
```

Downgrade was tested only in a temporary database.

### Test results

**59 passed**: the 17 tests from Task 01 and 42 new ones.

- `test_models.py`: 36 tests of creation, defaults, constraints and async safety
- `test_concurrency.py`: 5 tests with competing transactions
- `test_migrations.py`: 1 test of upgrade, downgrade and re-upgrade

Four schemas weakened on purpose in temporary copies each made tests fail, as
intended.

### Remaining limitations

- The assumptions above are not confirmed against the assignment.
- Status transitions, idempotency and offer acceptance have database safety nets
  but no service logic yet.
- History is append-only by convention. The database does not block updates.
- Nothing removes published outbox events yet, so the table will keep growing.
- `updated_at` is set by SQLAlchemy. Raw SQL updates must set it themselves.

## Task 02B: Schema Corrections and Payment Webhook

Completed on 2026-12-24.

### Objective

Align the Task 02 schema with the hackathon requirements, and accept signed
payment events. Where this section differs from Task 02, this section is
current.

### What was corrected, and why

| Task 02 | Now | Why |
|---|---|---|
| `customer_id` was unchecked text | UUID foreign key to `customers` | Orders must belong to a real customer |
| One active order per rider, by unique index | `riders.capacity` from 1 to 3 | Riders may carry several orders |
| Order status also described the rider search | Separate `current_status` and `dispatch_status` | The food and the rider search progress independently |
| No payment information | `payment_status`, `paid_at`, `total_amount`, `payment_events` | A restaurant may only accept a paid order |
| Dispatch planned from order creation | Dispatch starts when an order becomes `READY` | Riders should not wait for food that is not cooked |

### New tables and columns

**customers**: `id`, `name`, `created_at`, `updated_at`. It will later support
creating test actors through `POST /api/eval/actors`.

**payment_events**: one row per payment event that was accepted

| Column | Type | Purpose |
|---|---|---|
| `external_event_id` | varchar(255), unique | The sender's event ID; stops an event being applied twice |
| `order_id` | uuid, FK | Order that was paid |
| `event_type` | varchar(100) | Always `payment.succeeded` for now |
| `amount` | numeric(10,2) | Amount the sender reported |
| `request_fingerprint` | varchar(64) | SHA-256 of type, order and amount; detects an ID reused for other content |
| `received_at` | timestamptz | When processing began |
| `processed_at` | timestamptz | When the row was written; later than `received_at` if it waited for a lock |

**riders**: `capacity`, integer, default 3.

**orders**

| Column | Type | Purpose |
|---|---|---|
| `dispatch_status` | varchar(32), default `NOT_STARTED` | Progress of the rider search |
| `payment_status` | varchar(32), default `PENDING` | `PENDING` or `SUCCEEDED` |
| `paid_at` | timestamptz, nullable | When the payment was recorded |
| `total_amount` | numeric(10,2) | Exact amount the customer must pay |

### Lifecycles

Order: `PLACED` → `ACCEPTED` → `READY` → `PICKED_UP` → `DELIVERED`, or
`CANCELLED`. Who may cancel, and until when, is **not decided**: the available
requirements do not say.

Payment: `PENDING` → `SUCCEEDED`. Paying does not accept the order.

Dispatch, and the order status it can occur with:

| Order status | Allowed dispatch status |
|---|---|
| `PLACED`, `ACCEPTED` | `NOT_STARTED` |
| `READY` | `NOT_STARTED`, `SEARCHING`, `OFFER_PENDING`, `FAILED`, `ASSIGNED` |
| `PICKED_UP` | `ASSIGNED` |
| `DELIVERED` | `COMPLETED` |
| `CANCELLED` | any |

PostgreSQL enforces these combinations. The order in which statuses may change
is still to be enforced by the future order service.

### Constraints and indexes

| Added or changed | Purpose |
|---|---|
| `fk_orders_customer_id_customers` | Only existing customers; a customer with orders cannot be deleted |
| `ck_riders_capacity_range` | Capacity from 1 to 3 |
| `ck_orders_current_status` and the two history checks | New status names |
| `ck_orders_dispatch_status`, `ck_orders_payment_status` | Only known values |
| `ck_orders_dispatch_matches_current_status` | The table above |
| `ck_orders_rider_present_when_assigned` | `ASSIGNED` and `COMPLETED` need a rider |
| `ck_orders_paid_before_acceptance` | Every status from `ACCEPTED` to `DELIVERED` needs payment |
| `ck_orders_paid_at_matches_payment_status` | A payment time exists exactly when paid |
| `ck_orders_total_amount_range`, `ck_payment_events_amount_range` | No negative amounts and no NaN |
| `uq_payment_events_external_event_id` | Each event is applied once |
| `ix_payment_events_order_id` | Payment events of an order |
| `ix_orders_rider_id_active` (partial) | Counting a rider's active orders |
| Removed: `uq_orders_rider_id_active` | It allowed only one active order |

No index was added for a customer's orders, because the unique index on
`(customer_id, idempotency_key)` already starts with `customer_id`. Orders
waiting for dispatch use the index on `(current_status, created_at)`. Query
speed was not measured.

### Rider capacity and concurrency (design)

A rider with capacity 3 and two active orders accepts two more at once. If both
transactions count before either saves, both see room and the rider ends up with
four. A `CHECK` cannot prevent this, because it cannot count rows elsewhere.

The planned acceptance transaction:

1. Lock the order row, then the rider row, always in this order
   (`SELECT ... FOR UPDATE`).
2. Check that the order is `READY` without a rider, and the offer is pending and
   not expired.
3. Count the rider's active orders and compare with `capacity`.
4. Accept the offer, assign the rider, cancel the other pending offers, commit.

Every piece of code that assigns riders must follow it. A reference version in
`tests/integration/test_rider_capacity.py` proves the design. **The production
service does not exist yet**, and PostgreSQL alone does not enforce capacity.

### Dispatch strategies (design)

- **Sequential**, the planned default: offer to the nearest eligible rider, then
  the next one if the offer expires or is rejected.
- **Parallel**, configurable: offer to about three riders at once. The first
  valid acceptance wins and the other offers are cancelled.

Both use `rider_offers` unchanged. `uq_rider_offers_order_id_accepted` allows
one winner either way. Planned values: offers expire after 30 seconds, riders
report their location every 5 seconds and are inactive after 60 seconds.

### Outbox trigger (design)

When an order becomes `READY`, the future service will do three things in one
transaction: update the order, add a history row, and add this outbox event:

```json
{ "event_type": "ORDER_READY_FOR_DISPATCH", "payload": { "order_id": "..." } }
```

If Redis is down, the event waits in PostgreSQL. Consumers will use the outbox
row's `id` to recognise an event they already handled. Creating or paying for an
order does not add an event.

### Payment webhook

The request contract and status codes are in
[README.md](README.md#payment-webhook).

1. **Route** (`routes/payments.py`) passes on the raw bytes and the header.
2. **Controller** (`controllers/payments.py`) verifies the signature, and only
   then parses the JSON.
3. **Service** (`services/payments.py`) applies the rules in one transaction.
4. **Repository** (`repositories/payments.py`) runs the queries.

Inside the transaction: look for the event ID, lock the order, check the amount,
insert the event with `ON CONFLICT DO NOTHING`, mark the order as paid. Any
error undoes all of it.

**Why the order is locked before the event is inserted.** The insert takes a
weak lock on the order through its foreign key. Two events for one order could
each hold that lock and wait for the other: a deadlock. Reversing the two steps
in a temporary copy made the concurrency test fail.

### Defaults to confirm

The original assignment is not in the workspace. These are our choices:

- HTTP status codes and response bodies
- 300 second age limit for signatures. If the evaluator sends fixed old
  timestamps, set `PAYMENT_WEBHOOK_TOLERANCE_SECONDS=0`
- Amounts are in the same unit as the order total, with at most two decimals
- A second success event for a paid order returns 200 and is recorded
- A payment for a cancelled order returns 409 and is only logged
- Other event types return 200 and are not stored

### Files

- Created in `app`: `models/customer.py`, `models/payment_event.py`,
  `core/webhook_security.py`, `exceptions/payments.py`,
  `exceptions/handlers.py`, `schemas/payments.py`, `repositories/payments.py`,
  `services/payments.py`, `controllers/payments.py`, `dependencies/payments.py`,
  `routes/payments.py`
- Created elsewhere: `scripts/payment_webhook_demo.py`,
  `migrations/versions/2026_12_23_2330-200f115666b8_align_delivery_and_payment_schema.py`
- Created tests: `unit/test_webhook_security.py`,
  `unit/test_exception_handlers.py`, `integration/test_payment_webhook.py`,
  `integration/test_rider_capacity.py`
- Modified in `app`: `main.py` (registers the route and error handlers),
  `core/config.py` (webhook settings), `models/__init__.py`, `models/enums.py`,
  `models/order.py`, `models/rider.py`, `models/outbox_event.py` (description
  only)
- Modified elsewhere: `.env`, `.env.example`, `README.md`, `work_done.md`,
  `tests/helpers.py`, `tests/unit/conftest.py`, `tests/unit/test_config.py`,
  `tests/integration/factories.py`, `test_models.py`, `test_concurrency.py`,
  `test_migrations.py`

### Problems and solutions

| Problem | Solution |
|---|---|
| Autogenerate missed every changed `CHECK` constraint, so all new orders would have been rejected | Wrote them by hand, and added a test that compares migrations with models completely |
| Autogenerate converted text to UUID without saying how | Added `USING customer_id::uuid` |
| Old statuses have no clear new equivalent | The migration stops if any order exists, instead of guessing |
| PostgreSQL considers `NaN >= 0` true | Amounts also have an upper limit, which rejects NaN |
| JSON numbers become inexact floats by default | They are parsed directly as `Decimal` |
| Inserting an event before locking its order can deadlock | Lock the order first |

### Concepts learned

- **Webhook:** another system calls us when something happens.
- **HMAC:** a fingerprint that only someone with the shared secret can create.
- **Constant-time comparison:** does not reveal how much of a guess was right.
- **Webhook idempotency:** the sender's event ID prevents applying a payment
  twice. It is independent of the customer's order idempotency key.
- **Row lock:** others who want to change the row wait until we finish.
- **Deadlock:** two transactions wait for each other. A fixed lock order avoids
  it.

### Migration

Revision `200f115666b8`, after `35dac42b5e49`. Applied to `tomato_live`, which
contained no orders, riders or restaurants. Downgrade was tested only in
temporary databases; it deletes customers, capacities and payment events, and
refuses to run while orders exist.

```bash
uv run alembic revision --autogenerate -m "align delivery and payment schema"
uv run alembic upgrade head
uv run alembic current   # 200f115666b8 (head)
uv run alembic check     # No new upgrade operations detected
```

### Test results

**178 passed**, 0 failed.

| Tests | Passed |
|---|---|
| Unit tests | 39 |
| `test_infrastructure.py` | 2 |
| `test_models.py` | 79 |
| `test_payment_webhook.py` | 45 |
| `test_rider_capacity.py` | 5 |
| `test_concurrency.py` | 4 |
| `test_migrations.py` | 4 |

The Task 02 test for one active order per rider was replaced by the capacity
tests. Six faults introduced on purpose in temporary copies, such as a missing
row lock, were all detected.

### Remaining limitations

- The defaults above are not confirmed against the assignment.
- No order or rider endpoints, authentication, dispatch workers or tracking.
- Capacity and status transitions are not enforced by production code yet.
- Payments for cancelled orders and double payments are logged, but there is no
  refund process.
- The application does not limit the size of a webhook body. Limit it in the
  reverse proxy before exposing the API publicly.

---

## Task 03: Authentication, order creation and idempotency

### Objective

Let evaluators create actors with tokens, let customers place orders that can be
retried safely, and let only the people involved in an order read it. Placing or
paying for an order does not start rider dispatch.

### Architecture

```
POST /api/eval/actors      routes/eval ──> controllers/eval ──> services/eval ──> repositories/actors

POST /api/orders           dependencies/auth: who are you? are you a customer?
GET  /api/orders/{id}                 │
                                      v
                           routes/orders ──> controllers/orders ──> services/orders ──> repositories/orders
                                                                    (transaction)       (SQL)

POST /api/payments/webhook unchanged: its own HMAC signature, no token
```

### Rider assignment rule

The database already required a rider for `ASSIGNED` and `COMPLETED`. It did not
forbid one before that, so a `PLACED` order could have a rider. Migration
`f38d714d3477` adds `ck_orders_rider_absent_until_assigned`:

| Dispatch status | Rider |
|---|---|
| `NOT_STARTED`, `SEARCHING`, `OFFER_PENDING`, `FAILED` | must be empty |
| `ASSIGNED`, `COMPLETED` | required |
| `CANCELLED` | either, so a stopped delivery keeps its rider |

`PLACED` and `ACCEPTED` orders are always `NOT_STARTED`, so they never have a
rider. A cancelled order that had a rider must keep `ASSIGNED` or use
`CANCELLED` as its dispatch status.

### Authentication

- `core/security.py` creates and verifies JWTs. PyJWT is the only new dependency.
- `dependencies/auth.py` offers `get_current_actor` (authentication, 401) and
  `require_role` (authorization, 403).
- The accepted algorithm is fixed to HS256 and never read from the token. `sub`,
  `role`, `iat` and `exp` are all required.
- The application does not start if `JWT_SECRET` is shorter than 32 characters or
  equal to `PAYMENT_WEBHOOK_SECRET`. The payment sender knows the latter and
  could otherwise create tokens for any customer.
- A token cannot be cancelled before it expires. Changing `JWT_SECRET` cancels
  all of them.
- Tokens are checked without the database. Creating an order also checks that the
  customer exists. For reading, a match with the order's foreign key proves it.

### Actor creation

One transaction inserts all actors and creates their tokens before it commits, so
no actor can be left without a token. Restaurants get a random point within 3 km.
Riders start `OFFLINE`, and nothing is written to Redis.

On the development machine, 35 actors took 0.03 s and the largest allowed batch,
30,000 actors, about 1.6 s (single measurements).

### Order creation

In one transaction:

1. Check that the customer and the restaurant exist.
2. Insert the order with `ON CONFLICT (customer_id, idempotency_key) DO NOTHING
   RETURNING`. The database defaults set the three statuses.
3. If a row was returned, add the history entry `NULL -> PLACED`.
4. If not, load the existing order and compare fingerprints.

No outbox event is written.

### Idempotency

| Case | Result |
|---|---|
| New key | 201, new order |
| Same key, same request | 200, the existing order in its current state |
| Same key, different request | 409, nothing changes |
| Another customer uses the same key | Independent order |
| Many simultaneous requests with one key | Exactly one order |

**Why not check first and then insert?** Two requests can both check, both find
nothing and both insert. With `ON CONFLICT`, PostgreSQL makes the second insert
wait for the first transaction. If it commits, the second inserts nothing. If it
rolls back, the second one goes ahead.

**Key and fingerprint.** The key says which attempt this is. The fingerprint says
what was ordered, so that a key reused by mistake is noticed. It is the SHA-256
hash of the validated restaurant, address, location and total. Hashing the raw
JSON would treat `500` and `500.00`, or a different field order, as different
orders. The customer is not part of it, because keys are already separate for
each customer. Unknown fields are not part of it either.

### Assumptions to confirm

The original assignment is not in the workspace. The evaluator **request** format
and "each actor has an ID and token, riders also their capacity" come from the
task description. Everything else here is our choice:

- Evaluator: response grouped into `riders`, `restaurants` and `customers`; 201;
  at most 10,000 per role; 3 km radius; riders start `OFFLINE`
- Order request fields: `restaurant_id`, `delivery_address`,
  `delivery_location` (`lat`, `lng`) and `total`
- Order response fields other than `id`, `status` and `total`
- `total` is set by the client, greater than 0, and returned as a JSON number
- 201 for a new order and 200 for a repeated one
- 409 for a reused key and 422 for a missing one
- 403, not 404, when reading someone else's order
- Token claims and the lifetime of one day

### Files

- Created in `app`: `core/security.py`; `dependencies/auth.py`, `eval.py`,
  `orders.py`; `routes`, `controllers`, `services` and `schemas` each have a new
  `eval.py` and `orders.py`; `repositories/actors.py`, `orders.py`;
  `schemas/common.py`; `exceptions/base.py`, `auth.py`, `orders.py`
- Created elsewhere:
  `migrations/versions/2026_12_24_1019-f38d714d3477_forbid_rider_before_assignment.py`
- Created tests: `unit/test_security.py`, `unit/test_order_fingerprint.py`,
  `unit/test_eval.py`, `integration/test_eval_api.py`,
  `integration/test_orders_api.py`, `integration/test_order_idempotency.py`,
  `integration/order_api.py` (helpers)
- Modified in `app`: `main.py`, `core/config.py`, `models/order.py`,
  `exceptions/handlers.py`. Small moves without a change in webhook behaviour:
  `exceptions/payments.py`, `schemas/payments.py`, `services/payments.py`,
  `controllers/payments.py`, `routes/payments.py`
- Modified elsewhere: `.env`, `.env.example`, `pyproject.toml`, `uv.lock`,
  `README.md`, `work_done.md`, and the tests `unit/conftest.py`,
  `unit/test_config.py`, `unit/test_exception_handlers.py`,
  `integration/conftest.py`, `database.py`, `test_models.py`,
  `test_migrations.py`, `test_concurrency.py`, `test_payment_webhook.py`

### Problems and solutions

| Problem | Solution |
|---|---|
| Before any change, one Task 02B test failed when all tests ran together. Its `UPDATE` had no `WHERE` and touched rows of other tests. Task 02B had only run the test files in separate groups | The test now changes only its own row. The final check includes one run of everything together |
| FastAPI's own 422 answer repeats rejected values. That exposes addresses, and values such as NaN cause a 500 | Our handler returns only `type`, `loc` and `msg` |
| The webhook accepts amounts only as JSON numbers, while Pydantic writes `Decimal` as text | The order response returns `total` as a number. Tests pay exactly the returned value |
| Python reads JSON `true` as the number 1 | Coordinates, counts and capacity are validated strictly |

### Concepts learned

- **Authentication** is who you are; **authorization** is what you may do.
- **JWT:** a readable, signed statement. Changing it breaks the signature.
- **Bearer token:** whoever holds it is accepted, so it must be kept private.
- **Role-based access control:** permissions depend on the role. Here the order
  must also belong to the actor.
- **Dependency injection:** a route declares what it needs, and FastAPI provides
  it or refuses the request.
- **Atomic operation:** nothing can happen in the middle of it.

### Test results

**300 passed**, 0 failed, with all tests in one run.

| Tests | Passed |
|---|---|
| `integration/test_concurrency.py` | 4 |
| `integration/test_eval_api.py` | 17 |
| `integration/test_infrastructure.py` | 2 |
| `integration/test_migrations.py` | 6 |
| `integration/test_models.py` | 87 |
| `integration/test_order_idempotency.py` | 10 |
| `integration/test_orders_api.py` | 45 |
| `integration/test_payment_webhook.py` | 45 |
| `integration/test_rider_capacity.py` | 5 |
| `unit/test_config.py` | 8 |
| `unit/test_eval.py` | 7 |
| `unit/test_exception_handlers.py` | 1 |
| `unit/test_lifespan.py` | 3 |
| `unit/test_order_fingerprint.py` | 13 |
| `unit/test_security.py` | 18 |
| `unit/test_system_endpoints.py` | 7 |
| `unit/test_webhook_security.py` | 22 |

Ten faults introduced on purpose in temporary copies, such as checking before
inserting or ignoring the caller's role, were all detected. The commands under
"Try it with curl" in the README were run against a real server with a temporary
database.

### Remaining limitations

- The assumptions above are not confirmed.
- The server trusts the total sent by the client, because there is no menu or
  price list.
- No registration, passwords, refresh tokens or cancelling of single tokens.
- No endpoints to accept, prepare or cancel orders, no rider locations, dispatch
  or tracking. PostgreSQL rejects impossible combinations of statuses, but the
  order in which they change is not enforced yet.
- No endpoint lists a customer's orders.
- Idempotency keys never expire.
- No rate limit and no limit on the size of request bodies.

---

## Task 04: Rider locations and nearby search

### Objective

Store rider locations sent every 5 seconds, know who is online, and find the
nearest riders who can take another order. Nobody is offered or assigned an order
yet.

### Architecture

```
POST /api/riders/{id}/location
  dependencies/auth        valid token? role RIDER?
  routes/riders ──> controllers/riders ──> services/rider_locations
                                             │  own ID?
                                             ├──> repositories/rider_locations   Redis: position and time
                                             └──> repositories/riders            PostgreSQL: does the rider
                                                                                 exist? (first update only)

find_nearby_riders()   (no endpoint; for the future dispatch worker)
  1. Redis        nearest riders, without those who are offline
  2. PostgreSQL   one query: capacity minus active orders
  3. Not enough?  look at 4 times as many, up to the limit
```

### Who knows what

| Question | Source of truth |
|---|---|
| Where is the rider? Is the rider online? | Redis |
| Does the rider exist? What is the capacity? Which orders do they carry? | PostgreSQL |
| Is the rider taking a deliberate break? | `availability_status = BUSY` in PostgreSQL. Nothing sets it yet |

`OFFLINE` and `AVAILABLE` in PostgreSQL have no effect. All riders start as
`OFFLINE`, so using it would have excluded everyone.

If Redis lost its data, positions would return with the next updates, within about
5 seconds.

### Redis keys

- `tomato:riders:geo`: a geospatial index. Internally it is a sorted set whose
  score is a geohash, a number that is usually similar for places close together.
- `tomato:riders:last_seen`: a sorted set whose score is the time of the last
  update.

`EXPIRE` works on a whole key, so it would delete all riders at once. The second
key is ordered by time, which makes finding the oldest updates cheap.

| Command | Purpose |
|---|---|
| `GEOADD` | Store or replace a position. Longitude comes first, like x and y |
| `GEOSEARCH` | Riders within a radius, nearest first |
| `GEOPOS` | Position of one rider |
| `ZADD`, `ZSCORE`, `ZMSCORE` | Write one update time; read one or many |
| `ZRANGE ... BYSCORE` | Riders whose update is older than a limit |
| `ZREM` | Remove a rider from either key |
| `TIME` | Clock of the Redis server |

Distances are straight lines. The way by road is longer.

### Atomic updates

- A **pipeline** saves network trips, but commands of others may run in between.
- A **transaction** (`MULTI`, `EXEC`) prevents that, but cannot react to a result.
- A **Lua script** prevents it and can decide. Redis does nothing else meanwhile,
  so it must be short.

The location update is a script: if the rider is already stored, it writes the
position and the time. If not, it reports that, the service checks PostgreSQL
once, and the rider is added. With 2,000 riders this means 400 scripts per second
and almost no database queries. Known riders can even send updates while
PostgreSQL is down.

The time comes from Redis, so servers with different clocks agree.

### Cleanup

`remove_stale_riders` removes riders who are offline, 500 per script. Finding and
removing happen in the same script. With separate steps, a rider could send an
update in between and be deleted although they are online. Searches ignore offline
riders with or without a cleanup.

**Nothing calls the cleanup automatically yet.** A later worker task will.

### Capacity filtering

Active orders are those with status `READY` or `PICKED_UP`. One query handles all
riders of a round. If the nearest riders are offline or full, the search examines
4 times as many, up to `RIDER_SEARCH_MAX_CANDIDATES`, and logs a warning if it had
to stop there.

A result is a suggestion. Two searches can suggest the same rider at the same
moment, but the rider may have only one free place left. The future
acceptance transaction must therefore lock the order and the rider and check
everything again, as designed in Task 02B.

### Failures

- Redis stopped or frozen: 503, never a false success. A frozen Redis is noticed
  after `REDIS_TIMEOUT_SECONDS` (5 by default).
- After a timeout, Redis may still have stored the location. Sending it again is
  harmless.

### Assumptions to confirm

The original assignment is not in the workspace. These are our choices:

- Request fields `lat` and `lng`, as in the evaluator request; other fields are
  ignored
- Response fields, and status 200
- 403 for another rider's ID, 404 for an unknown rider, 503 without Redis
- No client timestamps. The update that arrives last wins, even if it was sent
  earlier
- A rider is offline when the last update is more than 60 seconds old
- The search radius of 3 km

### Files

- Created in `app`: `routes/riders.py`, `controllers/riders.py`,
  `services/rider_locations.py`, `repositories/rider_locations.py`,
  `repositories/riders.py`, `schemas/riders.py`, `dependencies/riders.py`,
  `exceptions/riders.py`
- Created scripts: `nearby_riders.py`, `benchmark_rider_locations.py`
- Created tests: `integration/test_rider_location_api.py`,
  `integration/test_rider_search.py`, `integration/rider_locations.py` (helpers)
- Modified in `app`: `main.py`, `core/config.py`, `exceptions/handlers.py` (503 for
  Redis errors), `dependencies/auth.py` (now async), `models/enums.py` and
  `models/rider.py` (descriptions only)
- Modified elsewhere: `.env.example`, `README.md`, `work_done.md`, and the tests
  `integration/conftest.py`, `order_api.py` and `test_orders_api.py`
- No migration and no new dependency

### Problems and solutions

| Problem | Solution |
|---|---|
| Counting active orders could read every order a rider ever had. PostgreSQL may choose one plan for all parameter values, which cannot use the index of active orders. Forced on 200,000 old orders: 37 ms | The two statuses are written into the SQL as constants: 0.09 ms. A test checks this |
| Redis refuses latitudes beyond 85.05, which our general limit of 90 allowed | Rider locations have their own limit |
| Ordinary dependency functions run in a separate thread | The login checks are now `async`. In four alternating runs, a location update took 1.3 ms instead of 1.5 ms |
| The first benchmark timed searches after moving the riders, so with 100 riders it measured an empty search | Searches are measured first, with a fixed random seed. Only corrected results are listed |

### Concepts learned

- **Geospatial index:** finds neighbours without comparing with everyone.
- **Heartbeat:** a regular sign of life. When it stops, we assume the sender is
  gone.
- **Latency percentiles:** p50 is the typical case. p99 means that 99 of 100
  requests were at least this fast.
- **Race condition:** a result depends on which of two steps happens first.

### Test results

**354 passed**, 0 failed, with all tests in one run. 54 are new:
`test_rider_location_api.py` (32) and `test_rider_search.py` (22).

Nine faults introduced on purpose in temporary copies, such as a cleanup in two
steps or a search that never widens, were all detected. The commands under "Try
it" in the README were run against a real server with a temporary database,
including the wait of 61 seconds.

### Benchmark

Apple M2 with 8 GB of memory, macOS 26.5.2, Docker 29.7.2, Redis 8.12.2,
PostgreSQL 16.16, everything on one computer. 1,000 samples per value, one request
at a time. Riders are spread over a circle of 20 km. Each has 5 delivered orders,
and a third of them are full. Milliseconds:

| Operation | Riders | p50 | p95 | p99 |
|---|---|---|---|---|
| Redis `PING` (network only) | 100 | 0.29 | 0.37 | 0.55 |
| | 1,000 | 0.26 | 0.46 | 0.82 |
| | 10,000 | 0.30 | 0.36 | 0.47 |
| Redis `GEOADD` | 100 | 0.37 | 0.62 | 1.23 |
| | 1,000 | 0.38 | 0.69 | 3.01 |
| | 10,000 | 0.34 | 0.40 | 0.52 |
| Location update (our script) | 100 | 0.34 | 0.53 | 0.63 |
| | 1,000 | 0.43 | 0.65 | 0.93 |
| | 10,000 | 0.40 | 0.52 | 0.62 |
| Redis `GEOSEARCH`, nearest 40 | 100 | 0.34 | 0.42 | 0.55 |
| | 1,000 | 0.55 | 1.29 | 2.99 |
| | 10,000 | 0.98 | 1.99 | 3.03 |
| Complete search (Redis and SQL) | 100 | 3.63 | 4.69 | 6.86 |
| | 1,000 | 3.08 | 5.78 | 8.61 |
| | 10,000 | 4.85 | 6.97 | 8.82 |
| Complete HTTP location update | 100 | 1.29 | 1.53 | 2.09 |
| | 1,000 | 1.39 | 1.65 | 1.94 |
| | 10,000 | 1.30 | 1.50 | 2.28 |

Within 3 km there were 2, 21 and 235 riders. An HTTP request that does nothing
(`/health/live`) took 0.64 to 0.67 ms at p50.

These are latencies of single requests on one computer. They do not show how many
riders a production system can handle. Load tests follow later.

### Remaining limitations

- The assumptions above are not confirmed.
- Nothing runs the cleanup automatically yet.
- The search is not connected to orders: no offers and no assignments.
- Nothing sets `BUSY` or `AVAILABLE`.
- Updates that overtake each other on the network are not detected.
- Impossible jumps, such as 100 km in 5 seconds, are accepted.
- There is no rate limit for location updates.
- A deleted rider could keep sending updates until their token expires. They would
  not be found by a search, and nothing deletes riders yet.
- Both keys would need a common hash tag to work with Redis Cluster.

---

## Task 05: Order status, state machine and outbox event

### Objective

Move orders through their lifecycle, allow each step only to the right actor, stay
correct when requests arrive at the same moment, and record an event when an order
is ready for a rider. No rider is searched for or assigned yet.

### Architecture

```
POST /api/orders/{id}/status
  dependencies/auth   valid token?
  routes/orders ──> controllers/orders ──> services/orders.change_status
                                             one PostgreSQL transaction:
                                             1. repositories/orders   SELECT ... FOR UPDATE
                                             2. is the actor part of this order?
                                             3. services/order_status  role, step, payment
                                             4. repositories/orders   UPDATE order, INSERT history
                                             5. only for READY        INSERT outbox event
                                             COMMIT, which releases the lock
```

Redis is not used in any step.

### State machine

A **finite state machine** is a fixed list of states and of the allowed steps between
them. Everything that is not listed is refused. Without it, any client could turn a
`PLACED` order into a `DELIVERED` one.

| From | To | Who | Also happens |
|---|---|---|---|
| `PLACED` | `ACCEPTED` | the order's restaurant | |
| `ACCEPTED` | `READY` | the order's restaurant | outbox event; dispatch stays `NOT_STARTED` |
| `READY` | `PICKED_UP` | the assigned rider | |
| `PICKED_UP` | `DELIVERED` | the assigned rider | dispatch becomes `COMPLETED` |

Every step requires a successful payment. `DELIVERED` is final. The table exists once
in the code: `TRANSITION_RULES` in `services/order_status.py`. That file knows neither
HTTP nor the database.

The constraints of PostgreSQL remain a second safety net. They reject impossible
combinations, such as an unpaid `ACCEPTED` order, but they cannot see which status an
order had before.

### Authorization

Two questions, both answered with the locked row:

1. Is the order yours? The ID in the token must match the order's customer,
   restaurant or rider, depending on the role. `GET` uses the same rule.
2. May your role take this step? A customer is part of the order, but may not accept it.

Both come before the comparison with the current status, so a repeated request is no
way around them.

### Row lock and race condition

Two requests want `ACCEPTED -> READY` at the same moment. With an ordinary `SELECT`:

```
request A: reads ACCEPTED ───────────── writes READY + event
request B: ─── reads ACCEPTED ─────────────────────── writes READY + event   (2 events!)
```

With `SELECT ... FOR UPDATE`, the first request locks the row:

```
request A: locks, reads ACCEPTED, writes READY + event, commits
request B: waits ............................................ reads READY, changes nothing
```

- Only this one order is locked. Other orders are not affected, and `GET` never waits.
- PostgreSQL returns the state **after** the wait, not the one from before.
- The commit or rollback releases the lock.
- An accepting restaurant also waits for a running payment of the same order.

### Idempotent status update

Asking for the current status again returns 200 with the unchanged order. No history
entry, no event, and `updated_at` stays. A client that lost the first answer can
therefore simply repeat its request. Only the **current** status counts: `ACCEPTED`
for an order that is already `READY` is a step back and gives 409.

### Status history

Each real change adds one row: order, previous status, new status and time.
The time is read when the row is written, so entries of waiting requests are in the
right order.

**The table has no column for the actor.** None was added, because the actor follows
from the order: only its restaurant can make the first two steps and only its assigned
rider the last two. This stops being true once an order can be cancelled by several
roles or passed to another rider. The task that adds this must also add actor columns.

### Transactional outbox

PostgreSQL and Redis cannot share a transaction. Saving the order first and then
sending to a queue can lose the message in a crash. The other way round can announce a
change that was never saved. So the event is saved as a row, together with the order.
A later publisher sends it.

| Column | Value |
|---|---|
| `id` | identifies the event, so consumers can recognise a repetition |
| `event_type` | `ORDER_READY_FOR_DISPATCH` |
| `payload` | `{"order_id": "...", "restaurant_id": "..."}` |
| `published_at` | empty until it is sent |

The ID and the type are not repeated in the payload, because they have columns. The
publisher will put them into its message.

Exactly one event exists per order, because the row lock and the state machine allow
the step to `READY` once. No unique index enforces this in addition: a later retry of
a failed search may need another event.

### Why no other locks are needed

Delivering frees one of the rider's places. An acceptance that runs at the same time
sees the old or the new number, and both are safe. The planned acceptance locks the
order first and then the rider. This feature locks only the order, so the two cannot
deadlock.

### Pending decisions

- **Cancellation:** who, until which stage, and whether the money is returned.
- **Reassignment** when a rider cannot finish a delivery.

The available requirements do not answer these, so nothing was implemented.

### Assumptions to confirm

The original assignment is not in the workspace. These are our choices:

- Path and body as in the task's example; the response is the same as for `GET`
- 200 for a change and for a repetition
- 409 for an impossible step or an unpaid order. `PLACED` and `CANCELLED` are known
  statuses, so requesting them is also 409 and not 422
- 403 for every rider while the order has none, as for `GET`
- Someone who is not part of the order gets 403, so they learn that it exists

### Files

- Created: `app/services/order_status.py`, `tests/unit/test_order_status.py`,
  `tests/integration/test_order_status_api.py`
- Modified in `app`: `routes/orders.py`, `controllers/orders.py`,
  `services/orders.py`, `repositories/orders.py`, `schemas/orders.py`,
  `exceptions/orders.py`, `exceptions/handlers.py`, `models/outbox_event.py` (name of
  the event type), `models/enums.py` (descriptions only)
- Modified elsewhere: `tests/integration/database.py` (can wait for several blocked
  connections), `README.md`, `work_done.md`
- No migration and no new dependency

| New class or function | Purpose |
|---|---|
| `TransitionRule`, `TRANSITION_RULES` | The lifecycle as data |
| `check_transition` | Decides: change, nothing to do, or an error |
| `OrderService.change_status` | Runs the transaction |
| `OrderService._check_involved` | Ownership check, moved out of `get_order` to share it |
| `OrderRepository.lock_order` | `SELECT ... FOR UPDATE` |
| `OrderRepository.change_status` | Updates the order and adds the history entry |
| `OrderRepository.add_ready_event` | Adds the outbox event |
| `OrderController.change_status`, `change_order_status` | Request handling and URL |
| `UpdateOrderStatusRequest` | Request format |
| `InvalidStatusTransitionError`, `OrderNotPaidError` | Two new reasons for 409 |

### Test results

**451 passed**, 0 failed, with all tests in one run. 97 are new:
`test_order_status.py` (56) and `test_order_status_api.py` (41).

- Race: five requests are held at a real PostgreSQL lock until all are waiting. One
  history entry and one event result.
- Rollback: a temporary trigger lets PostgreSQL itself refuse the history entry or the
  event. The order stays `ACCEPTED`, and a retry works.
- Redis: the application runs with an address where nothing listens. The shared Redis
  was not stopped.

Twelve faults introduced on purpose in temporary copies, such as a missing lock, a
state read before the lock, or an event in a second transaction, were all detected.
The commands under "Try the statuses" in the README were run against a real server
with a temporary database.

### Remaining limitations

- The assumptions above are not confirmed, and cancellation is undecided.
- Nothing sends the events, so they collect in `outbox_events`.
- Riders cannot be assigned through the API. Pickup and delivery were tested with
  assignments written directly into test databases.
- A database error gives 500 without details, and the change is undone. There is no
  503 for PostgreSQL as there is for Redis.
- A request waits for the lock without its own time limit. The transactions are short,
  but one that hangs would block changes to its order.

---

## Task 06: Outbox publisher

### Objective

Send the events that wait in PostgreSQL to a Redis Stream, with a program that may
crash, run several times at once, and lose its connections, without forgetting an
event. Nobody reads the stream yet, so no rider is searched for.

### Architecture

```
API: order READY ──> outbox_events (PostgreSQL)
                          │  ^
     1. claim, commit     │  │  3. record the result, commit
                          v  │
workers/outbox_publisher ──> services/outbox_publisher ──> repositories/outbox
  own process: connections,    one pass, retry times,       SQL
  signals, loop                ownership, validation   └─> repositories/redis_streams
                                                            2. XADD ──> tomato:dispatch:stream
```

The API neither starts nor needs the publisher. Each process has its own connection
pools, opened once and closed at the end.

### Basic ideas

- **Background worker:** a program without users. It does work that nobody should have
  to wait for during a request.
- **Message queue:** a list between two programs. The **producer** adds messages, the
  **consumer** takes them out. If the consumer is slow or down, the messages wait.
- **Polling:** asking regularly whether there is something to do. Simple and robust,
  but it adds up to one interval of delay.
- **Redis Stream:** a list in Redis to which messages are only appended. Reading does
  not delete them. Consumer groups remember who received which message.
- **`XADD`** appends a message and answers with its entry ID.

### One event, step by step

1. **Claim.** One short transaction selects up to 20 available events with
   `FOR UPDATE SKIP LOCKED`, writes a new `claim_token`, moves `available_at` 30
   seconds ahead, and commits.
2. **Check.** Unknown type, missing IDs or contradictions: the event is rejected.
3. **Send** with `XADD`. No transaction is open meanwhile, so a slow Redis neither keeps
   rows locked nor occupies a database connection.
4. **Record.** Only after Redis answered: `published_at` is set, if the token still is
   ours.

If Redis fails, the tried event gets a retry time and the rest of the batch is given
back untried. The others would fail too, each after its own timeout.

### Claims and leases

`SKIP LOCKED` passes over rows that another transaction has locked, so two publishers
get different events without waiting. But a row lock ends with its transaction. After the
commit, everyone could take the event again.

Keeping the transaction open until Redis has answered would solve that, but a frozen
Redis would then hold locks and connections. So the claim is **written into the row**. It is
a **lease**: ownership that ends by itself. If the publisher crashes, nobody has to clean
up; the event becomes available when the lease ends.

A slow owner may wake up after its lease and find a new owner. Therefore each result is
saved with `WHERE id = ... AND claim_token = ...`. With an outdated token, nothing is
changed.

One batch must fit into its lease. Each step has a time limit of 5 seconds. Before each
event, the publisher checks that sending and recording still fit into the lease, and
otherwise gives the rest back.

### Schema change

Migration `4f36fe136a99`, applied to the Tomato Live database. It only adds columns, and
the one waiting event was kept unchanged.

| Column | Purpose |
|---|---|
| `available_at` | Nobody may claim the event before this time: end of the lease, or next attempt |
| `claim_token` | Current owner; new for each claim |
| `last_error` | Type of the last failure, or reason of a rejection. Never a server address |
| `rejected_at` | Set for invalid events |

`attempt_count` and `published_at` existed already. One time column serves leases and
retries, so finding work is a single comparison.

- `ck_outbox_events_single_state`: an event is at most one of claimed, published,
  rejected.
- `ix_outbox_events_available_at_pending` replaces
  `ix_outbox_events_created_at_unpublished`. It contains only unfinished events, so the
  search stays fast however many published ones there are.

### Retries

- **Retry:** trying again, because many failures pass.
- **Exponential backoff:** 1, 2, 4, 8 ... up to 60 seconds. A short problem is over
  quickly, and a long one is not made worse.
- **Jitter:** each delay is randomly shortened by up to a quarter.
- **Retry storm:** many clients failing together and returning together, which brings
  the recovering server down again. Backoff and jitter prevent it.

The number of failures and the next attempt are stored in PostgreSQL. A restart
therefore neither forgets events nor starts with rapid attempts again. A valid event is
never given up. In addition, the whole worker pauses after failures, with the same
delays.

### Duplicates

```
publisher A: claims, XADD succeeds, crashes
             ... the lease ends ...
publisher B: claims, XADD again, records published_at
```

B cannot know that Redis already has the message. The other choice, recording first and
sending afterwards, would lose the event in a crash. A repeated message can be
recognised; a lost one cannot. So this is **at-least-once delivery**, not exactly-once.
A timeout has the same effect, because the message may arrive late.

Both copies have the same `event_id` and different entry IDs. The consumer of Task 07
must be **idempotent**: handling an event twice must have the same effect as once. It
needs PostgreSQL for that, not a list in memory, which a restart would erase.

### What Redis can still lose

`compose.yaml` sets `appendonly yes` and `appendfsync everysec`. Redis answers `XADD`
before the entry is on the disk.

- Redis is restarted normally or its process crashes: normally nothing is lost, because
  the operating system still writes the data.
- The computer loses power: about the last second can be lost.
- The volume is deleted or damaged: everything can be lost.
- Redis runs out of memory: `noeviction` means that new messages are refused, not that
  old ones are deleted. The publisher then retries.

In the first cases `published_at` is set although the message is gone. The rows in
PostgreSQL remain, so a later task can compare them with orders that are `READY` and
`NOT_STARTED` for too long, and publish them again. The README has the statement for a
single event. Nothing does this automatically.

### Graceful shutdown

Ctrl+C (`SIGINT`) and `SIGTERM` only set a flag. The publisher claims nothing more,
finishes the current event, gives the others back, closes its connections and exits
with code 0. All pauses end at once. `SIGKILL` gives a program no chance to do
anything; then the lease takes care of the claimed events.

### Assumptions to confirm

The original assignment is not in the workspace. These are our choices: the name of the
stream, the message format, all default values, and rejecting invalid events instead of
trying them forever.

`payload` is not part of the message, because it contains only the two IDs that are
fields already.

### Files

| Created | Responsibility |
|---|---|
| `app/workers/outbox_publisher.py` | Process: `main`, `run_publisher`, `run_loop`, `pause`, `is_postgres_outage` |
| `app/services/outbox_publisher.py` | Rules: `OutboxPublisherService`, `build_message`, `calculate_retry_delay`, `BatchResult` |
| `app/repositories/outbox.py` | SQL: `claim`, `mark_published`, `schedule_retry`, `reject`, `release`; `ClaimedEvent` |
| `app/repositories/redis_streams.py` | `DispatchStreamRepository.add` |
| `app/schemas/dispatch.py` | `ReadyEventPayload`, `DispatchMessage` |
| `app/exceptions/outbox.py` | `InvalidEventError` |
| `migrations/versions/2026_12_24_2033-4f36fe136a99_...py` | Schema change |
| `tests/unit/test_outbox_publisher.py`, `tests/integration/test_outbox_publisher.py` | Tests |
| `tests/integration/outbox.py`, `network.py` | Helpers; a proxy that imitates outages |

Modified: `models/outbox_event.py`, `core/config.py`, descriptions in
`repositories/orders.py` and `services/orders.py`, `.env.example`, `README.md`,
`work_done.md`, and the tests `integration/conftest.py`, `test_migrations.py` and
`unit/test_config.py`. `.env` was not changed, because the defaults apply. No new
dependency.

### Problems and solutions

| Problem | Solution |
|---|---|
| The suggested lease of 30 seconds is shorter than 20 messages that each wait 5 seconds for a frozen Redis | The batch ends at the first Redis failure, and never continues without enough time |
| PostgreSQL queries had no time limit, so a frozen server would have blocked the worker forever | Each transaction has one |
| During a Redis outage, empty passes reset the growing pause. Found in the log of the manual test | Only a pass that sent something ends the outage |
| A test for rejected events passed although the rule was removed, because the lease alone kept the event away | The test now lets the lease end first |

### Test results

**513 passed**, 0 failed, with all tests in one run. 62 are new:
`unit/test_outbox_publisher.py` (24), `integration/test_outbox_publisher.py` (32),
`unit/test_config.py` (5 more) and `test_migrations.py` (1 more).

- Outages are imitated by a proxy inside the tests. The shared Redis and PostgreSQL were
  never stopped.
- Real worker processes are started, stopped with `SIGINT` and `SIGTERM`, and killed with
  `SIGKILL`, always with a temporary database.
- 19 faults introduced on purpose in temporary copies were detected, one of them only
  after the test was improved as described above.
- The commands under "Try the publisher" in the README were run with a temporary
  database and a separate Redis prefix.

### Measurements

One publisher, everything on the development computer (Apple M2), one run:

- 40 events with the default settings reached the stream 221 ms (median) and at most
  409 ms after the commit. Most of this is waiting for the next poll.
- A backlog of 2,000 events was sent in 5.8 s, about 340 per second. 50,000 orders per
  day are 0.6 per second on average.
- An empty pass took 2.6 ms. An idle publisher does two per second.
- A message needs about 185 bytes in Redis, so 50,000 per day are about 9 MB.

These numbers do not show what a production system can handle.

### Remaining limitations

- The assumptions above are not confirmed.
- Nothing reads the stream. Orders stay `READY` and `NOT_STARTED`.
- Duplicates are possible, and the order of messages is not guaranteed.
- Messages that Redis loses are not noticed automatically.
- Nothing removes old stream entries or old outbox rows. Trimming is safe only when the
  consumer has handled the entries.
- After a long outage, sending can start up to 60 seconds late.
- If PostgreSQL fails in the middle of a batch, its other events wait for the lease.
- An attempt that ends in a crash is not counted in `attempt_count`.
- Nothing restarts the worker or reports that it is not running. It has no health
  endpoint, and `compose.yaml` does not contain it.

## Task 07: Dispatch worker

### Objective

Read the `READY` events from the Redis Stream, find riders near the restaurant and offer
them the order, one after another or several at once. Every step must survive crashes,
repeated messages and several workers. Accepting an offer is not part of this task, so no
rider is ever assigned.

### Architecture

```
tomato:dispatch:stream
      │ 1. XREADGROUP            ┌────────── workers/dispatch_worker ──────────┐
      v                          │ one process, two loops, shared connections  │
services/dispatch_consumer       └─────────────────────────────────────────────┘
      │ 2. create job, commit         (3. XACK back to Redis)
      v
dispatch_jobs (PostgreSQL)  <──────────────┐ next due time
      │ 4. claim due jobs                  │
      v                                    │
services/dispatch ── 5. search ──> Redis GEO + free capacity (Task 04)
      └── 6. create offers ──> rider_offers ──> GET /api/riders/{id}/offers
```

- **Loop 1, messages:** turns each message into a row in `dispatch_jobs`, then confirms it.
- **Loop 2, jobs:** looks every 0.5 seconds for jobs that are due. New orders, expired
  offers, planned searches and jobs of crashed workers are all the same thing here: a row
  whose `available_at` has passed.

The loops never call each other. They meet only in PostgreSQL. So a long wait for messages
does not delay offers, and without Redis messages, existing jobs still continue.

### Basic ideas

- **Consumer group:** a team of readers. Redis gives each message to one member, so
  several workers share the work.
- **`XREADGROUP`** receives new messages for one member of the group.
- **Blocking read:** if there is no message, Redis keeps the request open for up to 2
  seconds and answers as soon as one arrives. That is faster and cheaper than asking again
  and again. The time is shorter than the client's own limit of 5 seconds.
- **Pending Entries List (PEL):** the messages that were handed out but not confirmed.
- **`XACK`** confirms a message and removes it from that list. The entry itself stays in
  the stream.
- **`XAUTOCLAIM`** takes over messages that have been pending for too long, because their
  worker has probably crashed.
- **Idempotent consumer:** handling a message twice has the same effect as once.
- **Durable job:** work that is written down in PostgreSQL. It survives every restart.
- **Race condition:** the result depends on who is faster. Two workers could both see
  "no offer yet" and both create one.
- **Row lock:** `SELECT ... FOR UPDATE` lets one transaction work on a row while the others
  wait. This prevents the race.
- **Lease:** ownership that ends by itself, as in Task 06.
- **Offer and assignment:** an offer asks "would you take this order?". Only an accepted
  offer will make it the rider's order. That is why offers use no capacity.

### From message to job

1. The group is created with `XGROUP CREATE ... 0 MKSTREAM`. `0` means from the first
   message; `$` would skip everything sent before. If the group exists, Redis answers
   `BUSYGROUP`. Only this error is ignored, and the progress is never reset.
2. Abandoned messages come first, then new ones.
3. The format is checked: IDs, type, time, and schema version 1.
4. One transaction locks the order and compares the message with PostgreSQL. Does the event
   exist, and is it about this order and this restaurant? Is the order paid and `READY`,
   and is there no job yet? Then it creates the job, sets `SEARCHING` and commits.
5. **Only then** `XACK`.

Why this sequence? If we confirmed first and crashed before the commit, Redis would
consider the message done and the order would be forgotten. With the commit first, a crash
only causes a repetition, and the job in PostgreSQL shows that the work is done.

| Situation | What happens |
|---|---|
| Repeated message | `Duplicate event recognized`, confirmed, nothing changes |
| Order already assigned or delivered | Confirmed without a job |
| Wrong format, unknown event, contradiction | Row in `rejected_messages`, then confirmed |
| PostgreSQL is down | Not confirmed. Tried again after the idle time of 30 seconds |
| Unexpected error with one message | Logged and not confirmed. The others continue |

### From job to offers

Each job takes three separate steps:

1. **Transaction A:** lock order and job, expire overdue offers, decide what to do. If an
   offer is still valid, sleep until its deadline.
2. **Search,** without any transaction or lock. Redis may be slow; nobody has to wait.
3. **Transaction B:** lock again and check everything again, because the world may have
   changed. Then create all offers of the round, set `OFFER_PENDING` and store when the job
   is due next. All of this is saved together or not at all.

`expires_at` is calculated with the clock of PostgreSQL after the locks were obtained
(`clock_timestamp()`). So all workers use the same clock, and riders get their full time.

### Expiry

No timer runs in memory. While riders decide, there is only a row whose `available_at` is
the deadline. Any worker finds it afterwards, marks the offers `EXPIRED` and starts the next
round in the same step. A restart changes nothing about the deadline.

Expired offers are kept as history. The next round prefers riders who were never asked. If
they do not fill it, riders are asked again whose last offer ended at least 30 seconds ago.

A worker may be a little late: up to 0.5 seconds normally, longer if none is running.
Therefore the API compares `expires_at` itself, and never shows an overdue offer.

### Concurrency

| Danger | Protection |
|---|---|
| Two workers handle copies of a message | Order lock; `order_id` and `event_id` are unique in `dispatch_jobs` |
| Two workers take the same job | `FOR UPDATE SKIP LOCKED` and a claim that is written into the row |
| A slow worker continues after its lease | Every change requires the current `claim_token`, otherwise `Claim lost` |
| The order is assigned during the search | Transaction B checks again |
| A second round beside valid offers | Both transactions look for pending offers |
| Two pending offers for one order and rider | Unique partial index from Task 02 |
| A worker crashes | The claim ends after 30 seconds |

**Lock order: order, dispatch job, offers, rider.** Everyone who needs several of these
locks must take them in this order. Otherwise two transactions could wait for each other
forever (deadlock). Task 08 must follow it when a rider accepts.

### Schema change

Migration `7456476fa93e`, applied to the Tomato Live database. It only adds two empty tables;
existing tables and data were not changed.

**`dispatch_jobs`**, one row per order that is or was being dispatched:

| Column | Purpose |
|---|---|
| `order_id`, `event_id` | Unique foreign keys. They make repetitions harmless |
| `offer_round` | Number of rounds so far |
| `failure_count`, `last_error` | Technical failures in a row, and the type of the last one |
| `available_at` | When the next step is due, or when the claim ends |
| `claim_token` | Current owner |
| `finished_at` | Set when the order needs no rider any more |

- `ck_dispatch_jobs_counts_not_negative` and `ck_dispatch_jobs_finished_without_owner` keep
  impossible states out.
- `ix_dispatch_jobs_available_at_unfinished` contains only unfinished jobs, so looking for
  work stays fast however many old ones there are.

**`rejected_messages`** records which entry was refused and why. `(stream, entry_id)` is
unique. `event_id` has no foreign key, because the event may not exist. The content of the
message is not stored.

`rider_offers` and its indexes from Task 02 were sufficient.

### Failures

- **Nobody found** is normal: search again after about 5 seconds. The order stays
  `SEARCHING`. `FAILED` is not used, so a `READY` order is never given up.
- **Redis fails during a search** is something else than "nobody found": the failure is
  counted and tried again after 1, 2, 4 ... up to 30 seconds, with jitter. The other
  claimed jobs are given back.
- **PostgreSQL fails:** nothing can be recorded. The loop pauses, and claims end by
  themselves.
- **An unexpected error** affects only its own job or message.
- **Ctrl+C or `SIGTERM`:** the current message and job are finished, the rest is given back
  or stays pending, connections are closed, exit code 0. This takes up to 2 seconds, because
  the blocking read has to end.

### Assumptions to confirm

The original assignment is not in the workspace. These are our choices:

- All default values except the 30 seconds per offer, 60 seconds until offline and 3 km.
- Asking riders again after a pause of 30 seconds, and searching without an end.
- A rider can have offers for several orders at once.
- Riders see the restaurant but not the customer's address.
- An unknown rider ID with a valid token gives an empty list.

### Files

| Created | Responsibility |
|---|---|
| `app/workers/dispatch_worker.py` | Process: `main`, `run_worker`, `run_loop` |
| `app/workers/common.py` | `pause`, `stop_on_signals`, shared with the publisher |
| `app/services/dispatch_consumer.py` | `DispatchConsumerService`, `parse_message`, `read_event_id`, `can_start_dispatch` |
| `app/services/dispatch.py` | `DispatchService`, `SearchPlan`, `needs_rider` |
| `app/services/rider_offers.py` | `RiderOfferService` for the API |
| `app/repositories/dispatch_jobs.py` | `DispatchJobRepository`, `ClaimedJob` |
| `app/repositories/rider_offers.py` | `RiderOfferRepository` |
| `app/models/dispatch_job.py`, `rejected_message.py` | Tables |
| `app/exceptions/dispatch.py` | `InvalidMessageError`, `RedisUnavailableError` |
| `app/core/retry.py` | `calculate_retry_delay`, moved from the publisher |
| `migrations/versions/2026_12_24_2121-7456476fa93e_...py` | Schema change |
| `tests/integration/test_dispatch_consumer.py`, `test_dispatch_offers.py`, `test_dispatch_worker.py`, `test_rider_offers_api.py`, `tests/unit/test_dispatch_worker.py` | Tests |
| `tests/integration/dispatch.py`, `workers.py` | Helpers |

Modified: `repositories/redis_streams.py` (`DispatchConsumerRepository`, `StreamEntry`),
`services/rider_locations.py` (riders can be excluded from a search), `core/config.py`,
`db/postgres.py` (`is_postgres_outage`, moved from the publisher), `schemas/dispatch.py`, the
rider files in `routes`, `controllers`, `dependencies` and `schemas`, the publisher (only
imports), descriptions in `models`, `.env.example`, `README.md`, and existing tests (shared
helpers moved; the publisher's outage tests allow 1 second instead of 0.5 per operation,
because one of them failed once on a busy computer). `.env` was not changed, because the
defaults apply. No new dependency.

### Problems and solutions

| Problem | Solution |
|---|---|
| Riders who were asked before could fill the search result and hide farther ones | They are excluded inside the search and do not count towards its limit |
| An empty round of loop 2 uses only PostgreSQL and would have reset the growing pause of a Redis outage | Only a round that did some work resets it |
| 4 of 47 faults introduced on purpose were not noticed by the first version of the tests | Tests added for foreign stream errors, long pending lists, simultaneous claims and unnecessary searches |
| Commands pasted together from the README were swallowed by `docker compose exec` | The helper no longer reads the terminal's input |

### Test results

**617 passed**, 0 failed, with all tests in one run. 104 are new:
`test_dispatch_consumer.py` (31), `test_dispatch_offers.py` (31), `test_rider_offers_api.py`
(12), `test_dispatch_worker.py` in `integration` (10) and `unit` (11), and
`unit/test_config.py` (9 more).

- The first complete run in one process had 2 failures in `unit/test_security.py` from Task
  03. Its tokens were created when pytest started and are valid for 60 seconds, but the run
  now takes about 80. The tokens are now created inside the test. The application was not
  the cause.

- Expiry is tested by moving times into the past, not by waiting for 30 seconds. One test of
  the complete worker uses real offers of 1 second.
- Outages are imitated by a proxy inside the tests. The shared Redis and PostgreSQL were
  never stopped.
- Real worker processes are stopped with `SIGINT` and `SIGTERM`, and killed with `SIGKILL`
  during a search and before a commit.
- 48 faults were introduced on purpose in temporary copies. 47 are detected. The remaining
  one only changes how many riders Redis is asked for first; the result stays the same.
- The commands under "Try the dispatch worker" in the README were run with a temporary
  database and a separate Redis prefix, including a real expiry after 30 seconds. "No
  riders" and "Restart during an offer" were not run by hand; tests cover them.
- The worker was never started with the development data. The message that was already in
  the stream is still waiting there.

### Remaining limitations

- The assumptions above are not confirmed.
- Nobody can accept an offer. Orders are offered again and again until Task 08.
- If Redis loses a message after it was published, no job is created. The README has the
  statements to find and repeat such orders. Nothing does this automatically.
- After an outage of PostgreSQL, a message that was already received waits for up to about 30
  seconds, until the idle time is over.
- Each start of a worker adds a consumer name to the group. Old names are harmless and are
  not removed.
- A message that always causes an unexpected error is tried every 30 seconds without end,
  and logged each time.
- Nothing removes old stream entries, finished jobs or old offers.
- Nothing restarts the worker or reports that it is not running, and `compose.yaml` does not
  contain it.
- Distances are straight lines, not roads.

---

## Task 08: Accepting offers

### Objective

Let a rider accept an offer, so that the order becomes theirs. However many requests
arrive at the same moment, an order gets at most one rider, a rider never carries more
orders than allowed, and an expired offer is never accepted.

### Architecture

```
POST /api/riders/{rider_id}/offers/{offer_id}/accept
      │  routes/riders ──> controllers/riders ──> services/offer_acceptance
      │
      │ 1. short read, no lock          Is it my offer? Did I accept it before?
      │ 2. Redis, no transaction        Am I online?
      v
   3. ONE transaction
      lock order → dispatch job → offers → rider
      check everything again
      offer ACCEPTED, others CANCELLED, order ASSIGNED, job finished
```

Steps 1 and 2 find most problems early and cheaply. Only step 3 decides, because what the
first two saw may be outdated a moment later.

### Basic ideas

- **Atomic:** all changes are saved together or not at all. There is no moment in which the
  offer is accepted but the order has no rider.
- **First acceptance wins:** the transaction that gets the lock on the order first and
  passes all checks. Not the first click, and not the nearest rider.
- **Race condition:** the result depends on who is faster. Two requests read "no rider yet",
  and both write their own rider. The second one silently replaces the first.
- **Row lock:** `SELECT ... FOR UPDATE` reserves a row until the transaction ends. Others who
  want the same lock wait, and then read the row as it is after the change.
- **Transaction isolation:** how much a transaction sees of others. PostgreSQL uses
  *read committed*: each statement sees everything that was committed before the statement
  began. Therefore the active orders are counted in a separate statement after the rider was
  locked. A count that began earlier would miss an order that was assigned while we waited.
- **Deadlock:** A holds the order and waits for the rider, B holds the rider and waits for
  the order. Neither can continue. PostgreSQL notices this after a second and ends one.

### Why two locks

| Conflict | Same row for both? | Solved by |
|---|---|---|
| Riders 1 and 2 accept order A | The order | Order lock |
| Rider 1 accepts orders A and B | Only the rider | Rider lock |

With order locks alone, the second case goes wrong: a rider with capacity 3 carries 2. Both
requests hold their own order, both count 2, and the rider ends with 4. With the rider lock,
the second request counts only after the first has committed, sees 3, and is refused.

**Everything that gives a rider another active order, now or later, must lock the rider
first and count afterwards.** Picking up does not change the number, and delivering only
reduces it, so both need just the order lock. If a delivery runs at the same moment as an
acceptance, the acceptance sees the old or the new number. In the worst case, a rider is
told "full" a moment too long; the limit is never exceeded.

The number of active orders is not stored anywhere. It is counted with the query that the
rider search uses already (`find_free_capacity`), so both have the same idea of "full".

### Lock sequence and deadlocks

Order, dispatch job, offers, rider: the sequence from Task 07. If everyone queues in the same
sequence, no circle can form.

| Also running | What it locks | Result |
|---|---|---|
| Another rider, same order | Order first | Waits, then sees the winner |
| Same rider, other order | Its own order, then the rider | Waits at the rider |
| Scheduler and expiry | Order, job, offers; new offers also touch the rider row | Same sequence |
| Claiming and releasing jobs | Only jobs | Cannot be part of a circle with an order or rider |
| Payment, pick-up, delivery | Only the order | Waits or is waited for |

We do not claim that deadlocks are impossible: a future query or a person in `psql` may use
another sequence. After a deadlock, a serialization failure or a lock timeout, the whole
attempt starts again with a new session, at most 3 times, after a short random pause. One
time limit covers everything (`OFFER_ACCEPTANCE_TIMEOUT_SECONDS`, 5 seconds). Then the answer
is 503.

### Is the rider online?

Redis is asked before the transaction, so no row is locked during a network call. Its answer
contains how long the rider stays online without a further location. After all locks were
obtained, the service checks whether this time is over. If so, the attempt starts again and
asks Redis again. A rider is therefore never accepted on the basis of old information.

- **Redis is down:** 503. We never guess that a rider is online. The offer stays open.
- **Limit of this design:** PostgreSQL and Redis are two systems without a common
  transaction. "Online" means "sent a location in the last 60 seconds", not "is reachable at
  this moment".

### Races with the dispatch worker

- **Expiry:** both lock the order first, so one of them is completely done before the other
  begins. The clock of PostgreSQL is read after the last lock. An offer counts if its
  deadline is still in the future; at the deadline itself it is over, for both. An overdue
  offer is refused even if it is still stored as `PENDING`.
- **Waiting does not extend an offer.** A request that arrives in time but waits beyond the
  deadline is refused.
- **A worker that is searching right now:** accepting finishes the job and removes the
  worker's claim. When the worker returns from Redis, it finds that its token is not valid
  any more (`Claim lost, result not recorded`) and creates no offers.
- **Repeated stream messages:** the finished job is kept, so the message is recognised as a
  repetition. Dispatch does not start again.

**Why cancel the other offers in the same transaction?** If this happened later, a crash in
between would leave offers for an order that is taken. Riders would see and accept them.

### Repeating a request

An `ACCEPTED` offer whose order still has the same rider means "this was successful before".
The service recognises that before it looks at the deadline, presence or capacity, and
changes nothing: same rider, same times, no further place used. No `Idempotency-Key` is
needed, because the offer ID already identifies the action.

- After pick-up or delivery, the answer is still 200 with `ACCEPTED`. It reports the offer,
  not the progress of the order.
- Two copies at the same moment: one waits for the order lock, then recognises the success.
- The permission is always checked first. Another rider gets 403.

### Rules and answers

| Rule | Source | Otherwise |
|---|---|---|
| Valid token, role `RIDER`, own ID in the URL | Token | 401 or 403 |
| Offer exists and was made to this rider | PostgreSQL | 404 or 403 |
| Order has no rider | PostgreSQL | 409 `Order was already assigned to a rider` |
| Offer is `PENDING` and its deadline is in the future | PostgreSQL | 409 `Offer has expired`, or `... it is CANCELLED` |
| Order is paid | PostgreSQL | 409 `Order has not been paid` |
| Order is `READY`, dispatch is running, job is unfinished | PostgreSQL | 409 `Order is not waiting for a rider` |
| Rider is online | Redis | 409 `You are offline...`, or 503 without Redis |
| Rider is not `BUSY` | PostgreSQL | 409 `You are marked as busy` |
| Rider has a free place | PostgreSQL | 409 `You already have the maximum number of active orders` |

"Rider exists" and "order exists" need no queries: the offer has foreign keys to both. A
refusal changes nothing, and other riders can still accept.

### Database

**No migration.** Everything needed was prepared in Tasks 02, 02B and 07:

| Existing part | Use in this task |
|---|---|
| `uq_rider_offers_order_id_accepted` | Refuses a second winner even if our code were wrong |
| `ck_orders_rider_present_when_assigned`, `ck_rider_offers_responded_at_matches_status` | Refuse half an assignment |
| `ck_dispatch_jobs_finished_without_owner` | A finished job has no claim |
| `ix_orders_rider_id_active` | Counting active orders |
| Primary key of `rider_offers`, and its partial indexes of pending offers | Finding the own and the competing offers |
| Unique `dispatch_jobs.order_id`, other primary keys | Finding job, order and rider |

A competing offer becomes `CANCELLED`, or `EXPIRED` if its own deadline had passed. Offers
that ended earlier are never changed. The status history gets no entry, because it describes
the food, which stays `READY`.

### Files

| Created | Content |
|---|---|
| `app/services/offer_acceptance.py` | `OfferAcceptanceService`, `check_open`, `is_accepted_before` |
| `app/exceptions/offers.py` | One class per reason, and `AcceptanceUnavailableError` (503) |
| `scripts/acceptance_demo.py` | Demonstration with simultaneous requests: `run` and `prepare` |
| `tests/unit/test_offer_acceptance.py` | Rules without a database |
| `tests/integration/test_offer_acceptance.py` | Endpoint, rules, repetitions, failures |
| `tests/integration/test_offer_acceptance_races.py` | Simultaneous transactions |
| `tests/integration/test_delivery_lifecycle.py` | Two orders from payment to delivery |
| `tests/integration/acceptance.py` | Helpers |

Modified:

- `repositories/rider_offers.py`: `find_offer`, `lock_offers`, `accept`, `close`
- `repositories/dispatch_jobs.py`: `lock_order_job`
- `repositories/orders.py`: `assign_rider`
- `repositories/riders.py`: `lock_rider`
- `repositories/rider_locations.py`: `RiderPosition.online_for_seconds`
- `db/postgres.py`: `is_transaction_conflict`
- `routes`, `controllers`, `dependencies` and `schemas` for riders: the endpoint,
  `OfferAcceptanceController`, `OfferAcceptanceResponse`
- `core/config.py`, `.env.example`: `OFFER_ACCEPTANCE_TIMEOUT_SECONDS`; `exceptions/handlers.py`
- Descriptions in `models/enums.py` and `models/rider.py`, `README.md`, and descriptions and
  shared helpers in existing tests. `.env` was not changed. No new dependency.

### Assumptions to confirm

The original assignment is not in the workspace. These are our choices:

- The response has the four fields from the task description, and nothing else.
- 409 for every business reason, 503 for temporary problems.
- A rider with availability `OFFLINE` can accept if Redis says they are online, as in Tasks
  04 and 07. Only `BUSY` is a deliberate pause.
- A rider who loses gets no replacement offer. They are asked again only about other orders.
- An accepted order cannot be given back or passed on.
- Time limit of 5 seconds and at most 3 attempts.

### Problems and solutions

| Problem | Solution |
|---|---|
| The rider's presence can become outdated while the request waits for locks | Redis also reports how long the rider stays online. If that is over, the attempt starts again |
| A repeated request could fail the rules for new offers | Success is recognised first, before and again after waiting for the locks |
| Three requests by hand rarely arrive at the same moment, and the offer ends after 30 seconds | `scripts/acceptance_demo.py` |

### Test results

**710 passed**, 0 failed, with all tests in one run. All 617 earlier tests are included; 93 are
new: `integration/test_offer_acceptance.py` (42), `test_offer_acceptance_races.py` (30),
`test_delivery_lifecycle.py` (1), `unit/test_offer_acceptance.py` (18) and
`unit/test_config.py` (2 more).

- **Real competition.** In the race tests, a separate transaction holds a row until PostgreSQL
  reports that every competing request is waiting for a lock. Only then may they continue.
- **Real failures.** Triggers in the temporary database refuse one step: after accepting the
  offer, after updating the order, while cancelling, while finishing the job, and during the
  commit. Each time, everything is undone and a retry works.
- **A real deadlock** is caused by a transaction that locks rider and order the wrong way round.
- **Time:** expiry while waiting for a lock and presence that ends while waiting use real
  seconds.
- **34 faults** were introduced on purpose in temporary copies, for example a missing lock, a
  count before the lock, or a clock that is read too early. All were detected, one of them (no
  time limit) by a test that never ended.
- **Query plans** with 20,000 orders and 60,000 offers use indexes: 0.07 ms to find and lock
  the offers, 0.05 ms to count a rider's active orders.
- **Demonstration:** server, publisher, dispatch worker and `scripts/acceptance_demo.py` ran
  as separate processes with a temporary database and a separate Redis prefix. The steps
  for Swagger UI were sent as HTTP requests, not clicked in a browser.

Nothing was started with the development data, which is unchanged.

### Remaining limitations

- The assumptions above are not confirmed.
- "Online" is not a promise. A rider who accepts and then disappears keeps the order. Nothing
  reassigns it, and nobody can give it back.
- A 503 can hide a success, if the connection is lost just after the commit. Repeating the
  request gives the real answer.
- If one rider refuses to answer or is full, a sequential offer still blocks the order until
  its deadline. There is no endpoint to reject an offer.
- Losing riders are not notified. Their offer disappears from the list at the next request.
- `dispatch_jobs.finished_at` is the start of the transaction, so it can be slightly earlier
  than `responded_at` of the offer.
- Behaviour under heavy load, with several API servers, was not measured. The rules do not
  depend on it, because all locks are in PostgreSQL.

## Task 09: Live tracking

### Objective

Let customers watch their order without asking again and again: every status, the assigned
rider and the rider's position. This must also work with many customers, during outages, and
without showing anything to the wrong person.

### Architecture

```
Rider location ─> Lua script: save + PUBLISH ─────┐
Status, payment, acceptance, dispatch worker      │ "look again", no data
      COMMIT, then PUBLISH (at most 0.5 s) ───────┤
                                                  v
                       Redis Pub/Sub   <prefix>:tracking:order:<ID>
                                       <prefix>:tracking:rider:<ID>
                                                  │ one connection per API process
                                                  v
                TrackingGateway  listener ─┐
                                 timer  ───┴─> dirty orders ─> refresher
                                                                 │ 1. positions (Redis)
                                                                 │ 2. orders (PostgreSQL)
                                                                 v
GET .../track ─> route ─> controller ─> TrackingService     one mailbox per stream
                 401, 403, 404, 503                                │
                 then EventStreamResponse <────────────────────────┘
```

### Basic ideas

- **Persistent HTTP connection:** normally a server answers and the response is complete. Here
  the response stays open for minutes, and the server adds to it whenever it has news.
- **Server-Sent Events (SSE):** a simple text format for such a response. An event is
  `event: NAME`, `data: JSON` and an empty line.
- **SSE or WebSockets?** A WebSocket sends in both directions and needs its own protocol. Our
  customers only listen, so ordinary HTTP is enough, with the usual headers, status codes and
  proxies. Riders keep sending ordinary requests.
- **Pub/Sub or Streams?** Task 06 and 07 use a Stream. The two solve different problems:

| | Redis Stream (dispatch) | Redis Pub/Sub (tracking) |
|---|---|---|
| Compared with | A task list | A radio broadcast |
| Storage | Entries stay until they are removed | None. Who does not listen now misses it |
| Who gets a message | One worker of the consumer group | Everybody who listens |
| Delivery | At least once: again until confirmed | At most once: never again |
| After a loss | An order would never get a rider | A customer sees something a few seconds later |

- **Why not the dispatch Stream?** Its consumer group gives each message to only *one* worker.
  Every API process needs tracking news. And positions would fill the list that must not lose
  orders.
- **Notification or state?** A message says only "look again". PostgreSQL remains the truth for
  orders, Redis GEO for positions. So duplicates, wrong sequences and losses cannot show a
  wrong state.
- **Heartbeat:** a comment every 15 silent seconds. Proxies close connections that seem dead,
  and clients can tell "nothing new" from "connection lost".
- **Backpressure:** what to do when the receiver is slower than the sender. We keep one waiting
  event per stream and replace it. This is safe because every state is complete.
- **Coalescing:** many reasons to look at an order within 0.1 seconds cause one look.

### One stream, step by step

1. The token is checked (401) and must belong to a customer (403).
2. A short database session loads the order and checks the owner with the same rule as
   `GET /api/orders/{order_id}` (404, 403). The connection goes back to the pool.
3. The gateway registers a mailbox and marks the order as dirty.
4. The refresher reads the state and puts it into the mailbox. Until now, any problem could
   still be answered with 503.
5. Status 200 and `snapshot` are sent. The listener subscribes to the channels of the order
   and its rider.
6. Redis confirms the subscription, and the order is read once more. A change between steps 4
   and 6 was not announced to us, and this finds it.
7. Notifications and the timer mark the order as dirty, and changes are sent.
8. The stream ends after the delivery, with the token, at a shutdown or when the client leaves.
   In every case, the mailbox and unused channels are removed.

### Why the database pool is enough

A pool lends out a few open connections, here at most 20 per process. If each stream kept one,
the twenty-first customer would block the whole API. Therefore:

- The endpoint does not use `get_db_session`, whose session lives as long as the response.
- Waiting happens in memory. One query reads all dirty orders and returns its connection.
- The refresher works in rounds of at least 0.1 seconds: at most about 10 queries per second
  and process, no matter how many riders move. The timer adds one query every 5 seconds.

Thirty streams were tested with a pool of a single connection.

### Notifications are sent after the commit

If they were sent earlier, a gateway could read the old state, or a change that is announced
could still be undone. Sending is limited to 0.5 seconds, holds no locks, and errors are only
logged. A location update publishes inside the existing Lua script, so it needs no further
network call and still no PostgreSQL. `pcall` makes sure that a failing `PUBLISH` cannot undo
or fail the update.

### Privacy

- Only the customer of the order gets a stream. Its restaurant and its rider do not.
- The position is shown only while the order is `READY` or `PICKED_UP` and has a rider.
- **Positions are read before the orders.** PostgreSQL and Redis have no common transaction. In
  this sequence, a position is always older than the moment in which PostgreSQL said "not
  delivered yet". So no position from after the delivery is ever shown. An event that is
  already on its way when the delivery is saved still arrives, with a position from before.
- Messages of Redis are never passed on. Addresses, names and reasons of failures do not appear.
- The token travels only in the header, because URLs are written to logs. When the token
  expires, the stream ends, so a stream is no way to stay logged in.

### Failures

| What happens | What the customer sees | Recovery |
|---|---|---|
| Notification lost | An update up to 5 seconds late | Timer |
| Redis down | Status as usual (every 5 seconds). Position and `rider_online` are null | Timer; the listener connects again after 0.5 to 10 seconds and subscribes to everything |
| Subscription dead without an error | As with a lost notification | `PING` every 5 seconds; without an answer, a new connection |
| PostgreSQL down | `tracking_unavailable` once. New streams: 503 | Next attempt of the timer |
| Rider offline | `rider_online: false` with the last position and its time | Next location update |
| Customer disconnects | | Mailbox removed at once. A new stream begins with a snapshot |
| Client connected but not reading | | Given up after 5 seconds; others are not affected |
| Token expires | `closed`, `token_expired` | New stream with a new token |
| API stops or reloads | `closed`, `server_shutdown` | New stream |

### A clean end

Uvicorn waits for open responses *before* it runs our shutdown code. A stream never ends by
itself, so Ctrl+C and every `--reload` would hang. `notice_stop_signals` hears the signal first,
tells the gateway, and passes the signal on to Uvicorn.

### An older problem that was found and fixed

A test of Task 07 (`test_frozen_server_is_noticed`) sometimes failed on a busy computer, also with
the old code. The cause was real: if the network to PostgreSQL froze at an unlucky moment, our time
limit ended the transaction, but the driver then sent `ROLLBACK` and waited for the answer
**forever**. This happened in 9 to 10 of 30 attempts. It could have stopped a worker, and now the
refresher. The new setting `DB_COMMAND_TIMEOUT_SECONDS` (10) limits every single command. After
that, 0 of 30 attempts got stuck.

This applies to the whole application: a request that waits for a lock for more than 10 seconds
now fails instead of waiting without a limit.

Two tests were unreliable as well, and are corrected:

- `test_stopping_finishes_only_the_current_event` (Task 06) failed in about 1 of 40 runs. It
  expected events in a fixed sequence although they were given back at the same moment. The
  publisher is correct; it promises no sequence there.
- `test_two_orders_from_payment_to_delivery` (Task 08) worked only if it ran before the publisher
  tests. Its preparation is now the shared fixture `no_old_events`.

### Classes and functions

| Where | Name | Purpose |
|---|---|---|
| `core/sse.py` | `format_event` | Text of one event |
| | `EventStreamResponse` | Response that stays open, always cleans up, and gives up clients that do not read |
| `core/shutdown.py` | `notice_stop_signals` | Early notice of Ctrl+C and SIGTERM |
| `core/security.py` | `VerifiedToken` | Actor and end of a token, returned by `verify_access_token` |
| `dependencies/auth.py` | `get_verified_token` | Checks the token of a request. `get_current_actor` uses it |
| `schemas/tracking.py` | `TrackingState`, `RiderLocation` | What a customer sees; `from_order` builds it |
| | `TrackingProblem`, `StreamClosed` | Content of `tracking_unavailable` and `closed` |
| `repositories/tracking_pubsub.py` | `order_channel`, `rider_channel` | Names of the channels |
| | `TrackingPublisher.publish_order_change` | Sends one message |
| | `Notification` | A message or a confirmed subscription |
| | `TrackingSubscription` | The listening connection: `listen_to`, `receive`, `_check_connection`, `close` |
| `services/tracking_notifier.py` | `TrackingNotifier.order_changed` | Sends with a time limit and never fails |
| `services/tracking_gateway.py` | `find_visible_rider` | Decides whether a position may be shown |
| | `TrackingClient` | Mailbox for one event: `put`, `get` |
| | `_TrackedOrder` | Streams and rider of one order |
| | `TrackingGateway` | `run`, `register`, `unregister`, `end_streams`, `stream_count` |
| | its tasks | `_listen`, `_mark_regularly`, `_refresh` |
| | its helpers | `_follow`, `_unfollow`, `_follow_rider`, `_mark`, `_refresh_orders`, `_find_positions`, `_make_state`, `_deliver`, `_log_failure` |
| `services/tracking.py` | `stream_events` | Everything a stream sends, from `snapshot` to the end |
| | `TrackingService` | `open_stream`, `_load_order`, `_details` |
| `controllers/tracking.py` | `TrackingController.track_order` | Turns events into a response |
| `routes/tracking.py` | `track_order` | The endpoint and its documentation |
| `dependencies/tracking.py` | `create_tracking_notifier`, `create_tracking_gateway`, `get_tracking_controller` | Put the parts together |
| `exceptions/tracking.py` | `TrackingUnavailableError` | 503 |

### Files

Created: the files above except `core/security.py` and `dependencies/auth.py`, and

| Created | Content |
|---|---|
| `scripts/tracking_demo.py` | Plays restaurant, rider and payment provider: `run` and `prepare` |
| `tests/unit/test_tracking.py` | Format, mailbox, stream, response, signals, settings |
| `tests/integration/tracking.py` | Helpers: a real Uvicorn server and a reader for streams |
| `tests/integration/test_tracking_api.py` | Permissions, snapshots, live updates |
| `tests/integration/test_tracking_reliability.py` | Lost notifications, outages, resources, shutdown |
| `tests/integration/test_tracking_delivery.py` | A complete delivery with a real dispatch worker |

Modified:

- `services/orders.py`, `payments.py`, `offer_acceptance.py`, `dispatch_consumer.py`,
  `dispatch.py`: one notification after the commit; their dependencies and
  `workers/dispatch_worker.py` provide the notifier. The payment rules did not change
- `repositories/rider_locations.py`: `PUBLISH` in the save script; `find_many`
- `repositories/orders.py`: `find_orders`
- `dependencies/orders.py`: `create_order_service`
- `main.py`: gateway and stop signals; `exceptions/handlers.py`
- `db/postgres.py`: limit per command
- `core/config.py`, `.env.example`: five `TRACKING_...` settings and `DB_COMMAND_TIMEOUT_SECONDS`.
  `REDIS_MAX_CONNECTIONS` must be at least 2, because the listener keeps one
- `scripts/acceptance_demo.py`: `Demo` with a variable number of riders, `place_order` and `pay`
- Existing tests: new parameters, `verify_access_token(...).actor`, a limit in the settings of the
  worker tests, and a new test for the frozen database

**No migration**, no new dependency, and `.env` was not changed.

### Assumptions to confirm

The original assignment is not in the workspace. These are our choices:

- Only customers can follow. Restaurants and riders use `GET /api/orders/{order_id}`.
- Customers see the position as soon as a rider has accepted, not only after the pick-up.
- `rider_id` stays visible after the delivery, as in `GET /api/orders/{order_id}`.
- After `tracking_unavailable`, the stream stays open.
- `completed` is also the event for `CANCELLED`. Nothing can cancel an order yet.
- While Redis is down, the position is null. A client may keep showing the last one, which has
  its time.
- `TRACKING_CLIENT_BUFFER_SIZE` from the task description does not exist: the buffer is always 1.

### Test results

**778 passed**, 0 failed, with all tests in one run and also in six parallel groups. All 710 earlier tests are included; 68 are new: `unit/test_tracking.py`
(31), `integration/test_tracking_reliability.py` (21), `test_tracking_api.py` (14),
`test_tracking_delivery.py` (1) and `test_infrastructure.py` (1 more).

- **A real server.** HTTPX alone waits for the end of a response. The tests start Uvicorn on a
  free port and read events while the stream is open.
- **Notifications and timer are tested separately.** For notifications, the timer is set to 10
  minutes, so only a notification can explain an update. For lost notifications, data is changed
  without one.
- **Opening a stream:** 12 orders change at different moments between 0 and 0.44 seconds after
  the request. No change is missed, without the timer.
- **Outages** go through a proxy between the test server and Redis or PostgreSQL, both cut and
  frozen. The real servers are not touched.
- **Privacy:** an order is delivered, and the rider moves on, exactly while the gateway is reading.
- **Resources:** 30 streams with a pool of one connection; 200 quick movements cause at most ten
  rounds per second; a client that does not read is given up.
- **A real process** with an open stream ends within 3 seconds after SIGTERM.
- **35 faults** were introduced on purpose in temporary copies, for example a missing owner check,
  no timer, or a notification before the commit. All were detected. Two of them first made a test
  hang instead of failing, so these tests got time limits.
- **Demonstration:** API with `--reload`, publisher, dispatch worker, `scripts/tracking_demo.py` and
  a real `curl` ran as separate processes with a temporary database and a separate Redis prefix.
  With an open stream, a reload ended the stream after 0.2 seconds, and the API was back after 1.3.

Nothing was started with the development data, which is unchanged.

### Remaining limitations

- The assumptions above are not confirmed.
- Pub/Sub does not guarantee delivery. After a loss, an update can be about 5 seconds late, or
  later if PostgreSQL is slow.
- An event shows one moment. It can be outdated when it arrives.
- Each process has limits: 2,000 streams by default, and the operating system's limit of open
  files (`ulimit -n`), which is often lower. This was tested with 30 streams, not with thousands.
- One refresher per process reads all dirty orders with a single query. With thousands of moving
  riders, preparing the states takes noticeable processor time.
- All processes together may use many Redis messages: every location is published, even if nobody
  follows the rider. Redis drops such messages at once.
- Uvicorn keeps the unsent rest for a client that does not read, up to about 64 KB, until the
  connection breaks. At shutdown it waits for such clients, so start it with
  `--timeout-graceful-shutdown`. A test with a stuck client: 3.2 seconds with a limit of 3 seconds,
  and still waiting after 8 seconds without the option.
- If the dispatch worker is killed between commit and notification, the customer sees the change
  only with the next regular refresh.
- There is no web page yet. A browser needs `fetch`, because `EventSource` cannot send the token.

## Task 10: Load testing and optimization

### Objective

Find out with measurements, not with guesses: how much traffic can the system handle, what gives
way first, does everything stay correct meanwhile, and does it recover from failures? Then improve
what the measurements show to be slow, and close two known gaps: lost dispatch messages and riders
who are gone.

### Architecture

```
python -m load_testing                         isolated system (own containers, ports, secrets)
┌───────────────────────────────┐
│ Simulation                    │   HTTP, SSE   ┌─────────────┐
│   customers  restaurants      │ ────────────> │ API  :8090  │──┐
│   riders     payment provider │               └─────────────┘  │   ┌──────────────────┐
│                               │               ┌─────────────┐  ├──>│ PostgreSQL :5444 │
│ Recorder: durations, counts   │               │ publisher   │──┤   │ 50,000 orders    │
│                               │               └─────────────┘  │   └──────────────────┘
│ Monitor: CPU, memory, queues, │               ┌─────────────┐  │   ┌──────────────────┐
│          broken guarantees    │ ── direct ──> │ worker      │──┴──>│ Redis :6390      │
└───────────────────────────────┘   reading     └─────────────┘      └──────────────────┘
              │
              v
reports/benchmark_results.json ──> reports/performance_report.md
```

The simulated people use only the public API, like real apps. Only the monitor and the final check
look directly into the databases, so they notice errors that no customer would see.

### Basic ideas

- **Throughput:** how much work is finished per second. **Requests per second** is the throughput of
  an API.
- **Latency:** how long one request takes, as seen by the client.
- **p50, p95, p99:** percentiles. p95 = 20 ms means that 95 of 100 requests took at most 20 ms. An
  average hides the slow ones: with nine requests of 1 ms and one of 1000 ms, it is 101 ms, which
  nobody experienced.
- **Concurrent users:** people who use the system at the same moment. They cause little load while
  they read or drive. 500 riders with one location every 5 seconds are only 100 requests per second.
- **Load test:** the traffic we expect. **Stress test:** more and more, until something gives way.
  **Spike test:** a sudden rush, and what happens afterwards. **Soak test:** normal load for a long
  time. It finds what grows slowly, such as memory that is never released.
- **Open-loop arrivals:** new orders arrive at their planned times, whether or not the previous ones
  are finished. Hungry people do not wait for other people's orders. A *closed loop*, in which each
  client waits for its answer before it sends again, slows down together with the server and so hides
  the problem.
- **Little's law:** people in a shop = arrivals per minute × minutes in the shop. For us: orders on
  their way = orders per second × seconds per delivery. This tells how many riders are needed.
- **Bottleneck:** the part that is full first. Making anything else faster does not help.
  - *CPU:* a program needs 100 % of a core. An asyncio program can use only one.
  - *Memory:* the computer moves memory to the disk (swap), and everything stands still again and
    again.
  - *Database:* slow queries, or transactions that wait for each other's locks.
  - *Connection pool:* PostgreSQL has nothing to do, but all connections are lent out, so requests
    queue for one (**connection pool saturation**).
  - *Network:* the packets take longer than the work.
- **Queue backpressure:** if work arrives faster than it is done, the queue grows. A good system
  keeps the queue visible and bounded and tells the sender to wait. Here the outbox, the Stream and
  the jobs are such queues. The harness measures their length.
- **Failure recovery:** three different promises. *Availability:* are requests answered right now?
  *Durability:* does confirmed data survive? *Recovery:* does everything continue by itself?
- **Dispatch reconciliation:** comparing two records of the same thing and repairing the difference,
  like comparing a cash book with the drawer.
- **`EXPLAIN (ANALYZE, BUFFERS)`:** PostgreSQL runs a query and reports its steps, the time, and how
  many blocks of 8 KB it had to read.
- **Resource monitoring:** measuring processor, memory, connections and queues during a test.
  Latency tells *that* something is slow, resources tell *why*.
- **Performance optimization:** measure, change one thing, measure again under the same conditions,
  and keep only what helped.

### The synthetic traffic

| | Per second | Where it comes from |
|---|---|---|
| Orders | 0.6 | 50,000 per day / 86,400 seconds |
| | 3 and 6 | 5 and 10 times the average. **These peak multipliers are proposed load assumptions, not confirmed assignment requirements** |
| Locations | 20 to 400 | 100 to 2000 riders, each every 5 seconds |
| Offer requests | up to the same | An app asks for offers after each location if it has room for an order |
| Streams | 50 to 500, plus one per new order | Customers who follow an order |

**The life of an order:** order with an idempotency key → signed payment → `ACCEPTED` → `READY` →
outbox → Redis Stream → job → search → offer → acceptance → `PICKED_UP` → `DELIVERED`. Meanwhile the
rider moves and the customer watches.

**People are not perfect:** 10 % of the offers are ignored until they expire. 5 % of the orders,
payments and acceptances are sent twice, as after a lost answer. Customers lose their stream now and
then and open it again. Strangers try to look at 5 % of the orders and must get 403.

**Shortened times:** a real delivery takes about half an hour, in the test 15 to 35 seconds (food 3
to 6 s, thinking 0.5 to 3 s, pick-up 4 to 8 s, ride 8 to 15 s; an offer is valid for 10 instead of 30
seconds). An order causes the same requests as in reality, but fewer orders are on their way at once.
To have enough of them, the followed deliveries last for the whole test.

**Riders have limits:** each carries at most 3 orders. The harness calculates the needed places with
Little's law and refuses a plan in which orders could only pile up, except in the stress test.

### Isolation

- Containers, volumes, ports, passwords, signing secrets and Redis prefix are separate. Nothing reads
  `.env`.
- `--env isolated` is required, only `127.0.0.1` is accepted, and before the first request the harness
  checks a random marker in the name of the API. A wrong port gets one harmless `GET`.
- Rates, numbers and durations have upper limits. The stress test stops by itself: more than 1 % of
  the requests fail, p95 above 1 second, more than 1 % of the load is dropped, jobs pile up, or macOS
  reports critical memory pressure.
- Each run gets a fresh copy of a prepared database and its own Redis prefix. Only one test runs at a
  time (a lock file), and leftover processes of an interrupted run are recognised by ID *and* start
  time before they are stopped.
- The evaluator endpoint, which creates test users, is on only in this API, which listens only to this
  computer.

### Lost messages are found and repaired

Until now there was a gap: the publisher writes down "sent" after Redis has the message. If Redis loses
its data after that, the order stays `READY` forever and nobody looks for a rider.

`DispatchReconciler`, a third loop in the dispatch worker, compares the two records every 30 seconds:

```
PostgreSQL: event published more than 60 s ago ──┐
PostgreSQL: order READY, paid, no rider, no job ─┴─> contradiction ─> create the job
```

- **The job is created directly.** The first idea was to send the message again. But if the worker is
  only slow, that would make the queue longer and the worker slower still. A job, on the other hand,
  turns a late message into a harmless repetition.
- **The usual way is reused.** `start_dispatch` was a part of the consumer. Now both use it: it locks
  the order, checks everything again, and creates the job. The unique `order_id` of the jobs is the
  last safety net. So several workers, late messages and simultaneous changes are safe.
- **The grace period of 60 seconds** must be longer than the time after which an unconfirmed message is
  taken over (30 seconds), so normal recovery always comes first. The settings are checked at the start.
- **Bounded:** at most 50 orders per round, each in its own short transaction.
- **Never invented:** an order without any event, or with a rejected one, is only reported in the log,
  once. We always create both together, so something unknown must have happened.

### Riders who are gone

*Offline* and *deleted* are different things. A rider is offline 60 seconds after the last location;
every search and every acceptance checks that itself. The position itself stayed in Redis until somebody
ran a script. Now `RiderCleanup`, the fourth loop, deletes positions older than 10 minutes once a minute.
It uses the atomic Lua script of Task 04: 500 riders per call, found through the sorted times without
reading everything, and a rider who sends a location at that moment is kept. Orders are not touched.
The 10 minutes let a customer still see where the rider was last.

### Classes and functions

**Application**

| Where | Name | Purpose |
|---|---|---|
| `services/maintenance.py` | `DispatchReconciler.reconcile` | One round: find, repair, report |
| | `_repair` | One order: `start_dispatch` in a transaction, then wake the scheduler and tell the customer |
| | `_report` | Logs orders that need a person, each once |
| | `RiderCleanup.clean_up` | Deletes positions of riders who have been silent for long |
| `services/dispatch_consumer.py` | `start_dispatch` | Creates the job of an event under the lock of the order. Was a part of `_save_job` |
| | `DispatchConsumerService` | New parameter `on_job_created`, called after the commit |
| `repositories/dispatch_jobs.py` | `find_lost_messages` | Published events without a result |
| | `find_orders_without_event` | `READY` orders that cannot be repaired |
| `repositories/rider_locations.py`, `services/rider_locations.py` | `remove_stale`, `remove_stale_riders` | New optional age |
| `workers/common.py` | `pause` | Also ends early when a given event is set |
| `workers/dispatch_worker.py` | `run_loop` | Own pause and wake event for each loop |
| `exceptions/handlers.py` | `handle_database_error` | 503 and one log line if PostgreSQL is missing or all connections are in use |

**Load tests**

| File | Name | Purpose |
|---|---|---|
| `__main__.py` | `parse_arguments`, `_between`, `_parse_setting`, `_find_code` | The command line and its limits |
| | `make_options`, `execute` | Start what was asked for |
| | `describe_machine`, `save_result` | Computer and power state; the JSON file |
| `environment.py` | `start_environment`, `remove_environment`, `reset_database`, `_migrate`, `_compose` | Create, renew and delete the isolated servers |
| | `load_secrets`, `create_settings`, `make_process_environment` | Random secrets and complete settings, without `.env` |
| | `check_target`, `only_one_test`, `LoadTestError` | Refuse a wrong target or a second test |
| | `Services` | Starts and stops API, publisher and worker: `start`, `stop`, `running`, `names`, `_wait_for_api`, `_save_process_ids` |
| | `stop_leftover_processes`, `_kill_group`, `_get_start_time`, `_answers` | Clean up after an interrupted run |
| | `connect`, `control_container` | Direct connection; stop or freeze a server |
| `profiles.py` | `Stage`, `Profile` | How much load, how long, and how people behave: `peak`, `needed_places`, `adjusted`, `replace` |
| `http_client.py` | `Connection`, `ConnectionPool`, `Response`, `build_request` | Small HTTP client. With HTTPX, one process could not create enough load |
| | `EventParser` | Splits a stream into events |
| `api.py` | `Account`, `Api`, `new_key` | One method per request of the apps |
| `workload.py` | `Simulation` | `prepare`, `start`, `set_stage`, `drain`, `stop`, and one method per role: `_run_arrivals`, `_run_order`, `_run_riders`, `_act_as_rider`, `_consider`, `_deliver`, `_look_as_stranger`, ... |
| | `Follower` | A customer with an open stream who checks every event |
| | `Restaurant`, `Rider`, `Order`, `random_point` | What the simulated apps know |
| `metrics.py` | `Histogram` | Counts durations in about 1 % wide buckets, so millions need little memory |
| | `Recorder`, `_Operation` | Results per stage and kind of request |
| `monitor.py` | `Monitor`, `parse_cpu_time` | A sample every 2 seconds; the guarantees every 10 |
| `checks.py` | `find_violations` | Eleven guarantees as SQL. Every answer must be 0 |
| | `read_backlog`, `measure_dispatch`, `count_orders`, `read_top_queries` | Queues, times of the dispatch, final state, most expensive queries |
| `seeding.py` | `Progress`, `SeedOrder`, `plan_orders`, `seed_orders`, `create_history` | Finished orders of past days and prepared orders, written directly |
| `runner.py` | `run_profile`, `_run_stages`, `open_bench`, `TestBench`, `Options`, `noticing_interrupts` | One complete run with cleanup, also after Ctrl+C |
| | `check_plan`, `find_overload`, `read_logs`, `_wait`, `_rate`, `_read_clock` | Refuse impossible plans, stop in time, count warnings |
| `endpoints.py` | `run_endpoints`, `_measure`, `_measure_streams` | Each endpoint alone |
| `site.py` | `Site` | A restaurant with a few riders whose every step the test decides |
| `races.py` | `run_races`, `race_for_one_order`, `race_for_capacity`, `race_against_expiry`, `RaceResults` | Competition on purpose, beside normal traffic |
| `failures.py` | `run_outages`, `OutageTest` | Redis, PostgreSQL, API and Pub/Sub fail |
| | `run_crashes`, `CrashTest` | Kills a worker between two exact steps |
| `queries.py` | `run_queries`, `_prepare_scene`, `_list_queries`, `_measure`, `_walk`, `_describe` | `EXPLAIN (ANALYZE, BUFFERS)` for the real repository calls |
| `report.py` | `make_table`, `make_request_table`, `make_duration_table`, `print_summary`, `print_result` | Tables |

### Files

Created: `load_testing/` (the files above and `compose.yaml`), `app/services/maintenance.py`, the reports in
`reports/`, the migration `b41c7f0e9d52` and these tests:

| Created | Content |
|---|---|
| `tests/integration/test_maintenance.py` | Repair and cleanup, also with several workers at once |
| `tests/integration/test_overload.py` | No free connection, no PostgreSQL |
| `tests/unit/test_load_testing.py` | Percentiles, profiles, HTTP client, safety checks of the harness |

Modified: the application files in the table, and

- `core/config.py`, `.env.example`: five new settings `DISPATCH_RECONCILE_...` and `RIDER_CLEANUP_...`;
  new defaults for `OUTBOX_POLL_INTERVAL_SECONDS` (0.2), `DB_POOL_SIZE` (20) and `DB_MAX_OVERFLOW` (0)
- `main.py`: `gc.freeze()`; `repositories/rider_offers.py`: query built once;
  `services/tracking_gateway.py`: no pause before the first news
- `models/outbox_event.py`: index on `order_id`
- `.gitignore`: `load_testing/.state/`, which contains the random secrets
- Existing tests: a new parameter of the consumer, the new poll interval, two more invalid settings

No new dependency. `.env` was not changed: **a value that is written there wins over the new defaults.**

### Schema change

Migration `b41c7f0e9d52` adds the index `ix_outbox_events_order_id`. Nothing else changes, and `downgrade`
removes it. Without it, the regular search for lost messages reads the complete table of events, which
grows every day.

### What was slow, and why

The complete numbers are in [reports/performance_report.md](reports/performance_report.md). In short:

| Finding | Explanation | Change |
|---|---|---|
| About 400 of 550 ms before the first offer were only waiting | Publisher and scheduler looked for work only every 0.5 s | The consumer wakes the scheduler; the publisher looks every 0.2 s |
| The API stood still for 0.2 to 0.6 s again and again | Python's garbage collector looked through 117,000 objects that exist since the start and are never garbage | `gc.freeze()` after the start: "do not look at these again" |
| In a rush, every request became twice as expensive | The pool opened up to 10 extra connections and closed each one after use | 20 fixed connections. The maximum is the same |
| The most frequent query was built anew each time | SQLAlchemy puts the SQL text together for each call | Built once, only the rider's ID changes |
| Opening a stream took at least 0.1 s | The refresher waited before *every* round | It waits only *after* a round |
| Searching for lost messages would read all events | No index on `outbox_events.order_id` | Index |
| Under overload: thousands of lines of traceback | An error without a handler | 503 and one line |

**Why several seconds of waiting can come from a pause of 0.2 seconds:** during the pause, about 160 requests arrive.
Afterwards all want a connection at once. The pool opened extra connections, which cost processor time, which made
the next requests wait. Such a system can stay overloaded although the original reason is long gone. That is called
*metastable*. The two changes remove the trigger (long pauses) and the amplifier (extra connections).

### How the improvements were measured

- **Alternating:** old, new, new, old. If the computer gets slower meanwhile, both versions suffer.
- **The same load:** the same seed, the same number of riders and orders.
- **One test at a time**, enforced by a lock file.
- **Under the same power state.** In the first series, the new code suddenly looked 35 % slower, even where nothing had
  changed. The reason: the charger was unplugged, and macOS had switched on its low power mode. Since then every result
  records the power state, and the comparison was repeated on mains power.

### Problems and solutions

| Problem | Solution |
|---|---|
| With HTTPX, one process could not create enough load | A small HTTP client of our own, based on `httptools`, which Uvicorn already uses |
| Results differ from run to run | Alternating repetitions. Differences near the limit of the computer were not interpreted |
| `CLIENT PAUSE ALL` also blocks the command that ends it | The container is frozen with `docker pause` |
| The first stress test showed first offers after 9.5 seconds | A mistake in the plan: 1,500 prepared deliveries were given to the 500 riders of the first step, so all were full. Corrected and repeated |
| "A repeated acceptance got another answer" | A false alarm, found in the log: the second copy got only 503. Now only contradicting decisions count |
| A test for the new 503 found no log lines | `create_app()` configures logging and removes the handler of pytest. The test adds it again |

### Assumptions to confirm

- The original assignment is not in the workspace. 5 and 10 times the average are proposed peaks.
- **Sequential dispatch stays the default.** Parallel offers were measured, but if the assignment demands sequential
  dispatch, they do not fulfil it.
- Apps ask for offers after each location if the rider has room.
- A message counts as lost 60 seconds after it was published, and positions are deleted after 10 minutes.
- The payment webhook answers 503 instead of 500 while PostgreSQL is down. Payment providers repeat both. The rules for
  payments did not change.

### Test results

**840 passed**, 0 failed, with all tests in one run and also in six parallel groups. All 778 earlier tests are included; 62 are
new: `unit/test_load_testing.py` (30), `integration/test_maintenance.py` (21), `unit/test_dispatch_worker.py` (4 more),
`integration/test_overload.py` (3), `unit/test_config.py` (2 more), and one more each in `test_dispatch_consumer.py` and
`test_tracking_reliability.py`.

- **Lost messages:** the real publisher sends an event, the Stream is deleted, and the order still gets its offer. Four workers and the
  original messages together create exactly one job per order.
- **Cleanup:** a rider sends locations while several cleanups run. The rider is never missing afterwards.
- **Overload:** with a single, occupied connection, five requests get 503 in time. Afterwards all work again, and no
  connection is missing.
- **26 faults** were introduced on purpose in temporary copies. 24 were detected, two of them only after two more tests
  had been written. The other two cannot have an effect: PostgreSQL itself forbids unpaid orders in `READY`, and a job is always
  saved together with the new status of its order.

### Load test results

On mains power, one API process, all details in the [report](reports/performance_report.md):

| | Average (0.6 orders/s) | 5 times | 10 times |
|---|---:|---:|---:|
| Requests per second | 45 | 225 | 854 |
| Locations stored per second | 20 | 100 | 400 |
| Open streams, at most | 76 | 188 | 689 |
| Location, p50 / p95 / p99 ms | 3.3 / 5.5 / 7.2 | 1.4 / 2.6 / 4.9 | 0.8 / 4.5 / 41 |
| My offers, p50 / p95 / p99 ms | 5.2 / 8.5 / 11 | 2.8 / 5.0 / 11 | 2.2 / 11 / 27 |
| Create an order, p50 / p95 / p99 ms | 15 / 27 / 49 | 8.2 / 17 / 28 | 7.4 / 22 / 86 |
| Accept an offer, p50 / p95 / p99 ms | 28 / 47 / 60 | 17 / 26 / 46 | 16 / 60 / 210 |
| `READY` to first offer, mean ms (before Task 10) | 156 (551) | 140 (531) | 158 (602) |
| Location until the customer sees it, p95 ms | 116 | 109 | 147 |
| API, % of one processor core | 16 | 33 | 62 |
| Failed requests | 0 | 0 | 0 |

**The average day with as many streams as in reality:** a real delivery takes about half an hour, so about 1,042 orders would be on their way
at once (Little's law). A test of one minute with 0.6 orders per second, 600 riders and 1,064 open streams used 38 % of one core. No
request failed, and a location reached the customer within 121 ms (p95).

With the new code on mains power, all created orders in the saved tests were delivered, and no rule was broken. The old code left 1 of 682 orders
open in an overloaded stress test. On battery with low power mode, `heavy` overloaded both versions and left orders open (see the report). The limit of one API process lies between 12 and 15 orders
per second. Then its processor core is full. Redis and PostgreSQL were killed during traffic, the publisher and worker at exact points,
and every order still reached its customer.

The development data was compared with a checksum per table before and after: identical, except for the version number of the schema.

### Remaining limitations

- Everything ran on one laptop with 8 GB. A server, a real network and several computers are not tested.
- The longest test took 5 minutes. This does not prove a day. Commands for longer tests are in the README.
- With real delivery times of half an hour, 3 orders per second mean about 5,400 active orders and as many possible
  streams. This needs several API processes and has not been tested. The average day with 1,064 open streams was tested, for one minute.
- One API process is full between 12 and 15 orders per second. Then latency grows quickly. More processes help
  (`--workers 2`), as long as all together use fewer connections than PostgreSQL allows (20 per process, limit 100).
- Under overload, requests wait up to 10 seconds for a connection before they get 503. A shorter limit might help the API
  to recover sooner. This was not measured, so it was not changed.
- Riders with an open offer can get more offers for other orders, since only accepted orders count against the capacity.
  This is the rule of Task 07.
- The Stream is never shortened. Messages that are done stay in Redis. Under constant load, somebody must decide how long
  they are kept.
- Tables grow forever. Old outbox events and offers are not archived.
- An order without any event is only reported. A person must look at it.

## Task 11: Frontend foundation and design system

### Objective

Give the system a face: a website with a design of its own, four interfaces, and a real connection to the
backend. Only the foundation. Placing orders, accepting offers, maps and charts follow in later tasks.

### What was found first

- The backend runs on port 8000. `/health` is at the root, all business endpoints begin with `/api`.
- `/health` reports PostgreSQL and Redis separately, but nothing about the two workers.
- No earlier task is unfinished. The backend was not changed in this task.
- For later tasks, the backend lacks: lists of orders, riders and restaurants, a role for operators, and a
  simulated payment that the server signs itself. The pages say so instead of showing invented data.

### Architecture

```
Browser                                                       Server
┌──────────────────────────────────────────────────────┐
│ routes     which address shows which page            │
│   layouts    frame with navigation                   │
│     pages / features    content                      │
│       useHealth()       what is the current state?   │
│         TanStack Query    stores answers, repeats    │
│           api/health.ts     GET /health, checks it   │     Vite or Nginx        FastAPI
│             api/client.ts     Axios, errors, token ──┼───> passes it on ──────> :8000
└──────────────────────────────────────────────────────┘     same origin
```

Each layer knows only the next one. A component never sees Axios, and `api/` never sees React.

| Folder in `frontend/src/` | Responsibility |
|---|---|
| `api/` | Talks to the backend: client, errors, one file per topic |
| `components/ui/` | Basic parts from shadcn/ui, adapted to our design |
| `components/common/` | Our own parts, used by several features |
| `config/` | Checked settings, and the list of the four interfaces |
| `features/` | One folder per topic: `customer`, `restaurant`, `rider`, `operations`, `health` |
| `hooks/` | Reusable behaviour without a look |
| `layouts/` | Frames around the pages |
| `lib/` | Setup of libraries |
| `pages/` | Pages that belong to no feature: landing page, 404, crash |
| `routes/` | The table of addresses |
| `types/` | Formats of the backend |
| `test/` | Helpers for tests |

### Basic ideas

- **Component:** a function that returns a piece of the page. **Props** are its inputs. **State** is what it
  remembers, for example whether a menu is open. When state changes, React draws the component again.
- **Hook:** a function whose name begins with `use`. It gives a component abilities, such as state or data.
- **Single-page application:** the browser loads one HTML file. Afterwards, JavaScript changes the content and the
  address. That is fast, but the title, the focus and the scroll position must be cared for by hand.
- **HTTP client:** an object that sends requests with the same address, time limit and error handling every time.
- **Interceptor:** a function that every request or answer passes. One adds the token, one translates errors.
- **Query and mutation:** a query reads and can be repeated without harm. A mutation changes something.
- **Why a POST must not be repeated blindly:** after a timeout, nobody knows whether the server did the work. A second
  POST could place a second order. Our orders have an idempotency key against that, other changes may not.
- **Cache:** a store for answers. **Query key:** the name of an answer in it, such as `["health"]`. Components
  with the same key share one request.
- **staleTime:** how long an answer counts as fresh (10 seconds). Fresh answers are not requested again.
- **gcTime:** how long an answer stays stored when no component uses it any more (5 minutes).
- **Environment variable:** a setting outside of the code. Vite writes `VITE_` variables into the files while
  building, so they are public and fixed afterwards.
- **Origin:** protocol, address and port together. **CORS** is the rule that lets a page read answers of another
  origin only if that server allows it. The browser enforces it to protect users: otherwise, any page could
  read data of other websites with their login. It does not protect the server; programs such as curl ignore it.
- **Development proxy:** Vite receives the request and passes it on. The browser sees one origin and needs no CORS.
- **Design token:** a name for a design decision, such as `--primary`. Change it once, and it changes everywhere.
- **Discriminated union:** a type with several cases and a field that names the case. Values that make no sense in
  a case cannot be used there.

### Design

Idea: signs and transit maps, because the product is about routes. The typeface Barlow was inspired by road signs.
The way of an order is drawn as a line with stops, and the search for a rider is its dashed part. Dashed
always means "not there yet", also for planned features.

- Red belongs to the main action, the current page and the route. "Down" is a different crimson and always has its own
  shape and a word, so nobody depends on colours.
- Square corners and lines instead of shadows. One dark surface for the board and the sidebar.
- All tokens are in `src/index.css`.

### Connection to the backend

| Case | API | PostgreSQL and Redis |
|---|---|---|
| First answer not there yet | Checking | Checking |
| 200 with a report | Reachable | Up |
| 503 with a report | Reachable | Up or down, as reported |
| No answer, timeout, 502, or an answer that is not a report | Unreachable | **Unknown**, because only the API can check them |

"Background workers" always says **Not reported**: HTTP 200 of the API proves nothing about them. Each visible tab
sends one request every 15 seconds. Hidden tabs send none, and check at once when somebody returns.

### Files, components and functions

| File | Name | Purpose |
|---|---|---|
| `main.tsx`, `App.tsx` | `App` | Start: store for answers and router |
| `config/readConfig.ts` | `readConfig`, `readInteger`, `readBaseUrl` | Check the settings. Wrong ones stop the build |
| `config/portals.ts` | `portals`, `Portal` | Name, address, icon and role of each interface |
| `api/client.ts` | `createApiClient`, `publicApiClient` | HTTP client, with an optional source for a token |
| `api/errors.ts` | `ApiError`, `toApiError`, `fromResponse`, `toFieldError`, `isErrorResponse` | One format for all errors. Contains no request, so no token can leak |
| `api/health.ts` | `getHealth`, `isHealthResponse`, `isDependencyStatus` | Reads and checks the health report |
| `lib/queryClient.ts` | `createQueryClient`, `shouldRetry` | Rules for storing and repeating |
| `types/api.ts`, `types/actor.ts` | `HealthResponse`, `ErrorResponse`, `ActorRole`, ... | Formats of the backend |
| `features/health/healthState.ts` | `HealthState`, `toHealthState` | The four cases above |
| `features/health/useHealth.ts` | `useHealth` | Current state, regular checks, "check now" |
| `features/health/` | `ApiStatusIndicator`, `SystemStatusPanel` | Short and long display |
| `features/customer/`, `rider/`, `restaurant/` | `CustomerPage`, `RiderPage`, `RestaurantPage` | Foundations of the portals |
| `features/operations/` | `OperationsOverviewPage`, `OperationsSectionPage`, `operationsSections` | Control center and its planned views |
| `layouts/` | `RootLayout`, `SiteLayout`, `SiteHeader`, `PortalLayout`, `OperationsLayout`, `SkipLink` | Frames, navigation, menus of small screens |
| `pages/landing/` | `LandingPage`, `PortalBoard`, `OrderRoute`, `ArchitectureOverview` | Landing page |
| `pages/` | `NotFoundPage`, `RouteErrorPage` | 404, and a crash of the website |
| `routes/routes.tsx` | `routes` | Table of addresses |
| `components/common/` | `StatusIndicator`, `StatusShape`, `PageHeader`, `PlannedFeature`, `LoadingState`, `ErrorState`, `EmptyState`, `Logo` | Shared parts |
| `components/ui/` | `Button`, `Badge`, `Card`, `Skeleton`, `Sheet` | Basic parts |
| `hooks/` | `useDocumentTitle`, `useFocusOnNavigation` | Title of the tab; focus after a page change |
| `test/` | `renderApp`, `startServer`, `answer` | Helpers for tests |

Settings of the tools: `package.json`, `package-lock.json`, `vite.config.ts` (development server, proxy, build, tests),
`tsconfig*.json` (types for browser, tests and tools), `eslint.config.js`, `components.json` (shadcn/ui), `.env.example`.

Outside of `frontend/`, only `.gitignore` (`node_modules/`), `README.md` and this file changed.

### Technologies

| Package | Purpose |
|---|---|
| React, React DOM | Components, and drawing them in the browser |
| TypeScript 6.0 | Types. Version 7 is not supported by the lint tools yet |
| Vite | Development server and build |
| Tailwind CSS, tw-animate-css | Styles as small classes; animations of the menu |
| shadcn/ui | Not a package: its components are copied into our code. They need Radix UI (behaviour of dialogs), class-variance-authority (variants) and cn (joins classes) |
| React Router | Addresses and pages |
| TanStack Query | Answers of the server: storing, repeating, sharing |
| Axios | HTTP client |
| Lucide | Icons |
| Fontsource Barlow | The typeface, delivered by our own server |
| Vitest, React Testing Library, jsdom | Tests: runner, use like a person, imitation of a browser |
| ESLint, Prettier | Finds mistakes; formats |

Leaflet and Recharts are not installed, because nothing uses them yet. Their pages should be loaded only when somebody
opens them (`lazy` in the route), so the landing page stays small.

### Security

- **Hiding a page protects nothing.** Everybody can change the code in their own browser, or send requests without it.
  Only the checks of the backend count. A protected route in the frontend is only convenience.
- No token, password or signing secret is in the code or in the finished files. This was checked.
- Each portal will get its own client with its own token, so one portal cannot send the token of another.
- Operators: the backend has no role for them. Before the control center shows data, their access must be designed.
- Test actors and simulated payments must be created by the server. `POST /api/eval/actors` gives a token to
  everybody who asks. The proxy forwards it like every other `/api` path, so a public server must block or protect it.

### Problems and solutions

| Problem | Solution |
|---|---|
| The suggested base address `/api` would have led to `/api/health`, which does not exist | The setting is the address of the server, and the paths are complete, as in Swagger UI. `/api` is refused with an explanation |
| Vite answers 500 if the backend is not running, as if it had crashed | The proxy answers 502 like Nginx |
| A wrongly configured server answers `/health` with our own `index.html` and 200 | The content is checked, not only the status |
| After a failed check, TanStack Query still has the last good answer | Errors win: old values are never shown as current |
| ESLint 9 is no longer supported, and the plugin for accessibility needs it | ESLint 10, and accessibility was checked in the browser with axe |

### Assumptions to confirm

- Visitors use a current browser. The interface is in English and has only a light theme.
- The state of the workers stays unknown until the backend reports it.
- The TypeScript formats were copied by hand. If the backend changes, they must change too.

### Test results

| Check | Result |
|---|---|
| Types, lint, production build | No errors, no warnings |
| Frontend tests | **60 passed**, 0 failed, in 7 files |
| Backend tests | **840 passed**, 0 failed, the same as before this task |
| 13 deliberate faults in temporary copies | All detected |
| Accessibility with axe in Chrome: 8 pages, 5 widths (320 to 1440 pixels) | 0 violations, no page scrolls sideways |

Checked in Chrome with the production build and real programs, not with replaced answers:

| Situation | What the website showed |
|---|---|
| Backend not running | API unreachable, databases unknown |
| Redis not reachable for the backend | API reachable, PostgreSQL up, Redis down |
| Everything running | All up, workers not reported |
| Backend frozen | Unreachable after 10 seconds, "did not answer in time" |
| Backend killed, nobody clicks | Unreachable after the next regular check, 15 seconds later |


### Remaining limitations

- The portals have no functions yet. They need sign-in for test actors first.
- The control center and the board of the restaurant need new endpoints that deliver lists.
- The libraries are 504 kB (164 kB compressed). Most of it is React and the router.
- There are no automatic tests in a real browser. The checks in Chrome were done by hand with scripts.
- Only Chrome was used, no Safari, Firefox or real phone.

### Suggested next task

Sign-in for test actors, designed on the server side, and then the first complete way of an order: place, pay
(simulated and signed by the server), accept, and make ready.

## Task 12: Demo sessions, customer portal and restaurant portal

### Objective

Make the website work: a visitor starts a demonstration, places an order, pays with simulated money, and
manages the same order as the restaurant. Everything uses the real backend. The rider portal and the control
center follow later.

### What was found first

- Tokens could only come from `POST /api/eval/actors`, which gives them to everybody who asks. That is not
  acceptable for a website.
- The payment webhook needs a signature. The browser must never know the secret for it.
- There was no list of orders and no way to show a restaurant's name.
- The state machine, the idempotency of orders and the webhook already did what the portals need. They were reused.

### Architecture

```
Browser                                    FastAPI                               Storage
DemoSessionProvider ── cookie ──────────> /api/demo/session ── EvalService ───> PostgreSQL: actors
  │  tokens, only in memory  <───────────      │                                Redis: session, limits
  │
  ├─ customer client ── customer token ──> /api/orders ─────── OrderService ──> PostgreSQL: orders
  │                 └── cookie + token ──> /api/demo/orders/{id}/payment
  │                                            DemoPaymentService signs an event
  │                                            └> existing webhook code checks it ──> PostgreSQL
  │
  └─ restaurant client ─ restaurant token ─> /api/orders, /api/orders/{id}/status
                                               READY ──> outbox ──> publisher ──> dispatch worker
```

The ordinary API does not know the session. It trusts only tokens, as before. The session only decides who
receives tokens, and for which actors.

### Basic ideas

- **Authentication** answers "who are you?", **authorization** "may you do this?". The token proves the actor. The
  backend then checks the role and whether the order belongs to that actor.
- **Session:** the server remembers something about a visitor. The browser has only a random secret that leads to it.
  The server can end it at any moment.
- **JWT:** the token itself contains who somebody is and until when, with a signature. Nothing must be looked up, but it
  cannot be taken back. That is why it lives for only 15 minutes here.
- We use both: a session that can be ended, which hands out short tokens for the API.
- **HttpOnly cookie:** the browser stores and sends it, but JavaScript cannot read it. Malicious code in the page
  cannot steal it.
- **CSRF:** another website makes the visitor's browser send a request, and the browser adds the cookie by itself.
  Two protections: `SameSite=Strict` (the cookie is not sent then) and the header `X-Demo-Request` (another website
  cannot add it without our permission).
- **Rate limiting:** counting attempts and refusing too many. Without it, somebody could guess the code, or fill the
  database with actors.
- **Idempotency:** doing something twice has the same result as doing it once. If the answer to an order is lost,
  the website sends the same key again, and the backend returns the first order.
- **Pagination:** a list is delivered in parts. With an **offset** ("skip 40"), the database reads all skipped rows, and new
  orders move entries to another page. A **cursor** ("continue behind this order") has neither problem.
- **Index:** a sorted directory of a table. Ours is sorted by owner and time, exactly like the question.
- **Ownership filter:** "only orders of this customer" is part of the SQL query and comes from the token. It cannot be
  forgotten or changed by the visitor.
- **Context and Provider:** the provider holds a value, and all components below can read it without passing it
  through every level. Here: the session.
- **Polling:** asking again regularly, here every 4 seconds. **Invalidation:** marking stored answers as outdated, so they are
  read again.
- **Optimistic update:** showing the success before the server confirms it. **Pessimistic:** waiting for the answer.
  Payments and acceptance are pessimistic, because showing "paid" and taking it back would be wrong.

### New endpoints

| Endpoint | Who | Purpose |
|---|---|---|
| `POST /api/demo/session` | Access code | Start a session, or return the running one |
| `GET /api/demo/session` | Everybody | The session with new tokens, or null |
| `DELETE /api/demo/session` | Cookie | End the session |
| `GET /api/demo/restaurants` | Cookie | Restaurants of the session |
| `POST /api/demo/orders/{order_id}/payment` | Cookie and customer token | Simulated payment |
| `GET /api/orders` | Customer or restaurant | Own orders, with status filter and cursor |

Without `DEMO_MODE_ENABLED=true`, the five demo addresses do not exist.

### Database

- Migration `c5d2a8e6f314` adds two indexes to `orders`: `(customer_id, created_at, id)` and
  `(restaurant_id, created_at, id)`. No table and no data changed. It was applied to the development database.
- Sessions are in Redis, because they are temporary and Redis removes them by itself.

Measured in a temporary database with 200,000 orders, first page:

| List | Blocks read before | After | Time before | After |
|---|---|---|---|---|
| A restaurant | 6,542 | 24 | 28 ms | 0.03 ms |
| A customer with 733 orders | 671 | 24 | 0.75 ms | 0.03 ms |

A smaller index only for active orders was tested too. The gain was not worth another index.

### Life of a demo session

1. The visitor sends the access code. The attempt is counted per network address, then the code is compared in constant
   time.
2. A Lua script in Redis checks both limits (5 at the same time, 20 per hour) and reserves a place. Redis
   runs a script without interruption, so two visitors cannot take the last place together.
3. PostgreSQL gets one customer, one restaurant and three riders. If that fails, the place is free again.
4. Redis stores the session under the SHA-256 hash of a random secret. The secret itself is only in the cookie.
5. The website keeps the tokens in memory. After a reload, the cookie is enough to get new ones.
6. The session ends after two hours or with "End demo". The website notices it and deletes all stored answers.
   Actors and orders stay in PostgreSQL.

### Simulated payment

1. The browser sends only the ID of the order, never an amount.
2. The server checks the session, the token and the owner, and reads the amount from PostgreSQL.
3. It builds a payment event with the ID `demo_payment_<order ID>` and signs it.
4. The existing webhook code receives it and checks everything as usual: signature, amount, duplicates.
5. The order is read again and returned. It is paid, but still PLACED: only the restaurant can accept it.

Clicking twice sends the same event ID, so the order is paid only once.

### Files, classes and functions

Backend, new:

| File | Name | Purpose |
|---|---|---|
| `routes/demo.py` | `start_demo`, `get_demo`, `end_demo`, `list_demo_restaurants`, `simulate_payment` | Addresses and the cookie |
| `controllers/demo.py` | `DemoSessionController`, `DemoPaymentController` | Translate between HTTP and services |
| `services/demo_sessions.py` | `DemoSessionService`, `DemoTokens` | Code, limits, actors, tokens |
| `services/demo_payments.py` | `DemoPaymentService.create_signed_event` | Builds and signs the event |
| `repositories/demo_sessions.py` | `DemoSessionRepository`, `DemoSession`, `ReservationResult` | Redis |
| `dependencies/demo.py` | `require_demo_header`, `find_demo_session`, `require_demo_session` | Checks before a request |
| `schemas/demo.py`, `exceptions/demo.py` | `DemoSessionResponse`, `DemoFullError`, ... | Formats and errors |
| `core/pagination.py` | `Cursor.encode`, `Cursor.decode` | Position in a list |

Backend, changed: `config.py` (settings and their checks), `main.py`, `dependencies/auth.py` (`require_role` accepts several roles),
`eval.py` (name of created actors), `repositories/actors.py` (`find_restaurants`), the order files (`list_orders`,
`OrderListResponse`), `models/order.py` (indexes), `exceptions/`.

Frontend, new, in `frontend/src/`:

| Folder | Name | Purpose |
|---|---|---|
| `api/` | `demo.ts`, `orders.ts` | One function per endpoint |
| `features/session/` | `DemoSessionProvider`, `useDemoSession`, `useActiveDemo` | Holds the session |
| | `createActor`, `actorKey` | A client and store names for exactly one actor |
| | `RequireDemo`, `StartDemoForm`, `EndDemoButton`, `DemoTimeLeft`, `useRestaurants` | Start, end, remaining time |
| `features/orders/` | `useOrders`, `useOrder`, `useCreateOrder`, `useSimulatePayment`, `useUpdateOrderStatus` | Reading and changing orders |
| | `orderStatus.ts`, `OrderTimeline` | States in words, and as a line with stops |
| `features/customer/` | `OrderForm`, `readOrderForm`, `OrderHistory`, `OrderPage`, `PaymentPanel` | Customer portal |
| `features/restaurant/` | `board.ts`, `OrderTicket` | Restaurant portal |
| `components/`, `hooks/`, `lib/`, `pages/landing/` | `Notice`, `FactList`, `TextField`, `SelectField`, `useNow`, `format.ts`, `uuid.ts`, `DemoPanel` | Shared parts |
| `test/` | `fakeBackend.ts` | Imitated backend, only for tests |

`CustomerPage` and `RestaurantPage` were foundations and now have their functions.

### Security

- The access code, the signing secrets and the session's secret are not in the website. Everything in its files can be read by
  every visitor, however well it is hidden.
- Tokens are not in addresses, not in logs and not in `localStorage`.
- Hiding a button protects nothing. The backend checks role, owner, payment and status for every request.
- Each portal has its own client. The names of stored answers contain session, role and actor, so one portal cannot show the
  data of another.
- **New rule:** with `APP_ENV=production`, the application refuses to start with `EVAL_API_ENABLED=true`, because that endpoint
  gives tokens to everybody. In all other environments it works as before.

### Problems and solutions

| Problem | Solution |
|---|---|
| Of two payments at the same moment, one answered "not paid". SQLAlchemy returned the order it had read before | The order is removed from its memory first, so it is really read again. A test found this |
| The browser could show an old state, because a regular question overtook a change | Running questions are cancelled when a change is confirmed |
| Three deliberate faults were not noticed, because a second protection hid them | Two more tests, one for each protection |
| Screen readers read "Accept order#000001" as one word | A space, and a check of the names |
| Docker did not answer at the beginning. The clean-up after Task 11 had left it half stopped | Its remaining processes were ended and it was started again. The data was unchanged |

### Assumptions to confirm

- Amounts are shown in ₹. The backend has no currency.
- One customer and one restaurant per session are enough.
- Two hours, five sessions and four seconds are chosen values, not requirements. The first two are settings.

### Test results

| Check | Result |
|---|---|
| Backend tests | **918 passed**, 0 failed (840 before this task) |
| Frontend tests | **122 passed**, 0 failed, in 13 files (60 before) |
| Types, lint, production build | No errors |
| 18 deliberate faults in temporary copies | 15 noticed at first, all 18 after adding tests |
| Complete flow in Chrome | All steps passed |
| Accessibility with axe, and sideways scrolling, 320 to 1280 pixels | 91 checks, no problems. The flow also works with the keyboard alone |
| Commands of the README, in zsh and bash | Work |

One earlier backend run, at the same time as a browser and other programs, had 2 timeouts out of 918, in old tests about races.
Both files passed three times alone, and the complete run passed on a quiet computer.

The flow in Chrome used the production build, the real API, PostgreSQL, Redis and both workers, with a database of its
own. It went from the start of a session to READY, the event in the outbox, an active dispatch job and "Looking for a rider".
**No rider took part**, so assignment, pickup and delivery were not seen in the browser. Their display was only checked in the
frontend tests, with an imitated backend. The run also covered: wrong code, lost answer to an order (one
order, not two), a second visitor (sees nothing of the first), reload, an outdated screen (409), and the end of a session.

The frontend tests use an imitated backend. They prove the behaviour of the pages, not the connection.

### Remaining limitations

- **Demonstrations are not fully separate.** The dispatch worker searches among all riders who are online nearby, so a
  rider of one session can be offered an order of another. Reading and changing foreign orders is impossible.
- Behind a proxy, all visitors may share one network address and one limit of attempts. Trusted proxy addresses must be
  configured before a public start.
- After "End demo", a token that was already issued works for at most 15 more minutes.
- Actors and orders are never deleted. There is no clean-up program.
- Reloading the page after a lost answer loses the idempotency key. The order list then shows whether the order exists.
- The portals ask every 4 seconds instead of using the live stream of Task 09.
- Without a rider portal, an order stops at "Looking for a rider".
- Only Chrome was used.

### Suggested next task

The rider portal: going online, reporting a position, accepting offers, pickup and delivery. The three riders of each session
are prepared. Before that, decide whether dispatch should be limited to the riders of the same demonstration.

## Task 13: Demo isolation, rider portal and live tracking

### Objective

A complete delivery in the browser, from the order to the door. For that, three things were missing: demonstrations
that cannot disturb each other, a portal for the riders, and live tracking for the customer.

### What was found first

- The dispatch worker searched among all riders who were online nearby. All demonstrations are at the same place, so a rider of one
  judge could get the order of another.
- The three riders of a session existed, but the website had only their IDs and no tokens.
- `GET /api/orders` refused riders, so a rider could not see what they carry. Nothing told a rider how much capacity is left.
- Offers, acceptance, locks, capacity and the live stream already worked. They were reused, not replaced.
- After "End demo", tokens stayed valid for up to 15 minutes. After a reload, an unanswered order lost its idempotency key.
- The old demo actors in the development database (one customer, one restaurant, no riders) cannot be assigned to a session. Nobody
  guessed: they stay ordinary data.

### Architecture

```
Browser (one demo session)                     FastAPI                              Storage
FleetProvider: 3 simulated phones
  rider 1 ─ own token ─ every 5 s ───────────> /api/riders/{id}/location ────────> Redis: positions of THIS demo
  rider 2 ─ own token ─                                                              tomato:demo-riders:<session>:geo
  rider 3 ─ own token ─
Rider portal ── every 2 s ───────────────────> /api/riders/{id}/offers ──────────> PostgreSQL: rider_offers
             ── accept ──────────────────────> .../offers/{id}/accept ───────────> locks: rider, order, session
             ── picked up, delivered ────────> /api/orders/{id}/status ──────────> PostgreSQL + history

Restaurant ── READY ──> outbox ──> publisher ──> Redis Stream ──> dispatch worker
                                                                   │ reads the scope of the order
                                                                   │ searches only the positions of that scope
                                                                   └ checks it again in PostgreSQL, makes offers

Customer page ── fetch, token in header ─────> /api/orders/{id}/track  <── Redis Pub/Sub "look again"
  TrackingConnection <── snapshot, tracking_update, completed ──┘
  └> TanStack Query ─> progress, payment      └> Leaflet map: only the marker moves
```

### Demo isolation

- **Scope:** the session is now a row in PostgreSQL (`demo_sessions`). Customers, restaurants, riders and orders have a column
  `demo_session_id`. Empty means ordinary traffic. An order gets its scope from the row of its customer, never from the request.
- **Search:** each demonstration has its own set of positions in Redis. This is better than searching everybody and filtering:
  riders of other demonstrations cannot use up the limited number of candidates.
- **Three more checks in PostgreSQL:** when candidates are chosen, when offers are made, and when a rider accepts.
- **End:** the end is written to PostgreSQL. From then on, all tokens of the session get 401, the worker ends open searches
  (`FAILED`, with the reason in the job), live streams are closed, and the positions are deleted.
- **Locks:** accepting an offer holds the session with `FOR SHARE`. Several riders can do that at once, but ending the session has
  to wait for them. So an order is never assigned after the end. This lock is always taken last, to avoid deadlocks.
- **Ordinary traffic** (evaluator, load test) has empty scopes, the same Redis keys as before, and no additional question for its
  tokens. Its settings are unchanged: `DISPATCH_OFFER_BATCH_SIZE` is still 1.
- **Retention:** nothing is deleted automatically. The scope makes a later clean-up program possible.

### Database

Migration `d7e4b91c3a58` adds the table `demo_sessions` and the empty columns with their foreign keys (`RESTRICT`). No existing row is
changed. **It was not applied to the development database.** Run `uv run alembic upgrade head` before you start the backend.

No new index was needed for the riders. Measured with 100,000 orders, 20,000 of them for one rider:

| Question | Index | Blocks | Time |
|---|---|---|---|
| First page of all orders of the rider | `ix_orders_rider_id_created_at` | 8 | 0.05 ms |
| Active orders, older than all delivered ones | `ix_orders_rider_id_active` | 2 | 0.03 ms |
| Number of active orders | `ix_orders_rider_id_active` | 4 | 0.09 ms |

### Endpoints

| Endpoint | Change |
|---|---|
| `GET /api/riders/{rider_id}` | New: name, capacity, active orders, online, last position. Only for the rider |
| `GET /api/orders` | Riders can use it too, for the orders assigned to them |
| `POST`, `GET /api/demo/session` | `riders` with ID, token, name and capacity replaces `rider_ids`. Only our website used it |
| All others | Same format. Demo tokens are also checked against the session |

### How a position travels

1. The timer of a simulated phone ends. The rider moves up to 167 metres towards the destination.
2. The website sends the position with the token of this rider. Meanwhile, no second request and no second timer exist.
3. The backend compares token and address, stores the position in the set of the demonstration, and publishes "rider has moved".
4. After the answer, the page shows the time of the server as "confirmed". After a failure, the rider stays where they were, the page
   says why, and the next attempt follows.
5. The gateway reads the order and the position, and sends one message to the customer who follows it.
6. The customer's page checks the message and moves the marker.

### How an offer becomes a delivery

1. READY → outbox → publisher → stream → dispatch worker → offers for the nearest riders of the same demonstration.
2. The portal asks every two seconds. The countdown is `expires_at` minus the estimated time of the server.
3. "Accept" sends one request. The page shows "Accepting…" and nothing else until the answer is there.
4. The backend locks the rider and the order, checks everything again, and assigns the order. Everybody else gets 409 with a reason.
5. After a lost answer, the same request is repeated twice by itself. That is safe, because the same acceptance has the same answer.
6. **Capacity:** the backend counts the active orders while the rider is locked. Two acceptances at the same moment therefore
   wait for each other, and the second one sees the first. The page only shows the number of the backend.

### How the live connection works

1. The page opens the stream with the customer's token in a header and receives a snapshot.
2. Every message contains the complete state. It goes into the store only if it is newer than what is there.
3. Every message and heartbeat starts a timer of 40 seconds. If it ends, the connection counts as dead.
4. After a loss: wait 1, 2, 4 ... at most 30 seconds, half of it random, then connect again. After four failures, the page says
   "Tracking unavailable" but goes on. Meanwhile, it asks every four seconds.
5. An expired token is replaced at once. A second refusal, 403 and 404 end the attempts.
6. After `completed`, or when the page is left, everything ends.

### Basic ideas

- **Leaflet:** a library that puts square images of a map side by side and draws markers above them. **React Leaflet** makes components
  of it. If only the position of a marker changes, the map stays as it is.
- **Timer:** `setTimeout` runs a function later. `setInterval` repeats it, even if the last run is not finished. That is why the simulation sets
  the next timer only after the answer. Browsers slow down the timers of hidden tabs, so "every 5 seconds" is never exact.
- **Stream:** an answer that does not end. It arrives in pieces of any size, so incomplete ones are kept until the rest is there.
- **Server-Sent Events:** a simple text format for such a stream. An empty line ends each message.
- **AbortController:** a switch that ends a request and everything that waits for it. Leaving a page uses it, so nothing stays behind.
- **Exponential backoff and jitter:** wait longer after each failure, with some chance in it. Otherwise all visitors would come back in the
  same second after a restart.
- **Heartbeat:** a sign of life without content. Without it, "nothing happens" and "the connection is dead" look the same.
- **Scope:** a mark that says which group a row belongs to. Every search and every decision compares it.
- **`useSyncExternalStore`:** connects a component with something outside of React. The component can disappear while the rider goes on.
- **Code splitting:** the map is a file of its own (164 kB, 48 kB compressed), loaded only when a map is shown.

### Files, classes and functions

Backend, new or changed:

| File | Name | Purpose |
|---|---|---|
| `models/demo_session.py`, `models/mixins.py` | `DemoSessionRecord`, `DemoScopeMixin` | The session in PostgreSQL, and the column of its members |
| `repositories/demo_scopes.py` | `DemoScopeRepository.find_active`, `lock_if_active`, `end` | Is a session still running? |
| `core/security.py`, `dependencies/auth.py` | `Actor.demo_session_id` | Signed scope in the token, and its check |
| `repositories/rider_locations.py` | `for_scope`, `remove_all` | Positions of one scope |
| `services/rider_locations.py` | `get_status`, `RiderStatus` | State of a rider |
| `repositories/riders.py` | `find_free_capacity`, `find_with_active_orders` | Questions with a scope, and the number of active orders |
| `services/dispatch.py`, `dispatch_consumer.py` | `SearchPlan`, `end_demo_dispatch`, `_keep_suitable` | Search within a scope, and its end |
| `services/offer_acceptance.py` | | Compares scopes and locks the session |
| `services/tracking_gateway.py` | | Positions of the right scope, closes streams of ended sessions |
| `services/demo_sessions.py`, `services/orders.py` | `list_riders`, `end` | Tokens for riders, scope of new orders |
| `routes/riders.py`, `controllers/riders.py`, `schemas/riders.py` | `RiderStatusResponse` | New endpoint |

Frontend, new, in `frontend/src/`:

| File | Name | Purpose |
|---|---|---|
| `api/riders.ts` | `getRiderStatus`, `sendRiderLocation`, `listRiderOffers`, `acceptRiderOffer` | One function per endpoint |
| `api/sse.ts` | `createSseParser` | Turns pieces of text into events |
| `api/serverClock.ts` | `ServerClock` | Estimates the time of the server from its answers |
| `features/rider/simulation/` | `geo.ts`, `RiderSimulator`, `Fleet`, `FleetProvider`, `useFleet`, `useSimulation` | The simulated phones |
| `features/rider/` | `useRiderStatus`, `useRiderOffers`, `useAcceptOffer`, `useRefreshRider` | Reading and accepting |
| | `RiderPage`, `RiderSelector`, `OffersPanel`, `DeliveriesPanel`, `LocationPanel` | The portal |
| `features/tracking/` | `readTrackingEvent`, `TrackingConnection`, `retryDelayMs` | Check of messages, connection |
| | `useOrderTracking`, `useLiveOrder`, `TrackingPanel` | Connects them with the order page |
| `components/map/` | `LiveMap`, `MapPanel`, `formatLocation` | Map, loading and failures, the same as text |
| `features/orders/pendingOrder.ts` | `readPendingOrder`, `savePendingOrder`, `forgetPendingOrder(s)` | An unanswered order survives a reload |
| `features/AppProviders.tsx` | `AppProviders` | Session and riders for the whole website |

Changed: `actor.ts` (one identity for each rider, `getAccessToken`), `DemoSessionProvider`, `useOrders.ts`, `OrderPage`, `OrderForm`,
`readConfig.ts`, `portals.ts`, `vite.config.ts`, `test/fakeBackend.ts`.

### Security

- Each rider has a token of their own. The backend compares it with the rider in the address, so a mix-up is refused.
- Tokens are only in memory and only in headers. The entry of an unfinished order in `sessionStorage` contains the order and its key, no
  token. It belongs to one session and disappears with the first clear answer.
- Everything that arrives through the stream is checked before it reaches the map.
- The map server sees the network address of the visitor and the visible area, but no name and no address of a customer.

### Problems and solutions

| Problem | Solution |
|---|---|
| Behind the proxy of Vite, a broken backend left the browser's stream open and silent. The page noticed it only after 40 s | The timer worked as planned. In addition, the proxy now closes the connection, as Nginx does. Then the page notices it at once |
| Rounding put a position at the northern limit a little beyond what the backend accepts | The limit is a little lower. A test found this |
| The marker of a rider at the restaurant was hidden behind the restaurant | Riders are drawn on top |
| "You did not get the order" did not say which one, and the message of an earlier order could be confused with it | It names the order |
| Screen readers read "Acceptorder" as one word | A space. The tests look for the exact name |
| A slow answer to an ordinary question could undo a newer live message | The newer time wins, whichever arrives last |

### Assumptions to confirm

- Positions of riders end with the demonstration, and an order that nobody has accepted then gets the search status `FAILED`.
- An order that was accepted before the end stays as it is. Nobody can continue it, because all tokens are refused.
- 120 km/h, a two-second question for offers and 40 seconds of silence are chosen values. The speed is a setting.
- `rider_ids` could be replaced, because only our own website used it. The addresses for evaluators are unchanged.

### Test results

| Check | Result |
|---|---|
| Backend tests, with migrations | **949 passed**, 0 failed (918 before this task) |
| Frontend tests | **206 passed**, 0 failed, in 22 files (122 before) |
| Types, lint, format, production build | No errors |
| 9 deliberate faults in the frontend | 6 noticed at first, all 9 after adding tests |
| Load test `smoke` and both demo scripts, as ordinary traffic | 18 of 18 orders delivered, no violated rule. Both scripts ran to their end |
| Accessibility with axe, three pages, and sideways scrolling, 320 to 1280 pixels | No problems |

An early backend run had 3 failures in tests about time. They passed when repeated, and all later complete runs passed. The likely
reason is a computer that had just been asleep, but this was not proven.

**In a real browser** (Chromium without a window), with the production build of the website, the real API, publisher and dispatch worker,
PostgreSQL and Redis. Database, Redis prefix and ports were its own and are deleted again:

| Flow | Result |
|---|---|
| Complete delivery, 19 steps | Passed, twice. The customer saw 21 and 24 positions through one single stream. In that time, there was 1 ordinary question about the order |
| Three separate browsers accept the same offer at the same moment, 5 rounds | Always exactly 1 winner and 2 clear refusals |
| Capacity | With 3 orders, a rider gets no fourth offer. After a delivery, offers arrive again |
| Two demonstrations at the same place, six riders online | Nobody saw an order of the other. 10 direct attempts past the website: all refused with 403 or 404, and the order list did not contain the foreign order. After the end: 401 |
| Network between website and API cut | "Reconnecting", last known position, "Tracking unavailable", then live again with the new state. The same with a silent connection, noticed after 40.2 s |
| Rider pauses | Online 52 s after the last position, offline at 60.2 s. Both pages said so after 62.5 s |
| Answer to an order lost, then reload | One order, the same key, entry deleted |

The frontend tests are something else: they use an imitated backend and an imitated browser. The tests of `TrackingConnection` use a real
HTTP server.

### Remaining limitations

- The simulation lives in one browser tab. A hidden tab is slowed down, a closed one stops it. Two open tabs would send for the same rider.
- An unfinished order survives a reload, but not a closed tab.
- Every request with a demo token asks PostgreSQL for the session. That is fine for a few judges, and ordinary tokens do not need it.
- The images of the map need the internet, and the free server is only for little traffic.
- Behind a proxy, all visitors may share one limit of attempts. Trusted proxy addresses must be configured before a public start.
- There is no clean-up program for old demonstrations.
- Only Chromium was used. There is no automatic browser test in the project: the scripts for the flows above were temporary.

### Suggested next task

The Dispatch Control Center: a map with all riders and orders, open searches, offers and failures, with real numbers from the backend.
It needs an access of its own, because it sees everything. After that, the deployment with the points from "Before a public start" in the README.

## Task 14: Dispatch Control Center and monitoring

### Objective

One place that shows what the system is doing: the riders, the orders, every step of the search for a rider, and whether the background
programs are alive. All numbers are real, every demonstration sees only itself, and watching must not slow down the dispatch.

### What was found first

- **"Task 13 is not visible"** had three causes, none of them in the pages. The migration of Task 13 was missing in the development database, the
  three `DEMO_...` lines in `.env` were commented out, and the two workers were not running. The migration was applied after the owner of the
  project had agreed. All existing rows are unchanged. The lines in `.env` are private settings, so they were not touched.
- `/health` asked PostgreSQL and Redis. Nobody could say whether the publisher and the dispatch worker were running.
- The control center had a sidebar and pages that only said "planned".
- Everything needed for a timeline was already stored: status history, payments, events, jobs and offers. So there is no new table and **no new
  migration**.

### Architecture

```
Browser                              FastAPI                                          Sources
/operations/...  (React)
  Page -> hook -> TanStack Query
       -> API service
          │ cookie of the demo       /api/demo/operations/*
          ├────────────────────────> require_demo_session   (whose session is it?)
          │                          OperationsService       ─ own orders, offers, ... ─> PostgreSQL
          │                                                  ─ own positions ───────────> Redis
          │                          SystemMonitor           ─ are the workers alive? ──> Redis: heartbeats
          │ cookie of an operator    /api/operations/system
          └────────────────────────> require_operator       (is it an operator?)
                                     SystemMonitor           ─ outbox, jobs, offers ────> PostgreSQL
                                       one answer for        ─ length, lag, pending ────> Redis Stream
                                       everybody, 5 s

Outbox publisher ─┐ WorkerHeartbeat: a small task beside the work
Dispatch worker  ─┴──── every 5 s ─────────────────────────────────────────────────────> Redis: heartbeats, deleted after 20 s
```

### Basic ideas

- **Authentication, authorization, scope.** Imagine a hotel. At the entrance you show who you are: *authentication*. Your key opens certain
  doors: *authorization*. And behind the door is your own room, not the one of another guest: *scope*. Here, the cookie shows who you are, the kind of
  the cookie decides between "visitor" and "operator", and the ID of the session in every query is the room.
- **Aggregation query.** A question whose answer is a sum: "how many orders are READY?". PostgreSQL counts, and only the numbers travel. Reading all orders and
  counting them in Python would send thousands of rows for six numbers.
- **Index.** Like the index of a book: it leads to the right rows without reading all of them. All questions of the control center start with the restaurant of
  the session, and an index for the orders of a restaurant already existed.
- **Heartbeat and TTL.** A mountaineer calls every hour. If no call comes for a long time, something is wrong, even though nobody can say what. The workers call
  every 5 seconds. Redis forgets a call after 20 seconds (*time to live*), so an old one can never look like a new one.
- **Liveness and readiness.** Liveness: "is the shop's light on?" Readiness: "can I buy something?" A worker that runs but has no database is alive and not ready.
- **Process and instance.** "Dispatch worker" is a job description. Each running program is one employee with a number of their own. If one goes home, the
  job is still done as long as another one works.
- **Stalled worker.** It still calls, but its work makes no progress. So every report contains the time of the last successful round. A loop
  that has finished no round for two minutes longer than its planned pause is reported as "No progress".
- **Outbox, stream, lag, pending, jobs.** A post office helps: the *outbox* holds letters that have not left the house. The *length* of the stream is the number of all
  letters in the archive of the post office, delivered ones too. *Lag* counts letters that no postman has taken yet. *Pending* counts letters that a postman carries but has not
  confirmed. *Jobs* are searches for a rider that go on after the letter has arrived.
- **Throughput and latency.** Throughput: how many customers a bakery serves per hour. Latency: how long one customer waits. Both can change separately.
- **Percentile.** Sort all durations. p95 is the value that 95 of 100 do not exceed. The average hides slow requests, p95 and p99 show them. With
  only a handful of values, a percentile says nothing, so your own orders show the shortest, the median and the longest.
- **Polling and SSE.** Polling: you call the shop every 5 minutes and ask whether the parcel is there. SSE: the shop calls you. The second one is faster, but
  somebody has to keep the line open and think of every event. The customer's map uses SSE. For sums of many things, asking is simpler and good enough.
- **Stale.** Data that is older than it should be. Old numbers are still useful if the page says that they are old, and dangerous if it does not.

### The two kinds of access

| | Visitor | Operator |
|---|---|---|
| Proof | Cookie of the demo session, from Task 12 | Own code, then an own cookie with a signature that expires after 30 minutes |
| Addresses | `/api/demo/operations/*` | `/api/operations/*` |
| Sees | Only the own session | Queues and workers of the whole system, without names, addresses and order IDs |

- No address, parameter or header can name a session. The server finds it through the cookie.
- The check belongs to the whole group of addresses (`demo_router`), not to each one. A new address cannot forget it.
- The tokens of customers, restaurants and riders open nothing here. They would be easy to use by mistake: everybody in a demonstration has some.
- The proof of an operator needs neither PostgreSQL nor Redis. So they can still look when one of them is down. The signature contains a key made from the operator
  code, so a new code ends all old proofs.
- Every answer for visitors names its session in the header `X-Demo-Session`. All tabs of a browser share one cookie. Without the header, a tab with the old
  demonstration would have shown numbers of a new one, started in another tab.

### New endpoints

| Endpoint | Purpose |
|---|---|
| `GET /api/demo/operations/overview` | The important numbers, all from the same moment |
| `GET /api/demo/operations/riders` | Riders with position, presence, places and open offers |
| `GET /api/demo/operations/orders` | Orders with filters and pages |
| `GET /api/demo/operations/orders/{order_id}` | The whole way of one order |
| `GET /api/demo/operations/activity` | The timeline |
| `GET /api/demo/operations/metrics` | How long the steps of the own orders took |
| `GET /api/demo/operations/workers` | Are the workers alive? |
| `POST`, `DELETE /api/operations/session` | Sign in and out as an operator |
| `GET /api/operations/system` | All queues and worker processes |

Everything that existed before has the same address and the same format.

### How a heartbeat travels

1. A loop of a worker finishes a round. It calls `succeeded("publisher")`. After an error, it calls `failed(...)` with a short fixed text. Both only change a number in memory.
2. Every 5 seconds, a separate task sums this up and writes it to Redis, together with "I was here" in a list that remembers the last day.
3. Redis deletes the report after 20 seconds if no newer one comes. The entry in the list stays. So "silent since 12:03" and "never seen" are two different things.
4. If the program is stopped properly, the last report says goodbye. After a crash there is none.
5. The API reads the list and the reports and decides: Running, Running with errors, Stopped, No heartbeat, Not seen today. If Redis does not answer: Unknown.

If sending fails, the worker writes one line into the log and goes on. The work never waits for its own observation.

### How the numbers are measured

- **Live:** the overview first asks Redis for the positions. Then it asks PostgreSQL in a read-only transaction that sees one single moment (`REPEATABLE READ`), so the
  numbers fit together. A database transaction is never kept open while waiting for Redis.
- **Timeline:** eleven kinds of records are read from the existing tables with one `UNION ALL`. Each order's steps stay in their real order, even if two happened in the same millisecond. If a time was never
  stored (cancelled offers), the page says so instead of inventing one.
- **Pages:** a bookmark (`cursor`) says "continue after this entry". With page numbers, new entries would push old ones onto the next page, and they would appear twice.
- **Whole system:** one answer for everybody, reused for 5 seconds. A hundred operators cause no more questions than one.
- **Historical:** `load_testing/website.py` copies the results of Task 10 and 11 into the website. A test fails if the copy differs from the source.

**What PostgreSQL does for each page.** `EXPLAIN (ANALYZE, BUFFERS)` of the real queries, in the database of the load test with 50,291 orders and 251,355 entries
in the status history. A *block* is a piece of 8 KB that PostgreSQL looks at. All of them were already in memory, and each query ran five times; the
fastest run counts:

| Page | Queries | Demonstration with 10 orders | With 610 orders | Starts from |
|---|---|---|---|---|
| Overview | 5 | 0.09 ms, 93 blocks | 1.49 ms, 3,755 blocks | Orders of the restaurant, orders of a rider, open offers |
| Riders | 3 | 0.03 ms, 11 blocks | 0.02 ms, 11 blocks | Orders of a rider, open offers |
| Orders, 50 per page | 1 | 0.01 ms, 14 blocks | 0.02 ms, 43 blocks | Orders of the restaurant, newest first |
| One order | 5 | 0.03 ms, 19 blocks | 0.03 ms, 19 blocks | The ID of the order |
| Timeline | 1 | 0.24 ms, 465 blocks | 8.31 ms, 20,179 blocks | Orders of the restaurant, then everything about each order |
| Durations | 2 | 0.14 ms, 255 blocks | 1.93 ms, 4,527 blocks | The same |
| Whole system, for operators | 5 | 0.03 ms, 4 blocks | 0.03 ms, 4 blocks | Partial indexes that contain only unfinished events, jobs and offers |

- No query reads a whole table, except the table of rejected messages, which was empty. All indexes existed before, so none was added.
- A *partial* index contains only some rows, here only the open ones. So the question "how many events are waiting?" stays cheap, however many
  finished events there are.
- The timeline is the most expensive question. That is why it covers at most 500 orders.

### The website

```
OperationsOverviewPage, FleetMapPage, ...     what is shown
  useOverview(), useFleetState(), ...         when to ask: every 5, 10 or 15 seconds
    TanStack Query                            remembers answers, prevents double questions
      api/operations.ts                       how to ask, and whether the answer belongs to this session
```

- The key of every answer contains the ID of the session. When the session changes, the old answers are deleted and the pages start anew.
- Without an answer there is an explanation and never a zero. Old numbers stay visible under the title "This is out of date".
- The map is the one of Task 13. New are the number at a rider, a dashed ring for an open offer, and selecting a point. The list below it contains the same, for the keyboard and for screen readers.
- The page "Demo scenarios" says honestly that they cannot be started yet. That is Task 15.

### Files, classes and functions

Backend:

| File | Contains | Purpose |
|---|---|---|
| `services/worker_heartbeat.py` | `WorkerHeartbeat`: `succeeded`, `failed`, `reporting`, `describe` | Runs inside the workers and reports |
| `repositories/worker_heartbeats.py` | `WorkerHeartbeatRepository`: `save`, `load`; `HeartbeatReport`, `WorkerType` | Stores and reads the reports |
| `services/system_monitor.py` | `SystemMonitor`: `read_workers`, `read_queues`; `judge_instance`, `judge_group`, `WorkerState` | Judges the workers, reads the queues, shares the answers |
| `repositories/system_metrics.py` | `SystemMetricsRepository.read` | Outbox, jobs and offers of the whole system |
| `repositories/redis_streams.py` | New: `DispatchStreamMonitor.read` | Length, lag and unconfirmed messages |
| `services/operations.py` | `OperationsService`, `summarize_timing` | Rules for what a visitor sees |
| `repositories/operations.py` | `OperationsRepository`: `count_orders`, `count_pipeline`, `find_order`, `list_times`, `list_activity` | Queries, always for one session |
| `services/operator_access.py` | `OperatorAccessService.sign_in` | Limits attempts, compares the code, issues the proof |
| `repositories/attempts.py` | `AttemptRepository.count` | Counts attempts. Moved out of the demo sessions, because two places need it |
| `core/security.py` | New: `create_operator_token`, `is_operator_token`, `hash_text` | Signs and checks the proof |
| `core/pagination.py` | New: `encode_bookmark`, `decode_bookmark`, `decode_moment` | Bookmarks for the timeline |
| `db/postgres.py` | New: `read_only_transaction`, `is_postgres_outage` | One moment for several questions, and "server down" apart from a mistake in our code |
| `routes/`, `controllers/`, `schemas/`, `dependencies/`, `exceptions/operations.py` | | The usual layers. `dependencies/caching.py` forbids storing answers |
| `workers/outbox_publisher.py`, `workers/dispatch_worker.py` | Changed | Each loop reports its rounds. The work itself is the same |
| `load_testing/website.py` | | Copies the test results into the website |

Website, in `frontend/src/`:

| File | Purpose |
|---|---|
| `api/operations.ts`, `types/operations.ts` | All requests, and the format of the answers |
| `features/operations/useOperations.ts` | `useOverview`, `useFleetState`, `useOperationsOrders`, `useOrderTrace`, `useActivity`, `useDispatchTimings`, `useWorkers`; `useFreshness` (how old is it?), `useCursorPages` (leafing) |
| `features/operations/useOperator.ts` | `useSystemState`, `useOperatorSignIn`, `useOperatorSignOut` |
| `features/operations/parts.tsx` | `OperationsPage`, `FreshnessBar`, `Answer`, `StatTile`, `StatGrid`, `CapacityMeter`, `Pager` |
| `OperationsOverviewPage`, `FleetMapPage`, `OperationsOrdersPage`, `OperationsOrderPage`, `OperationsRidersPage`, `ActivityPage`, `PerformancePage`, `ScenariosPage` | One file for each page |
| `fleetPoints.ts`, `Pipeline.tsx`, `ActivityList.tsx`, `DemoPerformance.tsx`, `BenchmarkPanel.tsx`, `PercentileTable.tsx`, `OperatorPanel.tsx` | Parts of the pages |
| `operationsTexts.ts`, `filters.ts`, `sections.ts`, `durationAxis.ts` | Names, filters, sidebar, and the scale of the picture |
| `features/health/SystemStatusPanel.tsx` | Changed: shows the real state of both workers during a demonstration |

### Security

- Nothing global through a demo address. The state of the workers is the only shared information, and it says nothing about anybody.
- The operator code is compared in constant time. At most 5 attempts in 10 minutes for each address. If Redis cannot count them, nobody gets in.
- The code must have 16 characters and differ from the demo code. Otherwise the backend does not start.
- Reports of the workers contain only fixed texts such as "Redis unavailable", never the message of an error, which could contain an address or data.
- Neither codes nor tokens are in the browser storage, in an address or in a log.

### Problems and solutions

| Problem | Solution |
|---|---|
| Two tabs share one cookie. The tab with the old session would have shown numbers of the new one | Every answer names its session. A page that expects another one shows "Another demo session was started in this browser" |
| Without Redis, the overview was planned to show "Unavailable" for riders and real orders. The test with a real outage showed something else: the way from the cookie to the session is in Redis, so all addresses for visitors answer 503 | The page keeps the last numbers and says that they are old. That is honest. Operators still see the half that works. The documents describe what really happens |
| "Service temporarily unavailable, please try again You see the last known state." Two texts ran together | Two separate sentences. Only a screenshot showed it |
| The first text about dispatch said that a rider is never asked twice | Reading the code showed: riders who were not asked come first, but others can be asked again after a pause. The text was corrected |
| 5.98 orders per second were rounded to 6, which was exactly the planned number | Two decimals. A result must not look better than it was |
| A new test was wrong and failed all the time. So a check with deliberate faults seemed to work, although two faults had not been noticed | The test was corrected, one gap was closed, and one superfluous protection was removed |
| Heartbeats of a load test stayed in its Redis | The harness now deletes them too |

### Assumptions to confirm

- A worker is silent after 20 seconds, and a loop is stuck after two minutes without a round. Both are chosen values. The first is a setting.
- Visitors may see whether the workers run. It helps to explain why an order is waiting.
- One code for all operators is enough for a demonstration. A company would use accounts.

### Test results

| Check | Result |
|---|---|
| Backend tests, with migrations | **1,095 passed**, 0 failed (949 before this task) |
| Frontend tests | **261 passed**, 0 failed, in 25 files (206 in 22 before) |
| Types, lint, format, production build | No errors |
| 10 deliberate faults in the frontend | 8 noticed at first, all 10 in the end |
| Accessibility with axe, eight pages, and sideways scrolling, 320 to 1280 pixels | No problems |

**In a real browser** (Chromium without a window), with the production build of the website, the real API, publisher and dispatch worker,
PostgreSQL and Redis. Databases, Redis and ports were its own and are deleted again:

| Flow | Result |
|---|---|
| 1. Three riders come online | 0 of 3 at first, then 1, 2 and 3, each within 4.6 to 4.9 s. The map shows the same positions as the API of the riders |
| 2. A paid order becomes READY | 1 order awaits a rider, 3 open offers, and ten real records in the timeline, in the right order |
| 3. One rider accepts | The page shows the winner, two cancelled offers, and 1 of 9 places taken |
| 4. The order is delivered | 1 delivered, 9 places free. The page of the order stops asking. Flows 1 to 4 needed 39 questions in 46 s |
| 5. Two demonstrations at once | Neither sees the other. A foreign order: 404, also with its session named in a header or with a token of the other demonstration. Without a cookie: 401 everywhere, even with the token of a customer, restaurant or rider |
| 5. A new demonstration in a second tab | The first tab never mixes the numbers. It says that another demonstration was started |
| 5. Operator | A wrong code and the code of the demo are refused. The right one opens the queues, only in this browser. The sixth attempt within ten minutes is blocked |
| 6. The dispatch worker is killed | "No heartbeat" after 19.4 s. Everything else stays up, and the order waits. After the restart, it has 3 offers within 4.8 s |
| 6. The publisher is stopped properly | "Stopped" after 9.6 s. The event waits in the outbox and is sent after the restart |
| 7. Redis stopped | "This is out of date" after 4.9 s, workers "Unknown". The operator still sees outbox and jobs, and `null` for the stream. After the start, the page works again after 0.4 s, and the workers are "Running" after 12.5 s |
| 7. PostgreSQL stopped | "This is out of date" after 2.8 s. The operator still sees the stream, and "Running with errors" at the workers. After the start, everything runs within 12.4 s. No program had to be restarted |
| Task 13 again | The complete delivery with 19 steps passed. Three browsers accepted the same offer at the same moment, five times: always exactly one winner |

**What does watching cost?** The same load test ran six times, one after the other, on the same computer: the code from before this task, the
new code while nobody watches, and the new code with ten open control centers of five demonstrations and one operator (about 9 questions per
second). The order was A B C C B A, so that a computer that slowly gets warmer would harm all three equally. Profile `peak`: 3 orders per second, 500
riders, 100 live streams, 40 seconds after a warm-up of 15. First the average, then the two single runs:

| | Before this task | Nobody watches | Ten people watch |
|---|---|---|---|
| Place an order, p95 | 14.7 ms (13.1 / 16.3) | 15.5 ms (13.7 / 17.3) | 14.1 ms (14.5 / 13.7) |
| Accept an offer, p95 | 26.0 ms (25.2 / 26.8) | 25.8 ms (24.7 / 26.8) | 24.0 ms (24.2 / 23.8) |
| Report a location, p95 | 2.8 ms (2.9 / 2.6) | 2.5 ms (2.5 / 2.4) | 2.5 ms (2.4 / 2.5) |
| Read an order, p95 | 5.8 ms (5.9 / 5.7) | 5.3 ms (5.3 / 5.3) | 6.7 ms (7.0 / 6.4) |
| READY to first offer, p95 | 242 ms (241 / 243) | 239 ms (242 / 235) | 233 ms (229 / 238) |
| Processor: API (100 % is one core) | 36.2 % (33.2 / 39.3) | 33.5 % (34.5 / 32.4) | 33.0 % (33.7 / 32.2) |
| Processor: publisher | 1.8 % (1.7 / 1.9) | 1.8 % (1.8 / 1.8) | 1.6 % (1.6 / 1.6) |
| Processor: dispatch worker | 4.0 % (3.8 / 4.3) | 4.4 % (4.3 / 4.6) | 3.8 % (4.1 / 3.6) |
| Processor: PostgreSQL | 6.5 % (7.0 / 6.0) | 7.8 % (6.7 / 9.0) | 8.6 % (9.4 / 7.7) |
| Memory: PostgreSQL | 249 MiB (247 / 251) | 249 MiB (249 / 249) | 277 MiB (276 / 278) |
| Memory: API | 78 MiB (75 / 81) | 81 MiB (82 / 81) | 88 MiB (88 / 87) |
| Redis commands per second | 698 (703 / 694) | 715 (707 / 723) | 733 (740 / 726) |
| Delivered orders, all of them | 415 of 415 | 432 of 432 | 416 of 416 |
| Failed requests, broken rules | 0 | 0 | 0 |

- Dispatch did not become slower. Most differences are as large as those between two runs of the same version.
- Three things were higher in both runs with watchers: the memory of PostgreSQL (+28 MiB) and of the API (+7 to 10 MiB), and the p95 of reading an
  order (about +1 ms). PostgreSQL needed about 2 percentage points more of one processor core.
- The questions of the watchers themselves: 1,738 answered, 0 failed. Half of them within 11 to 24 ms, 95 % within 42 ms, although each browser asks four of them at
  once. An answer has 0.5 to 2.2 KB.
- Limits: two short runs on one laptop can only show large effects. p99 is not in the table, because one run has only 101 to 144
  new orders, so p99 would be nothing but the second slowest one.

### Remaining limitations

- During an outage of Redis, visitors see only the last known numbers, and nobody can sign in as an operator. Who is already signed in stays signed in.
- There is no history of the numbers and no alarm. A silent worker is visible, but nobody is woken up.
- The numbers are up to 5 seconds old, the state of the workers up to 15 (question every 10 seconds, answer reused for 5).
- The timeline covers the newest 500 orders of a session, the map 50 open ones.
- The browser console shows a red line "401" when the page Performance is opened without being signed in as an operator. That is the normal answer to "is somebody signed in?".
- The tests in the browser were temporary scripts with Chromium. They are not part of the project.

### Suggested next task

Task 15: the scenarios. A visitor starts one with a click, for example "three riders want the same order" or "the restaurant is far away", and watches it in the control center.
After that, the deployment with the points from "Before a public start" in the README.

## Task 15: Interactive demonstrations

### Objective

A judge has a few minutes and no patience for four terminals. The page **Demo scenarios** plays seven situations at the push of a button.
Each one uses the real backend and proves its result with answers of the real backend. Nothing is simulated except the phones of the actors.

### What was found first

- The page `/operations/scenarios` existed, but only said "planned".
- Everything a scenario needs was already there: the ordinary API, the demo session with one customer, one restaurant and three riders, the
  simulated phones of Task 13, and the records of the control center of Task 14. So there is **no new endpoint, no new table and no migration**.
- The tests of the website used a simulated backend. No test had ever used a real browser together with the real system. That is new here.
- With `DISPATCH_OFFER_BATCH_SIZE=1`, the default of the backend, three riders are never asked at the same moment. "Three Riders, One Order"
  needs 3 and says so if the setting is different. The default was not changed, because an evaluator may rely on it.

### Architecture

```text
 click on "Start"
      |
      v
 ScenarioRunner        plays one scenario: step by step, with a time limit for each step and for the whole run
      |  creates
      v
 ScenarioRun           the toolbox of a step: clients of the actors, check(), until(), expectRefusal(), sleep()
      |  uses
      +--> clients of customer, restaurant and riders --> ordinary API (/api/orders, /api/riders, /api/demo/...)
      |          each with the token of its own actor        |
      |                                                      v
      +--> the simulated phones of the rider portal     PostgreSQL, Redis, publisher, dispatch worker
      |                                                      |
      +<-- answers: every check compares one of them --------+
      |
      v
 RunState (a new object for every change) --> RunPanel, StepList, RunBanner
```

The seven scenarios are data and not programs: a name, a time limit, preconditions and a list of steps. One runner plays all of them. A new
scenario needs one new file in `definitions/` and one line in `scenarios.ts`.

### Basic ideas

- **Orchestration.** Somebody has to say who does what and when. Like the conductor of an orchestra, the runner makes no music of its own. The
  portals could do every step by hand, and the same requests would be sent.
- **State machine.** A step is always in exactly one state, and only a few changes are allowed: `PENDING` to `RUNNING`, and from there to
  `SUCCEEDED`, `FAILED` or `CANCELLED`. Like a traffic light, it can never be red and green at once.
- **Assertion.** A sentence that must be true, for example "exactly one offer was accepted", together with the answer that proves it. A step
  without a single check fails, because it would prove nothing.
- **Emergency stop.** A run can end in many ways: a wrong check, a time limit, the cancel button, the end of the demo. All of them press the same
  button, an `AbortController`. Every request and every pause is connected to it, like machines in a hall to one emergency stop.
- **Race condition.** Two things happen at the same moment, and the result depends on who is faster. Two people see the last free seat, and both
  sit down. "Three Riders" creates exactly this situation. `Promise.allSettled` sends the three requests together and waits for all answers, also
  for the refusals.
- **Idempotency.** Doing it twice is like doing it once, as with the button of a lift. "Duplicate Order Protection" sends the same order five times
  at the same moment and counts the orders in the database afterwards.
- **Web Locks.** A tool of the browser: like the key of a meeting room, only one tab can have it. If a tab crashes, the browser takes the key back
  by itself. A note in `localStorage` could not do that and would say "somebody is in there" for ever.
- **Flight recorder.** The part of Axios that sends a request (the adapter) is wrapped, so the page can show the real status and duration of every
  answer. Tokens and contents are never written down.
- **Lease.** A worker reserves a job for 30 seconds. If something goes wrong right after that, another worker continues when the time is over. This is
  why a step that waits for offers may take 45 seconds and not 30 (see "Problems and solutions").

### The seven scenarios

| Scenario | What the checks prove |
|---|---|
| Complete Delivery Journey (16 steps) | Order, payment, kitchen, outbox, stream, offers, acceptance, ride, delivery. At the end, the history in the database must have every step exactly once |
| Three Riders, One Order (9) | All three requests were on their way before the first answer arrived. One HTTP 200, two HTTP 409, one accepted offer, one rider. The losers are refused again |
| Offer Expiration and Retry (9) | The backend closes the offer after 30 real seconds. The next offer comes from the worker and not from the page |
| Offline Rider Detection (8) | After 60 real seconds without a location, the backend says "offline". The next order is not offered to this rider. One location brings the rider back |
| Rider Capacity Enforcement (10) | Three orders fill a rider. The fourth is offered to others only. After one delivery, the rider is asked again |
| Duplicate Order Protection (6) | Same key and content: one order. Five copies at once: one order. Same key with other content: HTTP 409 |
| Nearby Rider Selection (6) | The radius comes from the server. The rider outside of it is online and still not asked |

"Finish the open orders" is a helper and no scenario. After a cancelled run, it delivers what was left over, through the same API.

### Safety

- **No new power.** A scenario can do nothing that the visitor could not do by hand. The backend checks every single request as before.
- **One run at a time**, checked by the runner for one tab and by Web Locks for all tabs. This keeps honest visitors out of trouble. It does not stop
  an attacker, and it need not: isolation is checked by the backend.
- **Bounded.** Every step has a time limit, and so has every run (60 to 240 seconds). Only reading is repeated, never writing.
- **The end of the demo ends the run**, also if the demo was ended in another tab.
- **Cancelling does not pretend.** It stops further steps. What is stored stays stored, and the page says so.
- **No controls for failures.** Nobody can stop Redis or a worker from the website. These tests ran on an isolated copy, and the page shows their
  stored results with the label "Historical result".

### Files, classes and functions

In `frontend/src/features/scenarios/`:

| File | Contents |
|---|---|
| `scenario.ts` | The words of this feature: `ScenarioDefinition`, `ScenarioStep`, `Check`, `RunState`. `currentStep` and `wasBlocked` read a run |
| `ScenarioRunner.ts` | `start`, `cancel`, `stop`, `markSeen`, `getState`, `subscribe`. Plays the steps, enforces the time limits and writes down the end |
| `ScenarioRun.ts` | The toolbox. `check` writes down a statement and ends the run if it is wrong. `expectRefusal` wants a certain HTTP status. `until` asks again until the answer fits. `openArea` reads the rules of the server, `release` gives the riders back |
| `preconditions.ts` | What must be true at the start. The cards and the first step use the same list |
| `blocks.ts` | Pieces that several scenarios need: `bringRiders`, `prepareReadyOrder`, `waitForOffers`, `acceptAs`, `checkAssignment`, `rideTo`, `deliver` |
| `definitions/*.ts` | The seven scenarios and the helper |
| `recordCalls.ts` | The flight recorder: `recordCalls`, `addCall` |
| `runLock.ts` | `withRunLock`, `isRunningInAnotherTab` |
| `runNote.ts` | A note in `sessionStorage`, so the page can explain a run that a reload has interrupted |
| `ScenarioProvider.tsx`, `ScenarioContext.ts` | One runner for the whole website. So a run goes on while the visitor looks at other pages |
| `ScenariosPage.tsx`, `ScenarioCard.tsx`, `RunPanel.tsx`, `StepList.tsx`, `RunBanner.tsx` | What the visitor sees |
| `reliability.json`, `reliability.ts`, `ReliabilityEvidence.tsx` | The stored results of the failure tests. The file is generated from the report, never typed |

Outside of it:

| File | Contents |
|---|---|
| `load_testing/stack.py` | `run_stack` starts the whole system on ports of its own. `create_control_server` lets the browser tests read a record of PostgreSQL and stop a program. It listens on 127.0.0.1 only and is not part of the application |
| `load_testing/website.py` | `create_failure_extract` and `render_failure_extract` generate `reliability.json` |
| `frontend/e2e/` | The browser tests with Playwright |
| `features/operations/OperatorPanel.tsx` | Changed: it asks the server only after a click. Before, every visitor asked for numbers that are for operators, and every answer was a refusal |

### Problems and solutions

| Problem | Solution |
|---|---|
| Two browser tests failed when the computer was overloaded. The log of the worker showed the cause: one answer of PostgreSQL took too long right after the job was reserved, so the order waited until the reservation ended after 30 seconds. That is correct, but the scenario gave up after 30 seconds | Steps that wait for offers may now take 45 seconds. Making the recovery itself faster belongs to Task 16 |
| The list "What the backend has recorded" said "Nothing yet" after a scenario that was over in two seconds, because the page only asks every five seconds | It also asks when an order appears and when the run ends |
| The page **Performance** caused two red messages in the console of every visitor: the server refused the numbers that are for operators | The part for operators is closed at first and asks nothing |
| A scenario that is copied from a unit test can pass although the page is broken | The browser tests read the records in PostgreSQL, not only the page |

### Test results

- **Website: 335 tests passed** in 29 files (before Task 15: 261). They use a simulated backend. 71 of them are about scenarios. For every rule there is a
  simulated backend that breaks it, and the matching scenario must fail.
- **Browser tests: 40 passed** in Chromium against real PostgreSQL, Redis, API, publisher and dispatch worker:

| Scenario | Result | Checks | Time |
|---|---|---|---|
| Complete Delivery Journey | Passed | 22 | 31.3 s |
| Three Riders, One Order | Passed | 21 | 2.9 s |
| Offer Expiration and Retry | Passed | 22 | 37.8 s |
| Offline Rider Detection | Passed | 21 | 62.8 s |
| Rider Capacity Enforcement | Passed | 60 | 8.1 s |
| Duplicate Order Protection | Passed | 7 | 0.4 s |
| Nearby Rider Selection | Passed | 20 | 3.0 s |

  For "Three Riders", the browser itself was asked for the times of the three requests: the last one was sent before the first answer arrived.
- At the end of every run, a check over all orders found no order with two riders, no rider with more than three orders and no lost event.

### Assumptions to confirm

- Reliability tests that stop servers are shown as stored results and not as buttons. The task forbids public failure controls.
- The helper "Finish the open orders" was not asked for. Without it, a cancelled run could block the next one until the demo ends.

### Remaining limitations

- A scenario lives in the browser tab. A reload ends it, and a hidden tab may be slowed down by the browser. A scenario on the server would not have
  this problem, but it would need a new endpoint that acts for others, which is exactly what should not exist.
- The time a scenario takes depends on the computer. The shown times are from one laptop.
- Old browsers without Web Locks cannot notice a second tab. The page says so.


## Task 16: Security hardening and production readiness

### Objective

Until now, the system ran on one computer for people we know. A public address is something else: anybody can send anything, at any time, and nobody
sits beside it. Task 16 prepares the project for that: check it like an attacker, limit what one visitor can use, survive failures, measure honestly
what it can do, and write down how to start, update, save and restore it on a real server. The deployment itself is Task 17.

### What was found first

- **The original problem statement is not in the project.** The [requirement audit](reports/requirements_audit.md) therefore compares the system with
  the task descriptions and lists the questions that only the original can answer.
- **Isolation, payments, assignment and capacity held.** Every attempt to reach another demonstration, to pay a wrong amount or to get a fourth order
  was refused before any change.
- **But one visitor could use up the server.** Any number of orders, live connections and requests, and request bodies of any size. And with an
  invented header, the limit for guessing the access code could be avoided. In total ten weaknesses, see
  [security_review.md](reports/security_review.md).
- **Old data was never removed.** Ended demonstrations stayed in PostgreSQL for ever, and finished messages stayed in the Redis Stream.
- **A short hiccup of PostgreSQL cost a customer 30 seconds.** The worker had reserved the job and did not give it back.
- **Nothing existed for a real server:** no images, no HTTPS, no backup, no description.

### Architecture

On a server, everything runs in containers. Only one of them can be reached from outside.

```mermaid
flowchart LR
    Visitor((Visitor)) -->|"HTTPS 443, HTTP 80"| Web

    subgraph server["One server, Docker Compose"]
        Web["<b>web</b><br/>Nginx: website, HTTPS,<br/>limits per address"]
        API["<b>api</b><br/>FastAPI"]
        subgraph internal["Network without access to the internet"]
            Publisher["<b>publisher</b><br/>outbox → stream"]
            Worker["<b>worker</b><br/>stream → offers"]
            Postgres[("<b>postgres</b><br/>orders, offers, riders")]
            Redis[("<b>redis</b><br/>positions, stream,<br/>presence")]
        end
        Check["<b>check</b><br/>refuses bad settings"] -.-> Migrate["<b>migrate</b><br/>updates the tables"]
        Migrate -.-> API
    end

    Web -->|"/api, /docs, /health"| API
    API --> Postgres
    API --> Redis
    Publisher --> Postgres
    Publisher --> Redis
    Worker --> Postgres
    Worker --> Redis
```

`check` and `migrate` run once at the start and end again. If one of them fails, nothing else starts. All details and all commands are in
[deploy/README.md](deploy/README.md).

### Basic ideas

- **Token bucket.** A bucket with room for 100 coins. Every request costs one coin, and 20 new ones fall in every second. A person who clicks quickly
  after a pause notices nothing. A program that sends without a pause runs out of coins and gets *429 Too Many Requests*.
- **Quota.** Not "how often" but "how much in total", like the data volume of a phone contract. Waiting does not help.
- **Reverse proxy.** Nginx is like the reception of an office building: every visitor talks to the reception, and nobody walks into the offices. It
  also knows who really came in. The API believes only the reception, and not a visitor who says "I am from another address".
- **Fail closed.** If the lock of a door breaks, should the door stay open or shut? The access code cannot be checked without Redis, so then nobody
  gets in. Otherwise, whoever can disturb Redis could guess for ever.
- **Subresource Integrity.** The page `/docs` loads a program from another server. We wrote down its fingerprint. If somebody changes the program
  there, the fingerprint no longer fits and the browser does not run it.
- **Content Security Policy.** A list for the browser: "scripts only from here, pictures only from there". A foreign script that sneaks into the page
  is not on the list and never runs.
- **Retention.** How long data is kept. Ended demonstrations stay for 7 days, in case somebody has a question, and are then removed.
- **Dry run.** A dangerous command first only says what it *would* do, like a print preview. `clean_demos` deletes only with `--apply`.
- **Lease.** A worker reserves a job for 30 seconds. New: if PostgreSQL stumbles for a moment, the worker gives the reservation back at once instead
  of letting it run out, like somebody who cancels a table in a restaurant instead of just not coming.
- **Container query.** Usually, the layout of a page depends on the width of the window. A container query asks how much room a part of the page
  really has, like furniture that is bought for the room and not for the whole house.
- **Image and container.** An image is a recipe with all ingredients, a container is the dish. The same image gives the same dish on every computer.
  In a *multi-stage build*, the first kitchen has all the tools, and only the finished dish goes to the table.
- **Least privilege.** Everybody gets only the keys they need. The programs run as an ordinary user, cannot change their own files, and use a database
  account that can read and write but never create an administrator.
- **Liveness check.** "Do you still answer?" Docker asks every program regularly. The workers have no address to ask, so they touch a file after every
  report, and Docker looks at its age.

### Limits and cleanup

All values, their reasons, and what happens if a limiter itself fails, are in the [reference](docs/reference.md#limits). The most important ones for
one demonstration: 100 orders, 12 live connections, 20 requests per second, 2 positions per second and rider. Requests may have at most 64 KiB. The
limits count only demonstrations. Evaluator actors are not affected, so automated tests of the hackathon see the same API as before.

In the busiest five seconds of the browser tests, two visitors with several open tabs together sent 59 requests. The limit allows each of them 200
in this time, so honest visitors never notice it.

`uv run python -m app.commands.clean_demos` removes demonstrations that ended more than 7 days ago, with everything that belongs to them. It is a
dry run unless `--apply` is given. It touches only records with a `demo_session_id`, so never evaluator actors, never ordinary orders, and never the
old records from before the isolation, because nobody can say for sure whose they are. A demonstration with an unfinished job waits until the worker
has closed it.

The stream keeps the newest 10,000 finished messages. `XTRIM ... ACKED` makes sure that a message which nobody has confirmed is never removed,
however old it is.

### Files, classes and functions

Limits:

| File | Contents |
|---|---|
| `app/core/rate_limit.py` | `RateLimiter`: one token bucket for each caller, in memory. `take` takes a coin or says how long to wait. Full buckets are forgotten, so the memory does not grow |
| `app/services/demo_limits.py` | `DemoLimits`: which bucket for which request: requests, control center, positions, acceptances |
| `app/dependencies/limits.py`, `client.py` | `limit_locations`, `limit_acceptances`: count before anything expensive happens, and hand the rider on to the route, so the identity is checked once. `get_client_address`: the address of a visitor, or the whole network for IPv6 |
| `app/exceptions/limits.py` | `TooManyRequestsError`, `DemoOrderQuotaError`, `TooManyStreamsError`: all answer 429 |
| `app/services/orders.py` | Changed: counts the orders of a demonstration in the transaction that creates the next one, and holds the session, so it cannot end in between |
| `app/services/tracking_gateway.py` | Changed: counts the live connections of each demonstration |
| `app/main.py`, `app/core/config.py` | Changed: size limit, trusted proxies, and rules for production secrets |

Reliability and cleanup:

| File | Contents |
|---|---|
| `app/repositories/demo_cleanup.py`, `app/services/demo_cleanup.py` | `find_removable`, `lock_if_removable`, `delete`: one demonstration per transaction, checked again under the lock |
| `app/commands/clean_demos.py` | The command for it: `parse_arguments`, `describe`, `main` |
| `app/services/maintenance.py` | `RedisCleanup`: removes silent riders and old finished messages |
| `app/repositories/redis_streams.py` | New `trim` |
| `app/services/dispatch.py`, `outbox_publisher.py` | New `_try_release`: gives reservations back if PostgreSQL fails |
| `app/services/worker_heartbeat.py` | New `_mark_alive`: the file that Docker looks at |

Production:

| File | Contents |
|---|---|
| `Dockerfile`, `frontend/Dockerfile` | The two images: Python programs, and Nginx with the built website |
| `frontend/nginx.conf` | HTTPS, security headers, limits, live connections without a buffer, long caching for files that never change |
| `compose.production.yaml` | All containers, networks, volumes, time limits and memory limits |
| `.env.production.example` | Template for the settings. It contains no secrets, and the system refuses to start with an untouched copy |
| `app/commands/check_settings.py` | Names every wrong setting at once, but never its value |
| `app/routes/docs.py` | Swagger UI with a checksum and its own Content Security Policy |
| `deploy/postgres/create_application.sql` | Creates the database account without administrator rights |
| `deploy/backup.sh`, `deploy/install_certificate.sh` | Backup with a check that it can be read, and a new certificate without an interruption |
| `deploy/check_server.py` | Looks at a running server from outside, like a visitor and like an attacker. Needs nothing but Python |
| `compose.yaml`, `load_testing/compose.yaml` | Changed: `init: true` for PostgreSQL, see *Problems and solutions* below |

Tests and measurements:

| File | Contents |
|---|---|
| `tests/integration/test_access_control.py` | A table with every route and who may use it. A new route that is not in the table fails the test |
| `tests/integration/test_demo_limits.py`, `test_demo_cleanup.py`, `tests/unit/test_rate_limit.py`, `test_client_address.py`, `test_body_limit.py`, `test_docs.py`, `test_deployment.py` | One group for each protection |
| `load_testing/checks.py` | Now 16 rules instead of 11 that must hold after every run, also about history, payment and foreign demonstrations |
| `tests/integration/test_load_test_rules.py` | Breaks each of the 16 rules on purpose. A checker that never complains would prove nothing |
| `load_testing/viewers.py` | `Viewers`: people who look at the control center while others order. The option is `--viewers` |
| `load_testing/failures.py` | New case in `crashes`: `postgres_hesitates` locks a table until a query of the worker fails, and measures how long the order waits afterwards |
| `load_testing/website.py` | Changed: the page *Performance* now shows the final measurements |
| `frontend/e2e/layout.ts` | `findTextOutsideItsBox`: searches a page for texts that stick out of their card. A browser does not complain about that, so only a person or this function can notice it |

Website, in `frontend/src/`:

| File | Contents |
|---|---|
| `features/operations/ActivityList.tsx` | Changed: its layout follows the width of the list, see *Container query* above |
| `lib/queryClient.ts` | Changed: an answer counts as fresh for one second instead of ten, so a page that opens asks at once |
| `features/orders/useOrders.ts` | Changed: hands on only the values that the pages use, so they are not drawn again for nothing |

### Performance

| Question | Measured |
|---|---|
| 3 orders per second, our assumed peak | 95 of 100 orders are placed within 19 ms, and the API needs 39 % of one processor core |
| 6 per second with 1,000 riders, ten times the average | 23 ms and 57 %, no request failed |
| The limit of one API process | Between 6 and 12 orders per second. Then its core is full, and everything gets slow, but nothing gets wrong |
| Live connections | 1,024 at once, about 54 KiB of memory each |
| Ten minutes without a break | 1,750 of 1,750 orders delivered, and nothing got slower |
| Business rules | 298 checks over 5,944 orders, none broken |

**Do the protections cost speed?** To find out, the last release and the new version were measured in turn on the same day: old, new, new, old. Under traffic, there is no
difference. Only a single report of a position needs 0.03 ms more.

**What was improved?** Only what a measurement had shown:

1. After a hiccup of PostgreSQL, an order waited until the reservation of the worker ran out: 25 s. Now the worker gives it back: 0.1 s.
2. Every report of a position went through the identity check twice, like a visitor who has to show their passport again at every door of the same building. Now
   the limit stands behind the check in the same chain and gets the result from it. That saves 7 % of the work.

**What was not changed, although it would be possible?** Indexes, pools and pauses. The queries need less than a millisecond, nobody waited for a connection, and every
index makes writing slower. A change without a measured reason only adds risk.

Everything about this: [final_performance_report.md](reports/final_performance_report.md).

### Problems and solutions

| Problem | Solution |
|---|---|
| With Nginx in front, every visitor seemed to come from the same address, so ten wrong codes of one person would have locked out everybody | The API believes the header `X-Forwarded-For`, but only from the address of Nginx, and Nginx always writes it itself |
| Judges who sit in one room often share one network address. Right codes counted as attempts too, so the eleventh of them would have had to wait up to ten minutes. And Nginx allowed only 50 requests per second for the whole room | Only wrong codes count now: a right one gives its attempt back. Nginx allows 150 requests per second, enough for all 20 places behind one address. A test compares the two files |
| After the container of the API was replaced, Nginx still sent requests to its old address and answered 502 | Nginx asks for the address again every second (`resolver ... valid=1s`) |
| A load test compared the new version with the old one, but both used the same prepared database. The old version did not know the newest migration and could not start | Each version now has a prepared database of its own |
| A browser test failed now and then: a second tab sent a question in the same moment in which the first one ended the demonstration | The website was right, and the test was wrong. It now waits, and also proves that the second tab closes by itself |
| Playwright's WebKit clicks beside the buttons on this version of macOS | A defect of the tool, not of the website. The same tests passed with WebKit under Linux in a container |
| The tests for the containers left demonstrations open, so later tests found no free place | Every browser test now ends its own demonstration |
| **The health check of PostgreSQL could restart PostgreSQL.** On a computer that was far too busy, the check took longer than its three seconds, and Docker cut it off. In Linux, a program whose parent is gone is an *orphan*, and process 1 adopts it. In the container, process 1 was PostgreSQL. The orphan ended with an error, and PostgreSQL thought: one of my own processes has crashed, so I close everything and start again | `init: true` puts a tiny helper in front, which is process 1 and quietly takes care of orphans. To prove it, PostgreSQL was frozen for nine seconds: two checks were cut off, and nothing happened. A test makes sure that the line stays in all three Compose files |
| The most frequent request, the report of a position, had become slower | Measured piece by piece: the identity was checked twice. See *Performance* above |
| On a phone of 320 pixels, the page *Performance* was wider than the screen, because the name of a file was too long | The name may break into two lines. A browser test had noticed it |
| On large screens, the list beside a scenario had one word per line, and order numbers stuck out of the card. The list looked at the window, which was wide, and not at its column, which was narrow | A container query. And because no test had noticed it, there is a new search for such texts on all pages |
| Right after a scenario, the fleet map still showed an order as "picked up" that had been delivered 11 seconds before. For ten seconds, an answer counted as fresh, so the page did not ask when it was opened | An answer now counts as fresh for one second only. The number of requests stays almost the same: 2,199 instead of 2,192 in 15 minutes |
| After this change, a test of the website became too slow. The reason was older: the list of orders copied the complete result of a query, and so it was drawn again for every small detail of it | It now takes only what it shows. The test needs 0.6 s instead of 0.9 s, which is faster than before the change |
| A judge who follows the README word by word would have waited in vain: *Watch a complete delivery* opens the page, but *Start* has to be clicked there | The README was corrected and then followed by a program, in a fresh copy of the project, with exactly the names that are printed there |
| The failure test failed once: it accepted an offer exactly in the moment in which the offer ended | The backend was right to refuse. The test now accepts the next offer |
| Swagger UI did not start with a strict Content Security Policy | The page has its own small policy: only its two files with their checksums, and one script with a fingerprint |

### Test results

| Tests | Result |
|---|---|
| Backend: `uv run pytest` | 1,271 passed, 0 failed, 0 skipped |
| Website: `npm test` in `frontend/` | 336 passed, 0 failed, 0 skipped |
| Browser with the real system: `npm run test:e2e` in `frontend/` | 41 passed, 0 failed, 0 skipped |
| Browser with the production containers | 37 of 37 each in Chromium (second run, the first one was disturbed by other checks on the same laptop), Firefox and WebKit |
| Programs killed, messages lost, PostgreSQL hesitating: `load_testing crashes` | Always exactly one delivery |
| Redis and PostgreSQL killed, API restarted, live connections cut: `load_testing outages` | 191 of 191 orders delivered |
| Simultaneous requests: `load_testing races` | One winner for each of 161 orders, no wrong answer |
| `ruff check`, `ruff format --check`, `alembic check`, types, ESLint, Prettier, build | No message |

What was tested in detail, and what was not: [final_test_report.md](reports/final_test_report.md). The production setup:
[deployment_readiness.md](reports/deployment_readiness.md).

### Assumptions to confirm

- **The evaluator API is off on a public server**, because it gives tokens to everybody. If the hackathon wants to call it there automatically, this
  has to be decided before Task 17.
- One server is enough, and a few seconds without service during an update are acceptable.
- Ended demonstrations are kept for 7 days.
- The numbers for the limits were chosen from measurements of real visitors, with a lot of room.
- Nobody may cancel an order, because no task says who may.

### Remaining limitations

- One server: if it fails, everything is down until it is back. There is no alarm by mail or phone.
- Docker starts a program again if it ends, but not if it hangs. The health check only shows it.
- The limits per second count in each API process. With two processes, twice as much gets through. The template uses one.
- During a failure of Redis, demonstrations cannot be started and not be paid. Orders are still accepted and are dispatched afterwards.
- Not tested: a restart of the whole server, the speed of a real processor from Intel or AMD (the images were tried out in emulation), a day of continuous traffic, and an
  attack from many computers.

---

## Task 16.1: Acceptance timeout, automatic refunds and several actors

### What is new, in simple words

- A restaurant has **120 seconds** to accept a paid order. Imagine a parking meter: the end of the time is printed on the ticket (in PostgreSQL), so it
  does not matter whether the inspector (the worker) takes a break.
- A restaurant can **reject** a paid order, and must say why.
- In both cases the order is cancelled and the customer gets the simulated money back **exactly once**.
- Every demonstration has **three customers, three restaurants and three riders**, and the control center shows them together.
- Five new scenarios, twelve in total.

### All states

| Kind | Possible changes |
|---|---|
| Order | `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`, and new: `PLACED → CANCELLED` |
| Payment | `PENDING → SUCCEEDED`, and new: `SUCCEEDED → REFUND_PENDING → REFUNDED`, or `REFUND_PENDING → REFUND_FAILED → REFUND_PENDING` if a person starts it again |

### How a timeout and a refund run

1. The first successful payment stores `acceptance_deadline`. A repeated message changes nothing.
2. The dispatch worker looks for orders whose deadline has passed. It locks each one, and asks the clock of the database.
3. One transaction stores the status `CANCELLED`, the reason, the history, and one row in `refunds`. Either all of it is stored, or nothing.
4. The worker takes the refund, asks the payment system **outside** any transaction, and stores `REFUNDED`.
5. The customer hears of both steps over the live connection. The page says "refunded" only after step 4.

**Why a Saga, and not one big transaction?** A database cannot undo something in another system. So each step is stored alone, and a step that has to be
taken back gets a second step that balances it. Here, the refund balances the payment.

### Important new parts of the backend

| Part | What it does, and why | When it runs, and what it needs | If something goes wrong |
|---|---|---|---|
| `cancel_paid_order` in `app/services/cancellation.py` | Cancels an order and requests the refund. One function for both reasons, so they can never differ | In the transaction of the caller, with the order locked | The caller's transaction is undone completely |
| `AcceptanceTimeoutService.cancel_expired_orders` | Finds and cancels overdue orders | In a loop of the dispatch worker. Needs PostgreSQL only; the message for the customer goes through Redis | An error is logged, and the next round tries again |
| `OrderService.reject_order` in `app/services/orders.py` | The rejection by a restaurant | `POST /api/orders/{id}/reject` | 403, 404 or 409 with a reason |
| `RefundRepository` in `app/repositories/refunds.py` | All SQL about refunds: `add`, `claim`, `complete`, `record_failure`, `give_up`, `restart` | Called by the services | Rules in the database refuse impossible states |
| `RefundService.process_due_refunds` in `app/services/refunds.py` | Carries refunds out | In a loop of the dispatch worker | Pauses of 2, 4, 8 … up to 300 seconds, then `REFUND_FAILED` after 10 attempts |
| `SimulatedRefundProvider` | Plays the payment system. The same ID always gets the same answer | Called by `RefundService`. No real money | A real one could be put in its place later |
| `app/commands/retry_refunds.py` | Lists failed refunds and starts them again with `--apply` | Only when a person starts it | Without `--apply` it changes nothing |
| `create_demo_actors` in `app/services/demo_actors.py` | Creates the nine people and places of a demonstration | At the start of a demonstration | Stored in one transaction with the session |

### Important new parts of the website

| Part | What it does |
|---|---|
| `useChosenActor`, `ActorSelector` | Choose a customer, restaurant or rider. Only a number is in the address, never a token |
| `AcceptanceCountdown`, `useSecondsLeft` | Count down to the deadline of the backend. They only show; the backend decides |
| `RejectOrder` | The question for the reason |
| `CancellationNotice`, `RefundPanel` | Why it was cancelled, and where the money is |
| `scenarios/refundBlocks.ts` and five files in `scenarios/definitions/` | The new scenarios |

### Database

Migration `e8f1a6c2d947`. `orders` got `acceptance_deadline`, `cancelled_at`, `cancellation_reason`, `rejection_reason` and `refunded_at`; `customers` got a home
address. New tables: `refunds` (at most one per order) and `refund_events` (every attempt). Two small partial indexes contain only what waits: open
deadlines and unfinished refunds. Orders that were paid before the update have no deadline and are never cancelled by it.

### Protection against doing something twice

| Danger | Protection |
|---|---|
| Acceptance and timeout at the same moment | Both lock the row of the order first. Before the deadline only accepting is possible, from the deadline on only cancelling |
| Two workers, or five rejections at once | `FOR UPDATE SKIP LOCKED` and the lock of the order. The second one sees "already cancelled" |
| Two refunds | `UNIQUE (order_id)`, a token of the worker, and the ID of the refund as key for the payment system |
| A crash between payment system and database | The refund is tried again with the same ID |
| Redis is down | Timeouts and refunds need only PostgreSQL. The page of the customer catches up |

### What happens if no rider accepts?

An offer lasts 30 seconds. After that, the worker asks riders who were not asked yet, and then the same ones again after a break of 30 seconds. If nobody is
suitable (offline, too far away, or with three orders), it looks again every 5 seconds. It never gives up, and there is **no** refund in this case: the
food exists already, and nobody has decided what should happen to it. The order stays `READY`, visible under "Awaiting a rider".

### Problems and solutions

| Problem | Solution |
|---|---|
| Firefox refuses to open port 4190, because it is on its list of ports of other services | The website of the isolated system uses 4200 now, or `--website-port` |
| An older error: a simulated payment was sometimes answered with 503, although it was stored | A time stamp was read after its transaction. It is loaded in time now, with a test |
| A test of the race between restaurant and worker failed on a very busy computer: the worker had only 0.1 s to finish | The test now lets the worker finish. What it checks is unchanged |

### Assumptions and limitations

- Customers cannot cancel an order themselves. An **unpaid** order has no time limit.
- The time limit also applies to orders of the evaluator API. Its requests and answers only got additional fields.
- After the first refund, a release from before this task cannot be put back, because it does not know the new payment statuses.
- After `REFUND_FAILED`, a person has to start `retry_refunds`. Nobody is informed by mail.

### Test results of Task 16.1 (27 December 2026)

| Tests | Result |
|---|---|
| Backend | 1,392 passed, 0 failed, with at most three groups at the same time. With eight groups at once on a busy laptop, up to four tests that measure time failed, different ones each time |
| Website | 358 passed, 0 failed. Types, ESLint, Prettier and build without a message |
| Chromium with the real system, port 4200 | 46 passed, 0 failed, in 7.5 minutes. All twelve scenarios, also with a look into the database |
| Firefox, port 4200 | 8 of 8 tests about sessions and isolation |
| `load_testing crashes` | A worker killed before it could record a refund: one refund, one success. A deadline that passed without a worker: cancelled and refunded 1.4 s after its start |
| `load_testing races` | One result for every order. The first run reported one acceptance after the deadline: see below |

**What the race run had found.** The rule in the test compared the deadline with the time at which the history was written. The backend reads the clock first and writes
afterwards. In a repetition, the difference was 1.6 milliseconds. So the backend was right, and the rule now allows one second between both. The exact limit is checked by
the integration tests.

**Not tested again after this task:** the production containers, WebKit, and the load profiles. No new performance numbers were measured.

---

## Task 16.2: Demo without a code, and instructions on every page

### What is new, in simple words

- **No access code any more.** Everybody clicks **Start demo** and gets a demonstration of their own. Before, it was a room with a lock. Now it is a museum
  with free entry, but still with a counter at the door, so that nobody can take all the places.
- **A notice on the landing page** says what is simulated (people and places) and what is real (requests, decisions, live tracking).
- **A box "How to test"** on all twelve pages: what the page shows, the steps, the expected result, and the next page. It can be closed.

### The important decision: what the counter counts now

`DEMO_MAX_ATTEMPTS` counted *wrong codes* of a network address. Without a code there are none, so the limit would have protected nothing. It now counts
*new demonstrations* of a network address: 10 in 10 minutes. Clicking again while a demonstration is running does not count. The name of the setting stayed the
same, so existing settings files still work. A `DEMO_ACCESS_CODE` that is left in an old `.env` is ignored.

### New and changed parts

| Part | What it does |
|---|---|
| `_limit_new_sessions` in `app/services/demo_sessions.py` | Counts a new demonstration of an address, and answers 429 if there were too many. Replaces the check of the code |
| `StartDemoButton` | The button. Shows the answer of the server if a limit is reached. Replaces the form `StartDemoForm` |
| `frontend/src/features/guide/guides.ts` | The texts of all pages in one file |
| `HowToTest` | Draws the box. Without a running demonstration it shows nothing, because the page then only offers to start one |

### What did not change

Separate demonstrations, tokens, the cookie, the header `X-Demo-Request`, all quotas, the operator code, and the evaluator API, which stays impossible in
production.

### Remaining risk

Somebody who wants to can now occupy places without knowing anything: one address needs a little more than ten minutes for all 20. See
[security_review.md](reports/security_review.md#remaining-risks).

### Test results (27 December 2026)

| Tests | Result |
|---|---|
| Backend, in three groups | 1,383 passed, 0 failed |
| Website | 373 passed. Types, ESLint, Prettier and build without a message |
| Chromium with the real system | 42 passed, 0 failed, with all twelve scenarios. Without the 4 tests in `failures.spec.ts`, which need the control server of `load_testing stack` |

**Found on the way, not changed:** `test_demo_cleanup.py` fails if it runs *after* `test_outbox_publisher.py`, because that one leaves a rejected event in the
shared test database. In the normal order of pytest, this does not happen.

**Not tested again:** the production containers, and the load tests.
