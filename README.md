# Tomato Live

Backend for order dispatch and real-time delivery tracking in a food delivery
system. It is designed for about 50,000 orders per day in one city, with riders
sending their location every 5 seconds.

**Current state:** customers can place and read orders, signed payment events mark
them as paid, restaurants and assigned riders move them through their lifecycle,
and riders report their location. Orders that are ready travel through a Redis Stream to
a dispatch worker, which offers them to nearby riders. The first rider who accepts gets
the order and delivers it. The customer can follow every step live. The performance
was [measured](reports/performance_report.md) with simulated traffic.

## Technology stack

| Area | Technology |
|---|---|
| Language | Python 3.12 |
| API | FastAPI, served by Uvicorn |
| Database | PostgreSQL 16, SQLAlchemy 2 (async), asyncpg |
| In-memory store | Redis 8, redis-py (async) |
| Configuration | Pydantic Settings |
| Migrations | Alembic |
| Authentication | JWT (PyJWT) |
| Tests | Pytest, HTTPX |
| Tooling | uv, Docker Compose |

## Folder structure

The application is a modular monolith. Business requests will flow through
`Route -> Controller -> Service -> Repository`.

```
.
├── app/
│   ├── main.py          Creates the app, manages startup and shutdown
│   ├── core/            Configuration, logging, tokens and signatures
│   ├── db/              PostgreSQL and Redis connections
│   ├── routes/          URLs and HTTP methods
│   ├── controllers/     Request handling
│   ├── services/        Business logic
│   ├── repositories/    PostgreSQL queries and Redis commands
│   ├── models/          Database tables
│   ├── schemas/         Request and response formats
│   ├── dependencies/    Reusable FastAPI dependencies
│   ├── exceptions/      Custom errors and their HTTP status codes
│   ├── middleware/      Code wrapping every request (empty for now)
│   └── workers/         Programs that run beside the API: publisher and dispatch
├── scripts/             Development tools
├── load_testing/        Simulated traffic for an isolated copy of the system
├── reports/             Measured results
├── tests/
│   ├── unit/            Need no running services
│   └── integration/     Need PostgreSQL and Redis
├── migrations/
│   ├── env.py           Connects Alembic to our settings and models
│   └── versions/        One file per schema change
├── alembic.ini          Alembic settings (contains no password)
├── compose.yaml         PostgreSQL and Redis containers
├── .env.example         Template for local configuration
├── pyproject.toml       Dependencies and tool settings
├── uv.lock              Exact dependency versions
└── work_done.md         Notes on each completed task
```

## Getting started

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Docker](https://docs.docker.com/get-started/get-docker/) with Compose. uv
downloads Python 3.12 if you do not have it.

Run every command from the project root.

### 1. Install dependencies

```bash
uv sync
```

### 2. Create your environment file

```bash
cp .env.example .env
```

Open `.env` and replace every `change-me` value, each with a different one. Use
only letters and digits, because the passwords are inserted into connection URLs.
To generate one:

```bash
openssl rand -hex 32
```

If port 5434 or 6379 is already in use, change `POSTGRES_PORT` or `REDIS_PORT`.

`PAYMENT_WEBHOOK_SECRET` is set to the public hackathon test value. Use a
different, private secret anywhere else.

### 3. Start PostgreSQL and Redis

```bash
docker compose up -d --wait
```

### 4. Create the tables

```bash
uv run alembic upgrade head
```

Run this again whenever you pull new migrations.

### 5. Start the backend

```bash
uv run uvicorn app.main:app --reload --timeout-graceful-shutdown 3
```

`--reload` restarts the server when code changes. Use it only in development.
`--timeout-graceful-shutdown 3` waits at most 3 seconds for open connections when the
server stops. Use it everywhere: a client of [Live tracking](#live-tracking) that has
stopped reading could otherwise delay the stop for a long time. Press Ctrl+C to stop.

### 6. Start the outbox publisher

In a second terminal. The API works without it; see
[Outbox publisher](#outbox-publisher).

```bash
uv run python -m app.workers.outbox_publisher
```

### 7. Start the dispatch worker

In a third terminal. It looks for riders; see [Dispatch worker](#dispatch-worker).

```bash
uv run python -m app.workers.dispatch_worker
```

## Endpoints

The API runs at <http://localhost:8000>. Swagger UI is at
<http://localhost:8000/docs>.

| Endpoint | Purpose | Response |
|---|---|---|
| `GET /` | Welcome message | 200 |
| `GET /health` | Readiness: are PostgreSQL and Redis usable? | 200, or 503 if either is not |
| `GET /health/live` | Liveness: is the application running? | 200, regardless of the databases |
| `POST /api/eval/actors` | Create test actors and tokens | See [Evaluator API](#evaluator-api) |
| `POST /api/orders` | Place an order | See [Orders](#orders) |
| `GET /api/orders/{order_id}` | Read an order | See [Orders](#orders) |
| `GET /api/orders/{order_id}/track` | Follow an order live | See [Live tracking](#live-tracking) |
| `POST /api/orders/{order_id}/status` | Accept, prepare, pick up or deliver an order | See [Orders](#change-the-status-post-apiordersorder_idstatus) |
| `POST /api/riders/{rider_id}/location` | Report a rider's location | See [Rider locations](#rider-locations) |
| `GET /api/riders/{rider_id}/offers` | See the orders a rider can accept | See [Dispatch worker](#see-your-offers-get-apiridersrider_idoffers) |
| `POST /api/riders/{rider_id}/offers/{offer_id}/accept` | Accept an offer | See [Accepting offers](#accepting-offers) |
| `POST /api/payments/webhook` | Receive a signed payment event | See [Payment webhook](#payment-webhook) |

Example `/health` response while Redis is unavailable (HTTP 503):

```json
{
  "status": "unhealthy",
  "dependencies": { "postgres": "up", "redis": "down" }
}
```

## Authentication

Send a token with each order request:

```
Authorization: Bearer TOKEN
```

Tokens are JWTs signed with `JWT_SECRET` (HMAC-SHA256). They contain the actor's
ID (`sub`), `role` (`CUSTOMER`, `RESTAURANT` or `RIDER`), issue time (`iat`) and
expiration time (`exp`), and are valid for `JWT_LIFETIME_SECONDS` (one day by
default). Their content is signed but not encrypted.

- **401:** we do not know who you are. The token is missing, invalid or expired.
- **403:** we know who you are, but this is not allowed.

The payment webhook does not use tokens. It has its own signature.

## Evaluator API

`POST /api/eval/actors` creates test actors with their tokens. It has no
authentication, so it exists only when `EVAL_API_ENABLED=true`. The setting is
`false` when missing, and `true` in `.env.example` for local use.

```json
{
  "riders": 10,
  "restaurants": 5,
  "customers": 20,
  "near": { "lat": 28.61, "lng": 77.03 },
  "rider_capacity": 2
}
```

Response (201), shortened:

```json
{
  "riders": [{ "id": "...", "token": "...", "capacity": 2 }],
  "restaurants": [{ "id": "...", "token": "..." }],
  "customers": [{ "id": "...", "token": "..." }]
}
```

Restaurants are placed within 3 km of `near`. Each count can be 0 to 10,000 and
`rider_capacity` 1 to 3 (3 when omitted). Either all actors are created or none.

## Orders

### Place an order: `POST /api/orders`

Only customers can place orders. The customer is taken from the token, and a
customer ID in the body is ignored.

```
Authorization: Bearer CUSTOMER_TOKEN
Idempotency-Key: any-unique-text
```

```json
{
  "restaurant_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "delivery_address": "221 Sector 3, Dwarka, New Delhi",
  "delivery_location": { "lat": 28.6, "lng": 77.04 },
  "total": 500
}
```

Response:

```json
{
  "id": "a56d1025-fb4e-411f-8b85-3a5962021d80",
  "status": "PLACED",
  "total": 500.0,
  "payment_status": "PENDING",
  "dispatch_status": "NOT_STARTED",
  "customer_id": "6b796ff5-b55f-4608-bcb8-021118598748",
  "restaurant_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "rider_id": null,
  "delivery_address": "221 Sector 3, Dwarka, New Delhi",
  "delivery_location": { "lat": 28.6, "lng": 77.04 },
  "paid_at": null,
  "created_at": "2026-12-24T10:26:10.210296Z",
  "updated_at": "2026-12-24T10:26:10.210296Z"
}
```

| Status | When |
|---|---|
| 201 | A new order was created |
| 200 | This customer already sent the same request with this key. Returns the existing order in its current state |
| 401 | The token is missing, invalid or expired, or its customer does not exist |
| 403 | The caller is not a customer |
| 404 | The restaurant does not exist |
| 409 | This customer already used the key for a different request |
| 422 | A field or the `Idempotency-Key` header is missing or invalid |

Use a new key for each order and the **same** key when retrying it.

### Read an order: `GET /api/orders/{order_id}`

Returns the same format to the order's customer, its restaurant and its assigned
rider. Other actors get 403, and an unknown ID gives 404.

### Try it with curl

With the backend running, paste this into a terminal. `jq` reads values from
JSON; recent macOS versions include it. This saves test data in your development
database.

```bash
API=http://localhost:8000

# 1. Create actors, then keep two customer tokens and a restaurant ID
ACTORS=$(curl -s -X POST $API/api/eval/actors -H "Content-Type: application/json" \
  -d '{"riders": 1, "restaurants": 1, "customers": 2, "near": {"lat": 28.61, "lng": 77.03}, "rider_capacity": 2}')
TOKEN=$(jq -r '.customers[0].token' <<< "$ACTORS")
OTHER_TOKEN=$(jq -r '.customers[1].token' <<< "$ACTORS")
RESTAURANT_ID=$(jq -r '.restaurants[0].id' <<< "$ACTORS")

# Places an order for the given total, always with the key "demo-1"
place_order() {
  curl -s -w '\nHTTP %{http_code}\n' -X POST $API/api/orders \
    -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: demo-1" \
    -H "Content-Type: application/json" \
    -d "{\"restaurant_id\": \"$RESTAURANT_ID\", \"delivery_address\": \"221 Sector 3, Dwarka\", \"delivery_location\": {\"lat\": 28.6, \"lng\": 77.04}, \"total\": $1}"
}

# 2. Create, retry, then reuse the key for another total
place_order 500   # HTTP 201
place_order 500   # HTTP 200 with the same id
place_order 600   # HTTP 409

# 3. Read the order as its customer, then as someone else
ORDER_ID=$(place_order 500 | head -1 | jq -r .id)
curl -s $API/api/orders/$ORDER_ID -H "Authorization: Bearer $TOKEN" | jq
curl -s $API/api/orders/$ORDER_ID -H "Authorization: Bearer $OTHER_TOKEN"   # 403

# 4. Pay for it. No real money is involved
uv run python -m scripts.payment_webhook_demo send $ORDER_ID --event-id "event-$ORDER_ID"
curl -s $API/api/orders/$ORDER_ID -H "Authorization: Bearer $TOKEN" | jq   # SUCCEEDED
```

### Try it in Swagger UI

1. Open <http://localhost:8000/docs> and run `POST /api/eval/actors`.
2. Copy a customer's `token` and a restaurant's `id` from the response.
3. Click **Authorize**, paste the token without the word `Bearer`, and confirm.
4. Run `POST /api/orders` with that `restaurant_id` and any `Idempotency-Key`.
   Expect 201.
5. Run it again unchanged: 200 and the same `id`. Change `total`: 409.
6. Run `GET /api/orders/{order_id}` with the returned `id`.
7. Pay with the script from step 4 above, because the webhook needs a signature
   that Swagger UI cannot calculate. Read the order again: `payment_status` is
   `SUCCEEDED`, while `status` is still `PLACED`.

### Change the status: `POST /api/orders/{order_id}/status`

```json
{ "status": "ACCEPTED" }
```

Returns the order in the same format as above. Each step belongs to one actor:

```mermaid
stateDiagram-v2
    [*] --> PLACED: customer places the order
    PLACED --> ACCEPTED: its restaurant, once paid
    ACCEPTED --> READY: its restaurant
    READY --> PICKED_UP: its assigned rider
    PICKED_UP --> DELIVERED: its assigned rider
    DELIVERED --> [*]
```

| Status | When |
|---|---|
| 200 | The status was changed, or the order already had it |
| 401 | The token is missing, invalid or expired |
| 403 | The caller is not part of this order, or the step belongs to another role. While an order has no rider, this includes every rider |
| 404 | The order does not exist |
| 409 | The step is not possible from the current status, or the order is not paid |
| 422 | The ID or the status is not a known value |

- **Repeating is safe.** Asking for the current status again changes nothing and
  returns 200. The permission is still checked.
- **READY creates one event** in the `outbox_events` table, in the same transaction.
  It works without Redis. The [outbox publisher](#outbox-publisher) sends the event
  later. No rider is searched for yet, so `dispatch_status` stays `NOT_STARTED`.
- **Orders cannot be cancelled yet.** Who may cancel, until when, and what happens
  to the payment is not decided. `CANCELLED` gives 409.

#### Try the statuses

With the backend running, paste this into a terminal. It saves test data in your
development database.

```bash
API=http://localhost:8000

# 1. Create actors and an order
ACTORS=$(curl -s -X POST $API/api/eval/actors -H "Content-Type: application/json" \
  -d '{"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 28.61, "lng": 77.03}, "rider_capacity": 2}')
CUSTOMER=$(jq -r '.customers[0].token' <<< "$ACTORS")
RESTAURANT=$(jq -r '.restaurants[0].token' <<< "$ACTORS")
RESTAURANT_ID=$(jq -r '.restaurants[0].id' <<< "$ACTORS")
RIDER=$(jq -r '.riders[0].token' <<< "$ACTORS")
RIDER_ID=$(jq -r '.riders[0].id' <<< "$ACTORS")
ORDER_ID=$(curl -s -X POST $API/api/orders -H "Authorization: Bearer $CUSTOMER" \
  -H "Idempotency-Key: status-demo" -H "Content-Type: application/json" \
  -d "{\"restaurant_id\": \"$RESTAURANT_ID\", \"delivery_address\": \"221 Sector 3, Dwarka\", \"delivery_location\": {\"lat\": 28.6, \"lng\": 77.04}, \"total\": 500}" | jq -r .id)

# Asks for a status: set_status TOKEN STATUS
set_status() {
  curl -s -w '\nHTTP %{http_code}\n' -X POST $API/api/orders/$ORDER_ID/status \
    -H "Authorization: Bearer $1" -H "Content-Type: application/json" \
    -d "{\"status\": \"$2\"}"
}
# Runs SQL in the development database: sql "QUERY"
sql() {
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<< "$1"
}

# 2. The restaurant's steps
set_status $RESTAURANT ACCEPTED   # HTTP 409: not paid
uv run python -m scripts.payment_webhook_demo send $ORDER_ID --event-id "event-$ORDER_ID"
set_status $CUSTOMER ACCEPTED     # HTTP 403: not the customer's decision
set_status $RESTAURANT READY      # HTTP 409: skips ACCEPTED
set_status $RESTAURANT ACCEPTED   # HTTP 200
set_status $RESTAURANT READY      # HTTP 200, creates the event
set_status $RESTAURANT READY      # HTTP 200, changes nothing
set_status $RIDER PICKED_UP       # HTTP 403: no rider is assigned

# 3. A shortcut that skips dispatch. "Try accepting offers" shows the real way
sql "UPDATE orders SET rider_id = '$RIDER_ID', dispatch_status = 'ASSIGNED', updated_at = now()
     WHERE id = '$ORDER_ID' AND current_status = 'READY'"

# 4. The rider's steps
set_status $RIDER DELIVERED       # HTTP 409: skips PICKED_UP
set_status $RIDER PICKED_UP       # HTTP 200
set_status $RIDER DELIVERED       # HTTP 200, dispatch_status is COMPLETED

# 5. Look at the result: one order, five history entries, one event
sql "SELECT current_status, dispatch_status, payment_status FROM orders WHERE id = '$ORDER_ID'"
sql "SELECT previous_status, new_status, changed_at FROM order_status_history
     WHERE order_id = '$ORDER_ID' ORDER BY changed_at"
sql "SELECT id, event_type, payload FROM outbox_events WHERE order_id = '$ORDER_ID'"

# All events that are still waiting to be sent, oldest first
sql "SELECT id, order_id, event_type, created_at FROM outbox_events
     WHERE published_at IS NULL AND rejected_at IS NULL ORDER BY created_at"
```

In Swagger UI:

1. Run `POST /api/eval/actors`. Keep the customer's and the restaurant's `token`,
   and the restaurant's `id`.
2. **Authorize** as the customer and place an order. Copy its `id`.
3. **Authorize** as the restaurant: click **Logout** first, then paste its token.
4. Run `POST /api/orders/{order_id}/status` with `ACCEPTED`: 409, not paid.
5. Pay in a terminal:
   `uv run python -m scripts.payment_webhook_demo send ORDER_ID --event-id event-ORDER_ID`
6. Send `ACCEPTED`, then `READY`, then `READY` again: 200 each time.
7. For the rider's steps, assign the rider with the SQL from step 3 above, then
   **Authorize** as the rider and send `PICKED_UP` and `DELIVERED`.

## Rider locations

### Report a location: `POST /api/riders/{rider_id}/location`

Riders send this every 5 seconds with their own token. It also makes them online.

```json
{ "lat": 28.61, "lng": 77.03 }
```

Response (200):

```json
{
  "rider_id": "139fb8a9-cced-487b-9d63-1ddf6d5c550f",
  "lat": 28.61,
  "lng": 77.03,
  "recorded_at": "2026-12-24T10:58:54.061000Z"
}
```

| Status | When |
|---|---|
| 200 | The location was stored |
| 401 | The token is missing, invalid or expired |
| 403 | The caller is not a rider, or not this rider |
| 404 | The rider does not exist |
| 422 | The ID or a coordinate is invalid. Redis limits latitude to ±85.05 |
| 503 | Redis is unavailable. Send the location again |

The server's clock decides when an update arrived. A timestamp in the body is
ignored, and the update that arrives last wins.

### How it is stored

| Redis key | Type | Content |
|---|---|---|
| `tomato:riders:geo` | Geospatial index (a sorted set) | Rider ID and position |
| `tomato:riders:last_seen` | Sorted set | Rider ID and time of the last update, in ms |

- **Online:** the last update is at most 60 seconds old. Only Redis decides this.
- **Can take an order:** online, fewer active orders than their capacity, and not
  `BUSY`. PostgreSQL knows orders and capacity.

`riders.availability_status` does not say who is online: it is `OFFLINE` for every
rider and nothing changes it yet.

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `RIDER_INACTIVITY_TIMEOUT_SECONDS` | 60 | Age after which a rider is offline |
| `RIDER_SEARCH_RADIUS_KM` | 3 | Search radius, in a straight line |
| `RIDER_SEARCH_MAX_CANDIDATES` | 1000 | Most riders one search examines |
| `REDIS_KEY_PREFIX` | `tomato` | Start of every key |

### Try it

The search and the cleanup have no endpoint, so a script runs them. With the
backend running, paste this into a terminal:

```bash
API=http://localhost:8000

# 1. Create two riders
ACTORS=$(curl -s -X POST $API/api/eval/actors -H "Content-Type: application/json" \
  -d '{"riders": 2, "restaurants": 0, "customers": 0, "near": {"lat": 28.61, "lng": 77.03}, "rider_capacity": 2}')
RIDER_A=$(jq -r '.riders[0].id' <<< "$ACTORS"); TOKEN_A=$(jq -r '.riders[0].token' <<< "$ACTORS")
RIDER_B=$(jq -r '.riders[1].id' <<< "$ACTORS"); TOKEN_B=$(jq -r '.riders[1].token' <<< "$ACTORS")

# Reports a location: ping_rider RIDER TOKEN LATITUDE
ping_rider() {
  curl -s -w '\nHTTP %{http_code}\n' -X POST $API/api/riders/$1/location \
    -H "Authorization: Bearer $2" -H "Content-Type: application/json" \
    -d "{\"lat\": $3, \"lng\": 77.03}"
}

# 2. Report locations
ping_rider $RIDER_A $TOKEN_A 28.615   # HTTP 200, about 0.56 km away
ping_rider $RIDER_B $TOKEN_B 28.625   # HTTP 200, about 1.67 km away
ping_rider $RIDER_B $TOKEN_A 28.615   # HTTP 403: A cannot move B

# 3. Search around the restaurant: A first, then B
uv run python -m scripts.nearby_riders search 28.61 77.03

# 4. After more than 60 silent seconds, nobody is found
sleep 61; uv run python -m scripts.nearby_riders search 28.61 77.03

# 5. A returns with one update
ping_rider $RIDER_A $TOKEN_A 28.615
uv run python -m scripts.nearby_riders search 28.61 77.03

# 6. Remove riders who are still offline: B
uv run python -m scripts.nearby_riders cleanup
```

The last step is only for trying it out. The dispatch worker does this regularly; see
[Riders who are gone](#riders-who-are-gone).

In Swagger UI: run `POST /api/eval/actors`, copy a rider's `id` and `token`, click
**Authorize**, paste the token, and run `POST /api/riders/{rider_id}/location`.

### Look into Redis

```bash
docker compose exec redis redis-cli TYPE tomato:riders:geo                      # zset
docker compose exec redis redis-cli ZCARD tomato:riders:geo                     # how many riders
docker compose exec redis redis-cli GEOPOS tomato:riders:geo RIDER_ID           # longitude, latitude
docker compose exec redis redis-cli ZRANGE tomato:riders:last_seen 0 -1 WITHSCORES
docker compose exec redis redis-cli TIME                                        # now, in seconds
docker compose exec redis redis-cli GEOSEARCH tomato:riders:geo \
  FROMLONLAT 77.03 28.61 BYRADIUS 3 km ASC WITHDIST                             # includes offline riders
```

### Benchmark

```bash
uv run python -m scripts.benchmark_rider_locations
```

This takes about half a minute and uses a temporary database and its own Redis
keys. Close other programs for steadier numbers. Results are in
[work_done.md](work_done.md#benchmark).

## Outbox publisher

When an order becomes `READY`, the API saves an event in PostgreSQL. The publisher
is a separate program that sends these events to a Redis Stream, where the
[dispatch worker](#dispatch-worker) reads them.

```bash
uv run python -m app.workers.outbox_publisher
```

The API does not start it. Without it, orders still become `READY` and their events
wait. Stop it with Ctrl+C. You can run several at once, for example in several
terminals: they share the work.

```mermaid
flowchart LR
    API[API: order READY] -->|one transaction| DB[(outbox_events)]
    DB -->|1. claim, commit| P[Publisher]
    P -->|2. XADD| R[(tomato:dispatch:stream)]
    P -->|3. record the result| DB
    R --> D[Dispatch worker]
```

### Message format

Every value is text. Read a message back with `DispatchMessage.model_validate(fields)`.

| Field | Example |
|---|---|
| `event_id` | ID of the outbox row. **The same in every copy of a message** |
| `event_type` | `ORDER_READY_FOR_DISPATCH` |
| `order_id`, `restaurant_id` | UUIDs |
| `created_at` | `2026-12-25T10:30:00.123456Z`, when the order became READY |
| `schema_version` | `1` |

Redis also gives each entry an ID such as `1766600000000-0`. It differs between
copies, so it cannot be used to recognise a repeated event.

**An event can arrive twice, and the order of messages is not guaranteed.** The
dispatch worker recognises repeated events in PostgreSQL.

### Settings

| Variable | Default | Higher value | Lower value |
|---|---|---|---|
| `OUTBOX_POLL_INTERVAL_SECONDS` | 0.2 | Riders are searched for later: by half of it on average | More queries: each idle publisher runs one per interval |
| `OUTBOX_BATCH_SIZE` | 20 | Fewer queries in a rush, a little more memory, more events wait after a crash | More, smaller claims |
| `OUTBOX_RETRY_BASE_SECONDS` | 1 | Slower return after short problems | More attempts during an outage |
| `OUTBOX_RETRY_MAX_SECONDS` | 60 | Slower return after long outages | More attempts during an outage |
| `OUTBOX_CLAIM_LEASE_SECONDS` | 30 | Events of a crashed publisher wait longer | Less time for a batch |
| `OUTBOX_OPERATION_TIMEOUT_SECONDS` | 5 | A frozen server is noticed later | Slow answers count as failures, which causes more duplicates |
| `DISPATCH_STREAM_NAME` | `dispatch:stream` | | |

The lease must be at least three times the operation timeout, for claiming, sending
and recording. Otherwise the program refuses to start.

### Try the publisher

You need three terminals in the project folder. This saves test data in your
development database.

**Terminal 1: the servers**

```bash
docker compose up -d --wait                # starts PostgreSQL and Redis
uv run alembic upgrade head                # creates missing columns
uv run uvicorn app.main:app --reload       # starts the API; skip it if it runs already
```

**Terminal 2: create a READY order and look at its event**

```bash
API=http://localhost:8000

# Runs SQL in the development database: sql "QUERY"
sql() {
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<< "$1"
}
# Runs a Redis command: redis COMMAND ARGUMENTS
redis() { docker compose exec -T redis redis-cli "$@" < /dev/null; }

# Creates a customer and a restaurant, places and pays for an order, and makes it READY
ready_order() {
  ACTORS=$(curl -s -X POST $API/api/eval/actors -H "Content-Type: application/json" \
    -d '{"riders": 0, "restaurants": 1, "customers": 1, "near": {"lat": 28.61, "lng": 77.03}}')
  RESTAURANT=$(jq -r '.restaurants[0].token' <<< "$ACTORS")
  ORDER_ID=$(curl -s -X POST $API/api/orders -H "Idempotency-Key: publisher-demo" \
    -H "Authorization: Bearer $(jq -r '.customers[0].token' <<< "$ACTORS")" \
    -H "Content-Type: application/json" \
    -d "{\"restaurant_id\": \"$(jq -r '.restaurants[0].id' <<< "$ACTORS")\", \"delivery_address\": \"221 Sector 3, Dwarka\", \"delivery_location\": {\"lat\": 28.6, \"lng\": 77.04}, \"total\": 500}" | jq -r .id)
  uv run python -m scripts.payment_webhook_demo send $ORDER_ID --event-id "event-$ORDER_ID"
  for STATUS in ACCEPTED READY; do
    curl -s -X POST $API/api/orders/$ORDER_ID/status -H "Authorization: Bearer $RESTAURANT" \
      -H "Content-Type: application/json" -d "{\"status\": \"$STATUS\"}" | jq -c '{id, status, dispatch_status}'
  done
}

ready_order
# 200 {"status":"processed"}, then ACCEPTED, then READY with dispatch_status NOT_STARTED

sql "SELECT id, order_id, published_at, attempt_count FROM outbox_events
     WHERE published_at IS NULL AND rejected_at IS NULL"
# One row per waiting event. published_at is empty
```

**Terminal 3: start the publisher**

```bash
uv run python -m app.workers.outbox_publisher
# "Publisher started", then "Event published" for each waiting event
```

**Terminal 2: check the result**

```bash
redis XLEN tomato:dispatch:stream          # number of messages
redis XRANGE tomato:dispatch:stream - +    # all messages: entry ID, then field and value
redis XREVRANGE tomato:dispatch:stream + - COUNT 1   # only the newest

sql "SELECT id, published_at, attempt_count, last_error FROM outbox_events WHERE order_id = '$ORDER_ID'"
# published_at is set, attempt_count is 1. The id equals event_id in the message
sql "SELECT current_status, dispatch_status FROM orders WHERE id = '$ORDER_ID'"
# Still READY and NOT_STARTED, unless the dispatch worker is running as well
```

**Stop and restart.** Press Ctrl+C in terminal 3: `Publisher stopped`. Run
`ready_order` in terminal 2: it works without the publisher. Start the publisher
again: it sends exactly the new event.

**A Redis outage, without stopping Redis.** Stop the publisher with Ctrl+C. Then start
one in terminal 3 that looks for Redis at a port where nothing runs:

```bash
REDIS_URL=redis://localhost:6399/0 uv run python -m app.workers.outbox_publisher
```

Run `ready_order` in terminal 2. The order becomes READY, and terminal 3 shows
`Publishing failed, retry scheduled` with growing delays. Look at the event:

```bash
sql "SELECT published_at, attempt_count, last_error, available_at - now() AS next_attempt_in
     FROM outbox_events WHERE order_id = '$ORDER_ID'"
# published_at is empty, attempt_count grows, last_error is ConnectionError
```

Press Ctrl+C and start the publisher normally. It sends the event when its retry time
has come, at most `OUTBOX_RETRY_MAX_SECONDS` later. Nothing was lost.

**A crash.** Read `pid` in the line `Publisher started` and run `kill -9 PID`. The
process ends at once, without `Publisher stopped`. Events it had claimed become
available after at most 30 seconds, and any other publisher continues with them.

### Events that need a person

An event with missing or contradictory data is never sent and never deleted. It is
logged as `Event rejected` and keeps its reason:

```sql
SELECT id, order_id, event_type, payload, last_error FROM outbox_events WHERE rejected_at IS NOT NULL;
-- After repairing the cause:
UPDATE outbox_events SET rejected_at = NULL, available_at = now() WHERE id = 'EVENT_ID';
```

Published events stay in PostgreSQL. If Redis lost its data, one can be sent again.
Consumers recognise it by its `event_id`:

```sql
UPDATE outbox_events SET published_at = NULL, available_at = now() WHERE id = 'EVENT_ID';
```

## Dispatch worker

This separate program reads the `READY` events from the Redis Stream, looks for riders
near the restaurant and offers them the order.

```bash
uv run python -m app.workers.dispatch_worker
```

The API does not start it. You can run several at once: they share the work. Stop it
with Ctrl+C.

**An offer is a question, not an assignment.** `orders.rider_id` stays empty, the order
stays `READY`, and the offer does not use a rider's capacity. Offers that nobody accepts
expire, and the search goes on until a rider [accepts](#accepting-offers).

```mermaid
flowchart LR
    R[(Redis Stream)] -->|1. XREADGROUP| C[Loop 1: messages]
    C -->|2. create job, commit| DB[(dispatch_jobs)]
    C -->|3. XACK| R
    DB -->|due jobs| S[Loop 2: jobs]
    S -->|nearby riders| G[(Redis GEO)]
    S -->|offers, next due time| O[(rider_offers)]
    C -.->|wakes| S
    DB -->|published, but no job| X[Loop 3: repair]
    X -->|create the missing job| DB
    K[Loop 4: cleanup] -->|delete old positions| G
```

`dispatch_status` shows the progress:

| Status | Meaning |
|---|---|
| `NOT_STARTED` | The worker has not received the order yet |
| `SEARCHING` | A job exists. It is looking for riders, or waiting to look again |
| `OFFER_PENDING` | At least one rider can still accept |
| `ASSIGNED` | A rider accepted. The search is over |
| `COMPLETED` | The order was delivered |

### Who is asked

- Riders within `RIDER_SEARCH_RADIUS_KM` of the **restaurant** who are online, not
  `BUSY` and have room for another order, nearest first.
- **Sequential** (`DISPATCH_OFFER_BATCH_SIZE=1`): one rider at a time. Fair and calm,
  but slow if riders do not answer.
- **Parallel** (for example `3`): up to three riders at once, all with the same deadline.
  Faster, but some riders are asked for nothing.
- After 30 seconds, unanswered offers become `EXPIRED` and stay in the table. The next
  round goes to riders who were not asked yet, even if they are farther away. If they do
  not fill the round, earlier riders are asked again, at least 30 seconds after their
  last offer ended.
- If nobody is found, the worker searches again about every 5 seconds, without end.

### See your offers: `GET /api/riders/{rider_id}/offers`

A rider sees their own offers with their own token:

```json
[
  {
    "offer_id": "0b0c4b5e-3c5e-4b55-93a5-6f0c1b8f7a11",
    "order_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "offered_at": "2026-12-25T10:30:00.456000Z",
    "expires_at": "2026-12-25T10:30:30.456000Z",
    "restaurant": {
      "name": "Test Kitchen",
      "address": "1 Test Street",
      "location": { "lat": 28.61, "lng": 77.03 }
    }
  }
]
```

| Status | When |
|---|---|
| 200 | The list, which may be empty. Expired offers and assigned orders are left out |
| 401 | The token is missing, invalid or expired |
| 403 | The caller is not a rider, or not this rider |
| 422 | The ID is not a UUID |

Reading changes nothing. The customer's address is left out on purpose: a rider does not
need it before the order is theirs.

### Settings

| Variable | Default | Meaning, and what to consider |
|---|---|---|
| `DISPATCH_CONSUMER_GROUP` | `dispatch-workers` | Name of the consumer group. A new name makes the worker read every message again; known orders are recognised |
| `DISPATCH_STREAM_READ_COUNT` | 10 | Most messages taken at once |
| `DISPATCH_STREAM_BLOCK_MS` | 2000 | How long Redis waits for a new message. Longer means fewer commands but slower stopping. Must be shorter than `REDIS_TIMEOUT_SECONDS` |
| `DISPATCH_PENDING_IDLE_TIMEOUT_SECONDS` | 30 | Unconfirmed messages are taken over after this time. At least 3 times the operation timeout |
| `DISPATCH_OFFER_BATCH_SIZE` | 1 | Riders per round: 1 is sequential, 3 is parallel |
| `DISPATCH_OFFER_TTL_SECONDS` | 30 | How long a rider can accept |
| `DISPATCH_NO_RIDER_RETRY_SECONDS` | 5 | Pause after a search that found nobody |
| `DISPATCH_RIDER_COOLDOWN_SECONDS` | 30 | Pause before the same rider is asked about the same order again |
| `DISPATCH_SCHEDULER_POLL_INTERVAL_SECONDS` | 0.5 | How often PostgreSQL is asked for due jobs. A job that the same worker has just created is handled at once |
| `DISPATCH_JOB_BATCH_SIZE` | 10 | Most jobs claimed at once |
| `DISPATCH_CLAIM_LEASE_SECONDS` | 30 | Jobs of a crashed worker wait this long. At least 4 times the operation timeout |
| `DISPATCH_OPERATION_TIMEOUT_SECONDS` | 5 | Limit for one transaction, search or Redis command |
| `DISPATCH_RETRY_BASE_SECONDS`, `DISPATCH_RETRY_MAX_SECONDS` | 1, 30 | Growing pause after technical failures |
| `DISPATCH_RECONCILE_INTERVAL_SECONDS` | 30 | How often lost messages are looked for |
| `DISPATCH_RECONCILE_GRACE_SECONDS` | 60 | An event without a result counts as lost after this time. Must be longer than the pending idle timeout |
| `DISPATCH_RECONCILE_BATCH_SIZE` | 50 | Most orders repaired per round. If there are more, the next round follows at once |
| `RIDER_CLEANUP_INTERVAL_SECONDS` | 60 | How often the positions of absent riders are deleted |
| `RIDER_CLEANUP_AFTER_SECONDS` | 600 | Silence after which a position is deleted. Not less than `RIDER_INACTIVITY_TIMEOUT_SECONDS` |

The program refuses to start if the values do not fit together. To try a value once,
write it before the command: `DISPATCH_OFFER_BATCH_SIZE=3 uv run python -m ...`

### Try the dispatch worker

You need four terminals in the project folder. **As soon as the worker starts, it
handles every message that is already in your stream**, for example from trying the
publisher. That is intended: these orders get a job and offers. Nothing is deleted.

**Terminal 1: the servers**

```bash
docker compose up -d --wait                # starts PostgreSQL and Redis
uv run alembic upgrade head                # creates missing tables
uv run uvicorn app.main:app --reload       # starts the API; skip it if it runs already
```

**Terminal 2: the publisher**

```bash
uv run python -m app.workers.outbox_publisher
```

**Terminal 4: prepare an order and riders**

```bash
API=http://localhost:8000

# Runs SQL in the development database: sql "QUERY"
sql() {
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<< "$1"
}
# The same, but prints only the value
value() {
  docker compose exec -T postgres sh -c 'psql -At -F " " -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<< "$1"
}
# Runs a Redis command: redis COMMAND ARGUMENTS
redis() { docker compose exec -T redis redis-cli "$@" < /dev/null; }

# Creates a customer and a restaurant, places and pays for an order, and makes it READY
ready_order() {
  ACTORS=$(curl -s -X POST $API/api/eval/actors -H "Content-Type: application/json" \
    -d '{"riders": 0, "restaurants": 1, "customers": 1, "near": {"lat": 28.61, "lng": 77.03}}')
  RESTAURANT=$(jq -r '.restaurants[0].token' <<< "$ACTORS")
  ORDER_ID=$(curl -s -X POST $API/api/orders -H "Idempotency-Key: dispatch-demo" \
    -H "Authorization: Bearer $(jq -r '.customers[0].token' <<< "$ACTORS")" \
    -H "Content-Type: application/json" \
    -d "{\"restaurant_id\": \"$(jq -r '.restaurants[0].id' <<< "$ACTORS")\", \"delivery_address\": \"221 Sector 3, Dwarka\", \"delivery_location\": {\"lat\": 28.6, \"lng\": 77.04}, \"total\": 500}" | jq -r .id)
  uv run python -m scripts.payment_webhook_demo send $ORDER_ID --event-id "event-$ORDER_ID"
  for STATUS in ACCEPTED READY; do
    curl -s -X POST $API/api/orders/$ORDER_ID/status -H "Authorization: Bearer $RESTAURANT" \
      -H "Content-Type: application/json" -d "{\"status\": \"$STATUS\"}" | jq -c '{id, status, dispatch_status}'
  done
}

# Reads a value of rider 0 to 3: rider NUMBER id, or rider NUMBER token
rider() { jq -r ".riders[$1].$2" <<< "$RIDERS"; }

# Every 10 seconds, all four riders report a position near the restaurant of $ORDER_ID.
# Rider 0 is the nearest (about 0.2 km), rider 3 the farthest (about 0.9 km)
keep_pinging() {
  read -r LAT LNG <<< "$(value "SELECT r.latitude, r.longitude FROM orders o
    JOIN restaurants r ON r.id = o.restaurant_id WHERE o.id = '$ORDER_ID'")"
  while true; do
    for N in 0 1 2 3; do
      curl -s -o /dev/null -X POST $API/api/riders/$(rider $N id)/location \
        -H "Authorization: Bearer $(rider $N token)" -H "Content-Type: application/json" \
        -d "{\"lat\": $(jq -n "$LAT + 0.002 * ($N + 1)"), \"lng\": $LNG}"
    done
    sleep 10
  done
}

# Shows what each rider can accept now
offers() {
  for N in 0 1 2 3; do
    echo "Rider $N: $(curl -s $API/api/riders/$(rider $N id)/offers \
      -H "Authorization: Bearer $(rider $N token)" | jq -c 'map({offer_id, order_id, expires_at})')"
  done
}

# 1. Use an order whose message is already in the stream
ORDER_ID=$(value "SELECT o.id FROM orders o JOIN outbox_events e ON e.order_id = o.id
  WHERE o.current_status = 'READY' AND o.dispatch_status = 'NOT_STARTED'
    AND e.published_at IS NOT NULL ORDER BY e.created_at LIMIT 1")
echo "Order: $ORDER_ID"
# Only if no ID was printed: create an order. The publisher sends its message
[ -n "$ORDER_ID" ] || ready_order

# 2. Create four riders and keep them online in the background
RIDERS=$(curl -s -X POST $API/api/eval/actors -H "Content-Type: application/json" \
  -d '{"riders": 4, "restaurants": 0, "customers": 0, "near": {"lat": 28.61, "lng": 77.03}, "rider_capacity": 2}')
keep_pinging & PINGS=$!
```

The pings must go on: a rider who is silent for more than 60 seconds is offline and is
not asked.

**Terminal 3: start the dispatch worker**

```bash
uv run python -m app.workers.dispatch_worker
# Dispatch worker started, Consumer group ready, Messages received, Dispatch job created,
# Message acknowledged, Nearby search completed, Rider offers created
```

**Terminal 4: look at the result**

```bash
offers
# Rider 0 has one offer, the others have []

sql "SELECT status, rider_id, offered_at, expires_at FROM rider_offers
     WHERE order_id = '$ORDER_ID' ORDER BY offered_at"
# One PENDING offer that lasts 30 seconds
sql "SELECT current_status, dispatch_status, rider_id FROM orders WHERE id = '$ORDER_ID'"
# READY, OFFER_PENDING, and no rider
sql "SELECT offer_round, failure_count, available_at, claim_token, finished_at
     FROM dispatch_jobs WHERE order_id = '$ORDER_ID'"
# Round 1. available_at equals expires_at of the offer: nothing happens before

redis XINFO GROUPS tomato:dispatch:stream          # pending 0, lag 0: everything is handled
redis XINFO CONSUMERS tomato:dispatch:stream dispatch-workers       # one name per started worker
redis XPENDING tomato:dispatch:stream dispatch-workers              # 0: no unconfirmed message
```

**In Swagger UI** (<http://localhost:8000/docs>): run `rider 0 id; rider 0 token`, click
**Authorize**, paste the token, and run `GET /api/riders/{rider_id}/offers` with the ID.
With the ID of another rider, the answer is 403.

**Watch an offer expire.** Wait until 30 seconds have passed. Terminal 3 shows
`Rider offer expired` and `Rider offers created` with `round=2`:

```bash
offers        # now rider 1 has the offer, and rider 0 has []
sql "SELECT status, rider_id, offered_at, expires_at FROM rider_offers
     WHERE order_id = '$ORDER_ID' ORDER BY offered_at"
# The first offer is EXPIRED but still there, the second is PENDING
```

After riders 2 and 3, it is the turn of rider 0 again.

**Parallel offers.** Press Ctrl+C in terminal 3: `Dispatch worker stopped`. Then start it
with another value:

```bash
DISPATCH_OFFER_BATCH_SIZE=3 uv run python -m app.workers.dispatch_worker
```

In terminal 4, create a new order. The riders must move to its restaurant:

```bash
kill $PINGS
ready_order
keep_pinging & PINGS=$!
sleep 8; offers
# Riders 0, 1 and 2 have an offer for the new order, all with the same expires_at
```

The first order continues as well, so a rider can have offers for both. If the worker was
faster than the first pings, it logs `No rider found, retry scheduled` and asks the riders
about 5 seconds later.

**Restart during an offer.** Stop and start the worker while an offer is pending. Its
`expires_at` does not change, because the deadline is in PostgreSQL.

**No riders.** Run `kill $PINGS` and wait for more than 60 seconds. Once the last offers
have expired, terminal 3 shows `No rider found, retry scheduled` every 5 seconds. Run
`keep_pinging & PINGS=$!` and the riders are asked again.

**Finish.** Run `kill $PINGS` in terminal 4 and press Ctrl+C in terminals 2 and 3. Orders
that nobody accepted stay `READY`, and the search goes on when a worker runs again.

### Messages and orders that need a person

Messages that can never be handled are confirmed, so they do not block others, and recorded:

```sql
SELECT stream, entry_id, event_id, reason, rejected_at FROM rejected_messages;
```

**Lost messages are repaired automatically.** If Redis loses a message after the publisher
has sent it, PostgreSQL still knows the order, its event, and that no job exists. Every 30
seconds the dispatch worker looks for such orders and creates the missing job itself. This
is logged as `Lost dispatch message repaired`. Should the message arrive after all, it is
recognised as a repetition.

An order is repaired only if it is `READY`, paid, without a rider and without a job, and if
its event was published more than 60 seconds ago. Everything is checked again while the order
is locked, so several workers can do this at the same time.

**A person is needed** if the log says `Ready order has no usable event, needs a person`. The
event is missing or was rejected, which must never happen. Nothing is invented in this case.
This finds these orders:

```sql
SELECT o.id, o.updated_at, e.rejected_at, e.last_error
FROM orders o LEFT JOIN outbox_events e ON e.order_id = o.id
WHERE o.current_status = 'READY' AND o.dispatch_status = 'NOT_STARTED'
  AND (e.id IS NULL OR e.rejected_at IS NOT NULL);
```

### Riders who are gone

A rider is **offline** 60 seconds after the last location. Every search and every acceptance
checks this itself. The position stays in Redis for 10 minutes, so that a customer still sees
where the rider was last. After that, the worker **deletes** it to keep the index small. The
rider returns with the next location. Orders and assignments are never touched.

## Accepting offers

`POST /api/riders/{rider_id}/offers/{offer_id}/accept`, with the token of the rider and
without a body:

```json
{
  "offer_id": "0b0c4b5e-3c5e-4b55-93a5-6f0c1b8f7a11",
  "order_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "rider_id": "139fb8a9-cced-487b-9d63-1ddf6d5c550f",
  "status": "ACCEPTED"
}
```

**The first valid acceptance wins.** Everything changes together, or nothing does: the
offer becomes `ACCEPTED`, all other pending offers for the order `CANCELLED`, the order gets
its rider and `dispatch_status` `ASSIGNED`, and the dispatch job is finished. `status` of
the order stays `READY` until the rider has collected the food.

| Status | When |
|---|---|
| 200 | The order is yours, or it was already yours through this offer |
| 401 | The token is missing, invalid or expired |
| 403 | The caller is not a rider or not this rider, or the offer was made to another rider |
| 404 | The offer does not exist |
| 409 | `detail` says why: the offer has expired or was cancelled, the order was assigned to a rider, is not paid or needs no rider, or you are offline, busy or have no free place |
| 422 | An ID is not a UUID |
| 503 | No decision was possible, for example because Redis is down. Send the same request again |

- **Repeating is safe.** If the answer was lost, send the same request again. It returns 200
  and changes nothing, even if the rider is offline or full by now, or the order was picked
  up or delivered.
- **A 503 does not prove that nothing happened.** The connection may have been lost just
  after PostgreSQL saved the assignment. Repeating the request gives the real answer.
- **A refusal has no side effects.** Other riders can still accept.

### How two riders cannot both win

A **transaction** is a group of changes that is saved completely or not at all. A **row
lock** (`SELECT ... FOR UPDATE`) lets one transaction work on a row while the others wait.
Every acceptance locks, always in this sequence:

```mermaid
flowchart LR
    A[1. order] --> B[2. dispatch job] --> C[3. offers] --> D[4. rider] --> E[check everything] --> F[save and commit]
```

- **The order lock** decides between riders who want the same order. The second one waits,
  then sees that the order has a rider, and gets 409.
- **The rider lock** decides between orders that the same rider wants. Two different orders
  have two different order locks, so without this lock both requests could count "2 of 3"
  and both add one. The active orders are counted after the lock was obtained.
- **The fixed sequence** avoids deadlocks, in which two transactions wait for each other
  forever. The dispatch worker uses the same sequence. If a deadlock happens nevertheless,
  PostgreSQL ends one transaction, and the request tries again, at most 3 times in total.
- **The clock is read after the last lock.** Waiting does not extend an offer.

Redis is asked before the transaction, so no row is locked while we wait for the network. A
rider counts as online until 60 seconds after the location that Redis reported. If the locks
take longer than that, Redis is asked again. PostgreSQL and Redis cannot be checked in one
atomic step: a rider may lose their connection just after accepting.

`OFFER_ACCEPTANCE_TIMEOUT_SECONDS` (default 5, at most 30) limits the whole request.

### Try accepting offers

You need four terminals in the project folder. Terminals 1 and 2:

```bash
docker compose up -d --wait && uv run alembic upgrade head
uv run uvicorn app.main:app --reload            # terminal 1; skip it if it runs already
```

```bash
uv run python -m app.workers.outbox_publisher   # terminal 2
```

Terminal 3: stop a dispatch worker that is already running with Ctrl+C. Otherwise it would
make some of the offers, one rider at a time. Then start it with three riders per round:

```bash
DISPATCH_OFFER_BATCH_SIZE=3 uv run python -m app.workers.dispatch_worker
```

The worker also handles older messages and orders that are waiting. The demonstration takes
place far away from them, so its riders get only their own offers.

**Everything at once.** In terminal 4:

```bash
uv run python -m scripts.acceptance_demo run
```

It creates three riders with one place each, keeps them online, creates and pays for the
orders, and sends the competing requests at the same moment. It takes a few seconds:

```
1. Three riders accept the same order at the same moment
  rider 0: HTTP 409  detail=Order was already assigned to a rider
  rider 1: HTTP 200  status=ACCEPTED  rider_id=139fb8a9-cced-487b-9d63-1ddf6d5c550f
  rider 2: HTTP 409  detail=Order was already assigned to a rider
2. The winner sends the same request again
  rider 1: HTTP 200  status=ACCEPTED  rider_id=139fb8a9-cced-487b-9d63-1ddf6d5c550f
3. The winner collects and delivers the food
  order    : HTTP 200  status=READY  dispatch_status=ASSIGNED  rider_id=139fb8a9-...
  PICKED_UP: HTTP 200  status=PICKED_UP  dispatch_status=ASSIGNED  rider_id=139fb8a9-...
  DELIVERED: HTTP 200  status=DELIVERED  dispatch_status=COMPLETED  rider_id=139fb8a9-...
4. The place is free again. The same rider, who can carry one order,
   accepts two orders at the same moment
  rider 1, order A: HTTP 200  status=ACCEPTED  rider_id=139fb8a9-...
  rider 1, order B: HTTP 409  detail=You already have the maximum number of active orders
5. Another rider accepts the remaining order, and both are delivered
  rider 2: HTTP 200  status=ACCEPTED  rider_id=...
```

Which rider wins changes from run to run. Terminal 1 shows `Rider assigned`, `Competing
offers closed`, `Dispatch job finished`, `Acceptance rejected` and `Acceptance repeated`.

**By hand, in Swagger UI.** In terminal 4:

```bash
uv run python -m scripts.acceptance_demo prepare
```

It prints the ID and token of three riders, keeps them online, and shows each new offer. The
tokens belong to test riders; do not share them anyway. An offer lasts 30 seconds, so
prepare the first two steps before you use one:

1. Open <http://localhost:8000/docs>, click **Authorize** and paste the token of rider 0.
2. Open `POST /api/riders/{rider_id}/offers/{offer_id}/accept`, click **Try it out** and
   paste the `rider_id` of rider 0.
3. Copy the newest `offer_id` of rider 0 from terminal 4 and click **Execute**: 200 with
   `ACCEPTED`. `GET /api/riders/{rider_id}/offers` shows the same `offer_id`. If the offer
   has expired (409), wait: about 30 seconds later the riders are asked again.
4. Click **Execute** again: the same 200.
5. **Authorize** as rider 1 (**Logout** first) and accept with the IDs of rider 1: 409,
   `Order was already assigned to a rider`.
6. **Authorize** as rider 0 again and run `POST /api/orders/{order_id}/status` with
   `PICKED_UP`, then with `DELIVERED`: 200 each time.

Press Ctrl+C in terminal 4 at the end.

**Look into PostgreSQL.** Both commands print `ORDER_ID=...`. Paste that line, then:

```bash
# Runs SQL in the development database: sql "QUERY"
sql() {
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<< "$1"
}
sql "SELECT status, rider_id, offered_at, expires_at, responded_at FROM rider_offers
     WHERE order_id = '$ORDER_ID' ORDER BY offered_at, status"
# In the last round one ACCEPTED offer with a response time; the others are CANCELLED
sql "SELECT current_status, dispatch_status, rider_id FROM orders WHERE id = '$ORDER_ID'"
# READY and ASSIGNED after accepting; DELIVERED and COMPLETED at the end
sql "SELECT finished_at, claim_token, offer_round FROM dispatch_jobs WHERE order_id = '$ORDER_ID'"
# finished_at is set, claim_token is empty
sql "SELECT r.id, r.capacity, count(o.id) AS active_orders FROM riders r
     LEFT JOIN orders o ON o.rider_id = r.id AND o.current_status IN ('READY', 'PICKED_UP')
     WHERE r.id = (SELECT rider_id FROM orders WHERE id = '$ORDER_ID') GROUP BY r.id"
# active_orders is 0 again after the delivery
```

**Finish.** Press Ctrl+C in terminals 2 and 3.

## Live tracking

`GET /api/orders/{order_id}/track`, with the token of the customer who placed the order. The
server keeps the connection open and sends an event whenever something changes, until the
delivery (**Server-Sent Events**, SSE).

```
event: snapshot
data: {"order_id":"5be9...","status":"READY","payment_status":"SUCCEEDED",
       "dispatch_status":"ASSIGNED","rider_id":"534c...",
       "rider_location":{"lat":27.2628,"lng":75.9576,"recorded_at":"2026-12-25T10:48:49.311Z"},
       "rider_online":true,"updated_at":"2026-12-25T10:48:49.173Z"}

: heartbeat

```

(The data is really a single line.) An empty line ends each event. Lines that begin with `:`
are comments, which clients ignore.

| Event | Meaning | Afterwards |
|---|---|---|
| `snapshot` | The current state. Always the first event | |
| `tracking_update` | The new state, always complete | |
| `tracking_unavailable` | A temporary problem. The last state may be outdated | The stream continues by itself |
| `completed` | The final state: `DELIVERED` or `CANCELLED` | The server closes the stream |
| `closed` | `reason` is `token_expired` or `server_shutdown` | The server closes the stream. Connect again, with a new token if it has expired |

| Field | Meaning |
|---|---|
| `rider_id` | null until a rider has accepted |
| `rider_location` | Last known position and its time. null without a rider, before the first position, after the delivery, and while Redis is down |
| `rider_online` | false if the last position is older than 60 seconds; then the position is old. null if there is nothing to know, or if it is unknown |
| `updated_at` | Last change of the order. Positions do not change it |

Refusals are ordinary JSON responses, sent before a stream begins:

| Status | When |
|---|---|
| 401 | The token is missing, invalid or expired |
| 403 | The caller is not the customer of this order. This includes its restaurant and its rider |
| 404 | The order does not exist |
| 422 | The ID is not a UUID |
| 503 | The state cannot be read, the process has too many streams, or it is stopping |

**For developers of clients**

- Replace the whole state with every event. States that were overtaken by newer ones may be
  left out.
- After a lost connection, connect again and begin with the new `snapshot`. Missed events are
  not repeated, so there are no event IDs, and `Last-Event-ID` has no effect. Wait a little
  longer after each failed attempt.
- If nothing arrives for about 45 seconds, not even a heartbeat, connect again.
- The browser's own `EventSource` cannot send an `Authorization` header. Use `fetch` and read
  `response.body`, or a library that does so. Tokens in the URL are not supported: URLs end up
  in logs and in the browser history.

### How it works

```mermaid
flowchart LR
    L[Rider location] -->|save, then publish| R[(Redis Pub/Sub)]
    O[Order change] -->|commit, then publish| R
    R -->|"look again"| G[Gateway: one per API process]
    G -->|one query for many orders| P[(PostgreSQL)]
    G -->|all positions at once| GEO[(Redis GEO)]
    G --> A[Customer A]
    G --> B[Customer B]
```

- **Notifications contain no data.** They say only which order or rider has changed. The
  gateway then reads the truth from PostgreSQL and Redis.
- **A lost notification does no harm.** Every order that someone follows is also read again
  every 5 seconds. This is also how a rider who goes offline is noticed.
- **Streams use no database connections while they wait.** The gateway borrows one connection
  for a moment, for all customers together, at most ten times per second. After a quiet
  moment, it reads at once.
- **A slow customer holds nobody up.** Only the newest state waits for them.

### Settings

| Setting | Default | Effect |
|---|---|---|
| `TRACKING_HEARTBEAT_SECONDS` | 15 | Longest silence in a stream. Must be shorter than the time limit of every proxy. Needs no database |
| `TRACKING_REFRESH_INTERVAL_SECONDS` | 5 | How long a lost notification can stay unnoticed. Half of it means twice the regular queries |
| `TRACKING_OPERATION_TIMEOUT_SECONDS` | 5 | Limit for reading states, and for a client that does not read |
| `TRACKING_NOTIFY_TIMEOUT_SECONDS` | 0.5 | Longest delay of a status change if Redis does not answer |
| `TRACKING_MAX_STREAMS` | 2000 | Limit per API process. More streams need more memory and more file handles |

### Try live tracking

**Terminal 1** starts the databases, updates the tables and runs the API:

```bash
docker compose up -d --wait && uv run alembic upgrade head
uv run uvicorn app.main:app --reload --timeout-graceful-shutdown 3   # skip it if it runs already
```

**Terminal 2** runs the publisher, which sends orders that are ready to Redis:

```bash
uv run python -m app.workers.outbox_publisher
```

**Terminal 3** runs the dispatch worker, which offers them to riders:

```bash
uv run python -m app.workers.dispatch_worker
```

Both also handle older orders that are waiting in your development database.

**Terminal 5** plays the restaurant, the rider and the payment provider. It creates new actors
and an order, and then waits:

```bash
uv run python -m scripts.tracking_demo prepare
```

It prints a `curl` command with the token of the customer. Copy it into **terminal 4**:

```bash
curl -N -H "Authorization: Bearer TOKEN" http://localhost:8000/api/orders/ORDER_ID/track
```

`-N` makes `curl` show each event at once, and `-H` sends the token. The `snapshot` appears
with `PLACED`. Now press Enter in terminal 5 and watch terminal 4:

1. the payment, then `ACCEPTED`, `READY` and `OFFER_PENDING`
2. `ASSIGNED`, together with `rider_id` and the first position
3. several positions, `PICKED_UP`, and more positions
4. `completed` with `DELIVERED` and without a position. Then `curl` ends by itself

More things to try while a stream is open:

- Copy the `curl` command into another terminal: both show the same events.
- Wait 15 seconds without pressing Enter: `: heartbeat` appears.
- Save any Python file in `app/`: `closed` with `server_shutdown`, because the server restarts.
- Change a few characters of the token: `{"detail":"Invalid token"}`, and no stream.

`uv run python -m scripts.tracking_demo run` shows the same in a single terminal.

**Why not Swagger UI?** It shows a response only when it is complete. A stream is complete
after the delivery, so until then you would see nothing.

**Finish.** Press Ctrl+C in terminals 2 and 3, and in terminal 1 if you started the API there.
The databases can keep running. `docker compose stop` stops them and keeps all data.

## Payment webhook

`POST /api/payments/webhook` records a successful payment. No real payment
gateway is involved.

```json
{
  "id": "payment_event_123",
  "type": "payment.succeeded",
  "data": { "order_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "amount": 500 }
}
```

Every request must be signed:

```
X-Signature: t=UNIX_TIMESTAMP,v1=HEX_SIGNATURE
HEX_SIGNATURE = HMAC-SHA256(secret, timestamp + "." + raw_request_body)
```

A successful payment changes only `payment_status` and `paid_at`. It does not
accept the order or start rider dispatch.

| Status | Response | When |
|---|---|---|
| 200 | `{"status": "processed"}` | The order is now paid |
| 200 | `{"status": "duplicate"}` | The same event was handled before |
| 200 | `{"status": "already_paid"}` | Another event had already paid the order; this one is recorded |
| 200 | `{"status": "ignored"}` | The event type is not `payment.succeeded` |
| 400 | `{"detail": "..."}` | The body is not valid JSON |
| 401 | `{"detail": "..."}` | The signature is missing, malformed, wrong or too old |
| 404 | `{"detail": "..."}` | The order does not exist |
| 409 | `{"detail": "..."}` | The event ID was used for other content, or the order was cancelled unpaid |
| 422 | `{"detail": "..."}` | A field is invalid, or the amount is not the order total |

The path, request body, header and algorithm come from the hackathon brief. The
status codes, response bodies and the 300 second age limit are our own choices.
Change the limit with `PAYMENT_WEBHOOK_TOLERANCE_SECONDS`; `0` turns it off.
Amounts use the same unit as `orders.total_amount`, so `500` means `500.00`.

### Try the webhook by hand

You can pay for an order created [through the API](#try-it-with-curl). To test the
webhook alone, create an unpaid demo order for 500.00 in your
development database while the backend is running. The command prints its ID:

```bash
uv run python -m scripts.payment_webhook_demo create-order
```

Then send events for it, replacing `ORDER_ID`:

```bash
uv run python -m scripts.payment_webhook_demo send ORDER_ID --bad-signature  # 401
uv run python -m scripts.payment_webhook_demo send ORDER_ID --amount 499     # 422
uv run python -m scripts.payment_webhook_demo send ORDER_ID                  # processed
uv run python -m scripts.payment_webhook_demo send ORDER_ID                  # duplicate
```

The default event ID is `demo_event_1`. For another demo order, pass a new one
with `--event-id`, or the answer will be 409.

See the result in PostgreSQL:

```bash
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT id, current_status, dispatch_status, payment_status, paid_at FROM orders"'
```

## Database

```mermaid
erDiagram
    customers ||--o{ orders : "places"
    restaurants ||--o{ orders : "receives"
    riders |o--o{ orders : "delivers (optional)"
    orders ||--o{ rider_offers : "is offered through"
    riders ||--o{ rider_offers : "receives"
    orders ||--o{ order_status_history : "records"
    orders ||--o{ outbox_events : "emits"
    orders ||--o| dispatch_jobs : "is dispatched by"
    outbox_events ||--o| dispatch_jobs : "starts"
    orders ||--o{ payment_events : "is paid by"

    customers {
        uuid id PK
        varchar name
        timestamptz created_at
        timestamptz updated_at
    }
    restaurants {
        uuid id PK
        varchar name
        varchar address
        double latitude
        double longitude
        timestamptz created_at
        timestamptz updated_at
    }
    riders {
        uuid id PK
        varchar name
        varchar availability_status
        integer capacity "1 to 3"
        timestamptz created_at
        timestamptz updated_at
    }
    orders {
        uuid id PK
        uuid customer_id FK "unique with idempotency_key"
        uuid restaurant_id FK
        uuid rider_id FK "null until assigned"
        varchar delivery_address
        double delivery_latitude
        double delivery_longitude
        varchar current_status
        varchar dispatch_status
        varchar payment_status
        timestamptz paid_at "null until paid"
        numeric total_amount
        varchar idempotency_key
        varchar request_fingerprint
        timestamptz created_at
        timestamptz updated_at
    }
    rider_offers {
        uuid id PK
        uuid order_id FK
        uuid rider_id FK
        varchar status
        timestamptz offered_at
        timestamptz expires_at
        timestamptz responded_at "null until answered"
    }
    order_status_history {
        uuid id PK
        uuid order_id FK
        varchar previous_status "null for the first entry"
        varchar new_status
        timestamptz changed_at
    }
    outbox_events {
        uuid id PK
        uuid order_id FK
        varchar event_type
        jsonb payload
        timestamptz created_at
        timestamptz published_at "null until sent"
        integer attempt_count
        timestamptz available_at "end of claim or next attempt"
        uuid claim_token "null unless claimed"
        varchar last_error
        timestamptz rejected_at "null unless invalid"
    }
    dispatch_jobs {
        uuid id PK
        uuid order_id FK "unique"
        uuid event_id FK "unique"
        integer offer_round
        integer failure_count
        timestamptz available_at "next step or end of claim"
        uuid claim_token "null unless claimed"
        varchar last_error
        timestamptz finished_at "null while searching"
        timestamptz created_at
        timestamptz updated_at
    }
    rejected_messages {
        uuid id PK
        varchar stream "unique with entry_id"
        varchar entry_id
        uuid event_id "null if unreadable"
        varchar reason
        timestamptz rejected_at
    }
    payment_events {
        uuid id PK
        varchar external_event_id UK
        uuid order_id FK
        varchar event_type
        numeric amount
        varchar request_fingerprint
        timestamptz received_at
        timestamptz processed_at
    }
```

[work_done.md](work_done.md) explains every column, constraint and index.

### Migrations

Alembic manages the schema. Never change tables by hand.

```bash
uv run alembic current        # Revision this database is at
uv run alembic history        # All revisions
uv run alembic check          # Do the models match the database?
uv run alembic upgrade head   # Apply all missing migrations
uv run alembic downgrade -1   # Undo the latest one; may DELETE DATA
```

To change the schema, edit the models, then run:

```bash
uv run alembic revision --autogenerate -m "describe the change"
```

Read the generated file before applying it. Autogenerate does **not** notice
changes to `CHECK` constraints, including the list of allowed statuses, or to
the `WHERE` clause of a partial index. Write those by hand;
`test_migrations_match_models` fails if you forget one. Import every new model
in `app/models/__init__.py`, or Alembic will not see it.

### Inspect the database

```bash
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Then use `\dt` to list tables, `\d orders` to describe one, and `\q` to leave.

## Tests

`.env` must exist before running any test. Database tests create a temporary
database named `tomato_live_test_<random>`, migrate it, and drop it afterwards.
They never write to the development database. Redis tests use keys that start with
`tomato-test-<random>` and delete only those. Redis is never flushed.

```bash
uv run pytest                      # Everything (needs the containers)
uv run pytest -m "not integration" # Unit tests only (no containers needed)
uv run pytest -m integration       # Integration tests only
```

## Load testing

`load_testing/` simulates customers, restaurants, riders and the payment provider. It runs
against its own copy of the system on this computer:

| | Development | Load tests |
|---|---|---|
| PostgreSQL | port 5434, your data | port 5444, own container and volume |
| Redis | port 6379, your data | port 6390, own container and volume |
| API | port 8000 | port 8090, own process |
| Publisher and dispatch worker | started by you | own processes |
| Passwords and signing secrets | `.env` | random, in `load_testing/.state/` (ignored by Git) |

The tests never read `.env`. They refuse any other target: the address must be
`127.0.0.1:8090`, `--env isolated` is required, and the API must carry the random marker of
the environment. Rates and durations have upper limits.

The results are in [reports/performance_report.md](reports/performance_report.md).

### Start the isolated environment

Docker must be running. This creates two containers and a database with 50,000 delivered
orders (one day). It takes about a minute the first time:

```bash
uv run python -m load_testing up
```

### Run a profile

```bash
uv run python -m load_testing run smoke --env isolated
```

| Profile | Load | Duration | Question |
|---|---|---|---|
| `smoke` | 0.6 orders/s, 30 riders, 10 streams | 20 s | Does the harness work? |
| `expected` | 0.6 orders/s, 100 riders, 50 streams | 100 s | How fast is an average day? |
| `peak` | 3 orders/s, 500 riders, 100 streams | 60 s | 5 times the average |
| `heavy` | 6 orders/s, 2000 riders, 500 streams | 60 s | 10 times the average |
| `spike` | 0.6 → 12 → 0.6 orders/s | 80 s | Does it recover from a rush? |
| `stress` | More in every step | up to 180 s | What gives way first? Stops by itself |
| `soak` | 3 orders/s, 500 riders, 200 streams | 300 s | Does anything grow or get slower? |

The streams are customers who follow a delivery from the beginning. The customer of every new
order opens another one. All profiles begin with 10 seconds of warm-up that do not count, and
end when all open orders are delivered (at most 60 seconds). With few riders, as in `smoke`, an
order can still be open then: if the only rider nearby is full, it has to wait. It is listed as
unfinished.

Five other tests:

```bash
uv run python -m load_testing endpoints --env isolated   # each endpoint alone
uv run python -m load_testing races --env isolated       # riders who compete on purpose
uv run python -m load_testing outages --env isolated     # Redis, PostgreSQL and API go down
uv run python -m load_testing crashes --env isolated     # workers killed at exact points
uv run python -m load_testing queries --env isolated     # EXPLAIN (ANALYZE, BUFFERS)
```

Ctrl+C ends a test early: it stops all its programs and still saves what was measured. Only
one test can run at a time.

### Options

| Option | Meaning |
|---|---|
| `--duration`, `--warm-up` | Seconds |
| `--order-rate`, `--riders`, `--streams` | Largest load. The stages keep their proportions |
| `--restaurants`, `--customers` | How many take part |
| `--max-in-flight` | Most simultaneous requests (500). Others are dropped and counted |
| `--seed` | The same seed makes the same plan |
| `--label`, `--output` | Name of the result, and the JSON file |
| `--parallel-offers 3` | Ask three riders at once instead of one after another |
| `--api-processes`, `--workers` | Number of processes |
| `--setting NAME=VALUE` | Change an application setting for this test |
| `--code DIRECTORY` | Test another copy of the application, to compare two versions |

For example, an average day with as many riders and streams as with real delivery times:

```bash
uv run python -m load_testing run expected --env isolated --riders 600 --streams 1050 --duration 60 --label "average day"
```

And half an hour of steady traffic, for a server that has nothing else to do:

```bash
uv run python -m load_testing run soak --env isolated --duration 1800 --label "soak 30 min"
```

### Look at the results

Every test prints its tables and saves everything in `reports/benchmark_results.json`, under
its label. A second run with the same label replaces the first. To list the labels:

```bash
uv run python -c 'import json; print(*json.load(open("reports/benchmark_results.json")), sep="\n")'
```

The logs of the API, the publisher and the worker are in `load_testing/.state/logs/`.

### Watch it while it runs

CPU, memory, connections, open files and queues are measured every two seconds and appear in
the results. To look yourself, in a second terminal:

```bash
docker stats tomato-load-postgres-1 tomato-load-redis-1   # the containers
top -o cpu                                                # all processes
```

### Clean up

```bash
uv run python -m load_testing down
```

This stops leftover processes of the load tests and deletes *their* containers and volumes.
The development containers are never touched.

## Docker commands

```bash
docker compose ps          # Status and health
docker compose logs -f     # Follow container logs
docker compose stop        # Stop, keep containers and data
docker compose down        # Remove containers, keep data
docker compose down -v     # Remove containers AND DELETE ALL DATA
```

These commands do not affect the containers of the [load tests](#load-testing).

PostgreSQL applies its username and password only when its volume is first
created. If you change them in `.env` later, authentication will fail until you
change them in the database too, or recreate the volume with
`docker compose down -v`, which deletes its data.
