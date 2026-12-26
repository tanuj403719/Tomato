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
