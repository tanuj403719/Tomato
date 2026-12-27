# Tomato Live: architecture

This document explains how Tomato Live is built, and why. It describes the code as it is in this repository. Ideas that are
not built yet appear only in [section 15](#15-current-limitations-and-future-improvements) and under
[Future scaling](#future-scaling-not-implemented), and are marked as proposals.

For a first look, a demo or the setup, start with the [README](README.md). For every endpoint, setting and column, see the
[reference](docs/reference.md).

**The five ideas behind the design**

1. **PostgreSQL holds the truth. Redis is fast, but may forget.** Losing all of Redis delays work, but loses no order.
2. **The database decides every race**, with row locks and unique indexes. No decision depends on the timing of our code.
3. **An event is saved together with the change it describes** (transactional outbox), so a ready order is never forgotten.
4. **Every step may happen twice.** Repeating a request, a message or a job gives the same result.
5. **Deadlines are stored as columns, not kept as timers in memory.** A crash forgets nothing.

**Contents**

1. [System overview](#1-system-overview)
2. [High-level architecture](#2-high-level-architecture)
3. [Low-level architecture](#3-low-level-architecture)
4. [Database design](#4-database-design)
5. [Order lifecycle](#5-order-lifecycle)
6. [Rider dispatch system](#6-rider-dispatch-system)
7. [Asynchronous processing](#7-asynchronous-processing)
8. [Live tracking](#8-live-tracking)
9. [Concurrency and data consistency](#9-concurrency-and-data-consistency)
10. [Security](#10-security)
11. [Scalability and performance](#11-scalability-and-performance)
12. [Deployment architecture](#12-deployment-architecture)
13. [Reliability and failure handling](#13-reliability-and-failure-handling)
14. [Architectural decisions and trade-offs](#14-architectural-decisions-and-trade-offs)
15. [Current limitations and future improvements](#15-current-limitations-and-future-improvements)

[AI assistance](#ai-assistance)

---

## 1. System overview

### Problem statement

When food is ready, somebody has to bring it, and quickly. In a city with about 50,000 orders a day, this is hard for three
reasons:

- **Many things happen at once.** Several riders can accept the same order in the same moment. Only one may get it.
- **People and phones are unreliable.** Riders do not answer, lose their signal or go home. The search must go on without them.
- **Programs crash.** An order that has been paid for must not disappear, whichever program stops at whichever moment.

### Design objectives

| Objective | What it means here |
|---|---|
| Correct under concurrency | One order never gets two riders. One rider never carries more than three orders |
| No lost work | A crash of any program delays an order, but never loses it |
| Fast enough | 50,000 orders a day, and a position from every rider every 5 seconds |
| Visible | The customer sees each change without reloading the page |
| Simple to run | One server and one command. Every part can be explained in an interview |

### Technology stack

| Part | Technology | Why it was chosen |
|---|---|---|
| API | Python 3.12, FastAPI, Uvicorn | Most of the work is waiting for databases, and `async` lets one process wait for thousands of things at once. Input checks and Swagger documentation come from the same type definitions |
| Main database | PostgreSQL 16 | Transactions, row locks, `SKIP LOCKED`, partial unique indexes and `CHECK` constraints. The guarantees of this project are built on them |
| Database access | SQLAlchemy 2 (async) with asyncpg, Alembic | Queries with separate values (no SQL injection), and a versioned file for each change of the tables |
| Fast memory | Redis 8 | One server covers four needs: nearby search (GEO), a message queue (Streams), notifications (Pub/Sub) and short-lived counters |
| Website | React 19, TypeScript, Vite, Tailwind CSS, TanStack Query, Leaflet | Checked types, one shared cache for server answers, and maps from OpenStreetMap without a paid key |
| Web server | Nginx | HTTPS, static files, limits for each network address, and long-lived connections |
| Operation | Docker Compose | The same containers on a laptop and on the server |
| Tests | pytest, Vitest, Playwright, an own load generator | Rules, pages, real browsers and simulated traffic |

Exact versions: [pyproject.toml](pyproject.toml), [frontend/package.json](frontend/package.json),
[compose.production.yaml](compose.production.yaml).

---

## 2. High-level architecture

```mermaid
flowchart TB
    subgraph clients["Browser: React website"]
        portals["Customer, restaurant and rider portals"]
        control["Dispatch Control Center"]
    end

    nginx["Nginx<br/>HTTPS, static website, limits per address"]

    subgraph backend["One Python code base, three programs"]
        api["FastAPI<br/>requests, rules, live streams"]
        publisher["Outbox publisher<br/>PostgreSQL to Redis"]
        worker["Dispatch worker<br/>search, offers, timeouts, refunds, repairs"]
    end

    pg[("PostgreSQL<br/>source of truth")]
    redis[("Redis<br/>GEO, Stream, Pub/Sub, counters")]

    clients -->|"HTTPS"| nginx
    nginx -->|"reverse proxy"| api
    api -.->|"live events (SSE)"| nginx
    api -->|"transactions, row locks"| pg
    api -->|"positions, change notices"| redis
    redis -.->|"something changed"| api
    pg -->|"unsent events"| publisher
    publisher -->|"XADD to the Stream"| redis
    redis -->|"order is ready, who is near?"| worker
    worker -->|"jobs, offers, refunds"| pg
    worker -.->|"change notices"| redis
```

| Part | Responsibility | It does not |
|---|---|---|
| **Website** ([frontend/src](frontend/src)) | Shows the four portals. Simulates the riders' phones | Decide anything. Hiding a button is not a protection |
| **Nginx** ([nginx.conf](frontend/nginx.conf)) | Ends the encryption, delivers the website, passes requests on | Know users or business rules |
| **FastAPI** ([app/main.py](app/main.py)) | Checks who is asking, applies the rules, changes orders, keeps live streams open | Search for riders. It never waits for a search |
| **PostgreSQL** | Stores everything that must not be lost, and decides races | Store the riders' positions |
| **Redis** | Positions and presence, messages to the worker, change notices, demo sessions, heartbeats | Hold the only copy of an order, a payment or an offer |
| **Outbox publisher** ([outbox_publisher.py](app/workers/outbox_publisher.py)) | Moves saved events from PostgreSQL into the Redis Stream | Interpret them |
| **Dispatch worker** ([dispatch_worker.py](app/workers/dispatch_worker.py)) | Finds riders, makes offers, cancels late orders, carries out refunds, repairs lost work | Assign a rider. Only an acceptance through the API does that |

The three Python programs never call each other. They meet only in PostgreSQL and Redis, so each one can stop and start alone.

In development there is no Nginx. Vite passes requests on in the same way ([vite.config.ts](frontend/vite.config.ts)), so the
browser always sees a single address and no CORS permission is needed.

---

## 3. Low-level architecture

### Layers of the backend

```mermaid
flowchart LR
    req(["HTTP request"]) --> route["Route<br/>app/routes"]
    route --> dep["Dependencies<br/>app/dependencies"]
    dep --> ctrl["Controller<br/>app/controllers"]
    ctrl --> svc["Service<br/>app/services"]
    svc --> repo["Repository<br/>app/repositories"]
    repo --> db[("PostgreSQL<br/>Redis")]
    loops(["Worker loops<br/>app/workers"]) --> svc
    svc -.->|"raises a business error"| handler["Error handler<br/>app/exceptions"]
    handler -.-> res(["HTTP 4xx or 503"])
```

| Layer | Responsibility | Rule |
|---|---|---|
| **Route** ([app/routes](app/routes)) | Address, method, input format, documented answers | No business rules |
| **Dependencies** ([app/dependencies](app/dependencies)) | Check the token and the role, apply limits, build the objects for this request | Refuse early, before any real work |
| **Controller** ([app/controllers](app/controllers)) | Translates between HTTP formats and services. For the payment webhook, it also checks the signature | Never runs a query |
| **Service** ([app/services](app/services)) | Business rules. Decides where a transaction begins and ends | Knows nothing about HTTP |
| **Repository** ([app/repositories](app/repositories)) | SQL queries and Redis commands | Never commits |
| **Model, schema** ([app/models](app/models), [app/schemas](app/schemas)) | Tables with their constraints. Formats of requests, answers and messages | |

**Why so many layers?** The workers are the best argument. They have no HTTP at all, but they use the same services and
repositories as the API. A rule such as "how is a paid order cancelled?" exists once
([cancellation.py](app/services/cancellation.py)), and both the restaurant's request and the worker's deadline use it.

The order state machine is a small module of its own, without HTTP and without a database
([order_status.py](app/services/order_status.py)). It can be read on one screen and tested in microseconds.

### Example: a restaurant marks an order as ready

`POST /api/orders/{order_id}/status` with `{"status": "READY"}`

1. **Route** ([routes/orders.py](app/routes/orders.py)): FastAPI checks that the ID is a UUID and the status is a known one, otherwise 422.
2. **Dependency** ([dependencies/auth.py](app/dependencies/auth.py)): the token is checked, otherwise 401.
3. **Controller** ([controllers/orders.py](app/controllers/orders.py)): calls `OrderService.change_status`.
4. **Service** ([services/orders.py](app/services/orders.py)): opens one transaction, locks the order, checks that it belongs to this
   restaurant (403) and that the step is allowed (409).
5. **Repository** ([repositories/orders.py](app/repositories/orders.py)): writes the status, a history entry and the outbox event.
6. The transaction is committed. **Only then** are the customer's live streams told to look again.
7. The controller turns the order into JSON. The search for a rider has not started yet, and nobody waited for it.

### Structure of the website

Each portal is a folder in [frontend/src/features](frontend/src/features). [src/api](frontend/src/api) contains all requests, with one
client per actor, so the token of a restaurant can never be sent by the customer portal. TanStack Query stores the answers of the
server.

---

## 4. Database design

### Entity-relationship diagram

The most important columns. All columns are in [app/models](app/models).

```mermaid
erDiagram
    customers ||--o{ orders : "places"
    restaurants ||--o{ orders : "receives"
    riders |o--o{ orders : "delivers"
    orders ||--|{ order_status_history : "records"
    orders ||--o{ payment_events : "is paid by"
    orders ||--o{ rider_offers : "is offered through"
    riders ||--o{ rider_offers : "receives"
    orders ||--o{ outbox_events : "emits"
    outbox_events ||--o| dispatch_jobs : "starts"
    orders ||--o| dispatch_jobs : "is dispatched by"
    orders ||--o| refunds : "is refunded by"
    refunds ||--|{ refund_events : "records"
    demo_sessions |o--o{ customers : "scopes"
    demo_sessions |o--o{ restaurants : "scopes"
    demo_sessions |o--o{ riders : "scopes"
    demo_sessions |o--o{ orders : "scopes"

    customers {
        uuid id PK
        varchar name
        uuid demo_session_id FK "null for ordinary traffic"
    }
    restaurants {
        uuid id PK
        varchar name
        double latitude
        double longitude
        uuid demo_session_id FK
    }
    riders {
        uuid id PK
        varchar name
        varchar availability_status
        int capacity "1 to 3"
        uuid demo_session_id FK
    }
    orders {
        uuid id PK
        uuid customer_id FK
        uuid restaurant_id FK
        uuid rider_id FK "null until assigned"
        varchar current_status
        varchar payment_status
        varchar dispatch_status
        numeric total_amount
        varchar idempotency_key "unique per customer"
        varchar request_fingerprint "SHA-256"
        timestamptz acceptance_deadline "set by the payment"
        varchar cancellation_reason
        uuid demo_session_id FK
    }
    order_status_history {
        uuid id PK
        uuid order_id FK
        varchar previous_status
        varchar new_status
        timestamptz changed_at
    }
    payment_events {
        uuid id PK
        varchar external_event_id UK
        uuid order_id FK
        numeric amount
        varchar request_fingerprint
    }
    rider_offers {
        uuid id PK
        uuid order_id FK
        uuid rider_id FK
        varchar status
        timestamptz expires_at
        timestamptz responded_at
    }
    outbox_events {
        uuid id PK
        uuid order_id FK
        varchar event_type
        jsonb payload
        timestamptz available_at "due time or end of claim"
        uuid claim_token
        timestamptz published_at
        timestamptz rejected_at
    }
    dispatch_jobs {
        uuid id PK
        uuid order_id FK,UK
        uuid event_id FK,UK
        int offer_round
        int failure_count
        timestamptz available_at "due time or end of claim"
        uuid claim_token
        timestamptz finished_at
    }
    refunds {
        uuid id PK "also the key for the payment system"
        uuid order_id FK,UK
        numeric amount
        timestamptz available_at "due time or end of claim"
        uuid claim_token
        varchar provider_reference
        timestamptz refunded_at
        timestamptz failed_at
    }
    refund_events {
        uuid id PK
        uuid refund_id FK
        varchar event_type
        timestamptz occurred_at
    }
    demo_sessions {
        uuid id PK
        timestamptz expires_at
        timestamptz ended_at
    }
```

The thirteenth table, `rejected_messages`, is not in the diagram because it has no relationships, on purpose. It keeps stream messages that could
not be understood (stream, entry, reason), and a wrong ID may be the very reason.

### Constraints: rules that code cannot break

A check in Python protects only the path that runs through it. These rules hold for every path, including future mistakes.

| Rule | How PostgreSQL enforces it |
|---|---|
| One rider per order | Unique index on `rider_offers(order_id)`, only for rows with `status = 'ACCEPTED'` |
| A rider is not asked twice at the same time about one order | Unique index on `(order_id, rider_id)`, only for `PENDING` offers |
| The same request creates one order | Unique `(customer_id, idempotency_key)` |
| A payment message counts once | Unique `external_event_id` |
| One search per order, and one per event | `dispatch_jobs.order_id` and `event_id` are unique |
| One refund per order, and one success per refund | `refunds.order_id` is unique. Unique index on `refund_events(refund_id)`, only for `SUCCEEDED` |
| No accepted order without payment | `CHECK` on `current_status` and `payment_status` |
| A paid order that is cancelled must be refunded, and no other order may be | `CHECK` named `cancelled_means_refund` |
| Food, search and rider fit together, for example no pick-up without a rider | Three `CHECK`s on `orders` |
| A rider's capacity is 1 to 3 | `CHECK` on `riders.capacity`. The number of active orders is counted under a lock, see [section 9](#9-concurrency-and-data-consistency) |

All foreign keys use `ON DELETE RESTRICT`: an order with history cannot be deleted by accident.

Money is stored as `NUMERIC(10,2)`, because floating point numbers cannot represent amounts such as 0.10 exactly. Every time comes from
the clock of PostgreSQL, so servers with slightly different clocks cannot disagree about a deadline.

### Indexes

Each index belongs to a query. Many are **partial**: they contain only the rows that are still open, so they stay tiny however many
orders the past contains.

| Index | Used for |
|---|---|
| `ix_orders_rider_id_active` (partial) | Counting a rider's active orders with every acceptance |
| `ix_orders_acceptance_deadline_waiting` (partial) | Finding paid orders whose restaurant did not answer |
| `ix_orders_customer_id_created_at_id`, `ix_orders_restaurant_id_created_at_id` | Order lists, page by page with a cursor instead of `OFFSET` |
| `ix_outbox_events_available_at_pending` (partial) | Events that still have to be sent |
| `ix_dispatch_jobs_available_at_unfinished` (partial) | Searches that are due |
| `ix_refunds_available_at_unfinished` (partial) | Refunds that are due |
| `ix_rider_offers_rider_id_expires_at_pending` (partial) | "Which offers can I accept?", the question every rider asks |

The complete list, with reasons as comments, is in [app/models](app/models). The nine schema changes so far are in
[migrations/versions](migrations/versions).

### What Redis holds

| Key (default prefix `tomato`) | Type | Content | If it is lost |
|---|---|---|---|
| `tomato:riders:geo`, `tomato:riders:last_seen` | Sorted sets | Position and time of the last report | Sent again within 5 seconds by each online rider |
| `tomato:demo-riders:<session>:…` | Sorted sets | The same, separate for each demonstration | The same |
| `tomato:dispatch:stream` | Stream | "This order is ready" | Repaired from PostgreSQL |
| `tomato:tracking:order:<id>`, `tomato:tracking:rider:<id>` | Pub/Sub channels | "Look again", without data | The regular check finds the change within about 5 seconds |
| `tomato:demo:…` | String, sorted set, counters | Which cookie belongs to which demonstration, limits | Visitors start a new demonstration |
| `tomato:workers:…` | String, sorted set | Heartbeats of the workers | Sent again within 5 seconds |

---

## 5. Order lifecycle

An order has **three statuses**, because three things progress independently: the food, the money and the search for a rider. "A rider was
found" does not mean "the rider has the food". With a single status, every combination would need a name of its own.

```mermaid
stateDiagram-v2
    state "Food: current_status" as food {
        [*] --> PLACED
        PLACED --> ACCEPTED: restaurant accepts, paid only
        ACCEPTED --> READY: restaurant, starts the search
        READY --> PICKED_UP: assigned rider
        PICKED_UP --> DELIVERED: assigned rider
        PLACED --> CANCELLED: rejected or too late
        DELIVERED --> [*]
        CANCELLED --> [*]
    }
```

```mermaid
stateDiagram-v2
    state "Money: payment_status" as money {
        [*] --> PENDING
        PENDING --> SUCCEEDED: signed payment message
        SUCCEEDED --> REFUND_PENDING: order cancelled
        REFUND_PENDING --> REFUNDED: provider confirms
        REFUND_PENDING --> REFUND_FAILED: 10 failed attempts
        REFUND_FAILED --> REFUND_PENDING: a person starts it again
        REFUNDED --> [*]
    }
```

```mermaid
stateDiagram-v2
    state "Search: dispatch_status" as search {
        [*] --> NOT_STARTED
        NOT_STARTED --> SEARCHING: worker creates the job
        SEARCHING --> OFFER_PENDING: riders were asked
        OFFER_PENDING --> SEARCHING: nobody accepted
        OFFER_PENDING --> ASSIGNED: first valid acceptance
        ASSIGNED --> COMPLETED: order delivered
        NOT_STARTED --> CANCELLED_: order cancelled
        SEARCHING --> FAILED: demo ended
        NOT_STARTED --> FAILED: demo ended
        COMPLETED --> [*]
    }
    state "CANCELLED" as CANCELLED_
```

### Who may do what

| Step | Who | Condition |
|---|---|---|
| Place an order | Customer | The restaurant exists in the same scope |
| Pay | Payment provider (simulated), through a signed webhook | The amount equals the order total |
| Accept or reject | The restaurant of the order | Paid, and before the deadline |
| Mark as ready | The restaurant of the order | Accepted |
| Accept an offer | A rider with an open offer | Online, not full, offer not expired |
| Pick up, deliver | The assigned rider | In this sequence |
| Cancel | Nobody directly. Only a rejection or the deadline of the restaurant | Paid and not yet accepted |

A customer cannot cancel an order, and an unpaid order has no time limit.
See [section 15](#15-current-limitations-and-future-improvements).

### From the order to the front door

```mermaid
sequenceDiagram
    autonumber
    actor C as Customer
    actor R as Restaurant
    participant A as API
    participant P as PostgreSQL
    participant O as Outbox publisher
    participant X as Redis
    participant W as Dispatch worker
    actor D as Rider

    C->>A: Place order, with Idempotency-Key
    A->>P: Save order and first history entry
    Note over C,A: The payment provider sends a signed message
    A->>P: Save payment, set paid and a deadline of 120 s
    R->>A: Accept
    A->>P: ACCEPTED
    R->>A: Ready
    A->>P: READY and outbox event, one transaction
    A-->>R: 200, without waiting for a rider
    O->>P: Claim the event
    O->>X: XADD
    O->>P: Mark as published
    W->>X: XREADGROUP
    W->>P: Create the dispatch job
    W->>X: XACK
    W->>X: Who is within 3 km?
    W->>P: Check capacity, save offers for 30 s
    D->>A: Accept the offer
    A->>P: Lock, check, assign the rider
    D->>A: Picked up, later delivered
    A->>P: PICKED_UP, later DELIVERED
    A-->>C: Every change arrives through the live stream
```

### Cancellation and refund

A payment cannot be rolled back like a database change, because it happened earlier and in another system. So cancelling starts a second
step that balances the first one. This is the **Saga pattern**, and the refund is its *compensation*.

```mermaid
sequenceDiagram
    autonumber
    actor R as Restaurant
    participant A as API
    participant W as Dispatch worker
    participant P as PostgreSQL
    participant S as Payment system (simulated)

    alt The restaurant rejects in time
        R->>A: Reject, with a reason
        A->>P: CANCELLED, REFUND_PENDING and refund row, one transaction
    else No answer within 120 s
        W->>P: CANCELLED, REFUND_PENDING and refund row, one transaction
    end
    W->>P: Claim the refund
    W->>S: Refund, with the refund ID as key
    alt Confirmed
        S-->>W: Receipt
        W->>P: REFUNDED
    else Error or no answer
        W->>P: Try again later, with a growing pause
        Note over W,P: After 10 failures: REFUND_FAILED, a person decides
    end
```

- **Both or neither.** The cancellation and the refund row are saved together, so no refund can be forgotten.
- **Exactly at the deadline** there is one result. Accepting counts before the deadline, cancelling from the deadline on. Both lock the
  order first and then read the clock of PostgreSQL.
- **No double refund.** After a lost answer, nobody knows whether the money was sent. So the worker asks again with the same key, and the
  provider must recognise it. The simulated one returns the same receipt.

Code: [cancellation.py](app/services/cancellation.py), [refunds.py](app/services/refunds.py),
[retry_refunds.py](app/commands/retry_refunds.py).

---

## 6. Rider dispatch system

### Finding nearby riders with Redis GEO

Every rider sends a position about every 5 seconds. One small Lua script in Redis stores the position (`GEOADD`), the time of the report
(`ZADD`) and sends the notice for live tracking, all in one uninterrupted step
([rider_locations.py](app/repositories/rider_locations.py)). PostgreSQL is asked only when a rider appears for the first time.

A search then works in this order:

1. **Redis** returns the stored riders within 3 km of the **restaurant**, nearest first (`GEOSEARCH`).
2. Riders whose last report is older than 60 seconds are dropped.
3. **PostgreSQL** drops riders who are full, `BUSY`, or belong to another demonstration.
4. If too few remain, the search looks at four times as many candidates, up to 1,000.

Redis only suggests. PostgreSQL decides, when the offer is created and again when it is accepted. The distance is a straight line, not a
route along streets.

### Offers, expiration and retries

An **offer is a question, not an assignment.** It uses no capacity, and the order stays without a rider until somebody accepts.

| Setting | Default | Effect |
|---|---|---|
| `DISPATCH_OFFER_BATCH_SIZE` | 1 | How many riders are asked at once. The [production template](.env.production.example) uses 3 |
| `DISPATCH_OFFER_TTL_SECONDS` | 30 | How long an offer can be accepted |
| `DISPATCH_RIDER_COOLDOWN_SECONDS` | 30 | Pause before the same rider is asked again about the same order |
| `DISPATCH_NO_RIDER_RETRY_SECONDS` | 5 | Pause after a search that found nobody |

- **Parallel offers:** all riders of a round get the same deadline. The first valid acceptance wins, and the others are closed.
- **Expiration:** the API refuses an offer after its deadline by itself, even if no worker has marked it as expired yet.
- **Next round:** riders who were never asked come first, even if they are farther away. Then earlier ones are asked again.
- **No giving up:** the search ends only with a rider, or with the end of the demonstration.

**One column drives all of this.** `dispatch_jobs.available_at` says when somebody has to look at the job again: at once, when its offers
expire, after a pause, or when a crashed worker's claim ends. The worker asks a single question, "which jobs are due?", and needs no timers
([dispatch.py](app/services/dispatch.py)).

Each step uses short transactions. While Redis searches, no row is locked and no transaction is open.

### Offline detection

A phone without a signal cannot say goodbye. So silence is the message: after 60 seconds without a position, a rider gets no more offers and
cannot accept one. The time comes from the Redis server, not from the phone. Presence is checked again when a rider accepts.

### How double assignment is prevented

```mermaid
sequenceDiagram
    autonumber
    actor A as Rider A
    actor B as Rider B
    participant API
    participant P as PostgreSQL

    par The same moment
        A->>API: Accept
    and
        B->>API: Accept
    end
    API->>P: A locks the order
    API->>P: B wants the lock and waits
    API->>P: A locks job, offers and rider, checks all rules
    API->>P: A is assigned, B's offer is closed, commit
    P-->>API: B gets the lock and sees the new state
    API-->>A: 200 OK
    API-->>B: 409 Conflict, already assigned
```

There are three layers of protection ([offer_acceptance.py](app/services/offer_acceptance.py)):

1. **The lock on the order** puts riders who want the same order into a queue.
2. **Everything is checked again under the lock.** What was read before it may be outdated.
3. **The unique index** refuses a second accepted offer, even if our code had a mistake.

### Never more than three orders

A rider can accept two *different* orders at the same moment. These are two different order locks, so both requests could count "two of three"
and both add one. Therefore the transaction **also locks the rider**, and counts the active orders (`READY` or `PICKED_UP`) only afterwards. The
number is always counted and never stored, so it cannot become wrong.

---

## 7. Asynchronous processing

### The problem: two systems, one change

Marking an order as ready needs a change in PostgreSQL **and** a message to Redis. No transaction covers both. A crash between them would leave an
order that is ready, but for which nobody looks for a rider.

### Transactional outbox

The API writes the message into the table `outbox_events` **in the same transaction** as the status. Either both exist or neither. A separate
program, the publisher, sends it later.

```mermaid
flowchart LR
    subgraph tx["One transaction"]
        s["orders: READY"]
        e["outbox_events: new row"]
    end
    e -->|"1. claim for 30 s"| pub["Publisher"]
    pub -->|"2. XADD"| str[("Redis Stream")]
    pub -->|"3. published_at"| e
    str -->|"4. XREADGROUP"| con["Worker: consumer"]
    con -->|"5. create job, commit"| job["dispatch_jobs"]
    con -->|"6. XACK"| str
    job -->|"7. due jobs"| sch["Worker: scheduler"]
    rec["Worker: reconciler"] -->|"published, but no job after 60 s"| job
```

**The sequence matters.** The publisher marks an event only *after* Redis has confirmed it. The worker confirms a message only *after*
PostgreSQL has saved the job. A crash in between causes a repetition, never a gap. This is called **at-least-once delivery**.

**Repetitions are harmless.** The worker locks the order, sees that a job exists, and only confirms the message. The unique
`dispatch_jobs.order_id` is the second safety net. The transport is at least once, but its *effect* happens once.

### Redis Streams and the consumer group

- All workers form one consumer group, `dispatch-workers`. Redis gives each message to one of them.
- A message stays *pending* until it is confirmed. If a worker crashes, another one takes the message over after 30 seconds (`XAUTOCLAIM`).
- A message that cannot be understood is recorded in `rejected_messages` and confirmed, so it cannot block the others.
- Only finished messages are removed, about 10,000 stay. A long queue of unread messages is never shortened.

### Claims: how several workers share one table

Events, dispatch jobs and refunds use the same pattern:

1. `SELECT … FOR UPDATE SKIP LOCKED` picks rows that are due, and passes over rows that another worker is taking at this moment.
2. The row gets a random `claim_token` and an `available_at` 30 seconds ahead. This is a **lease**, a reservation with an end.
3. The result is saved only if the token is still the same. A slow former owner can change nothing.

If a worker crashes, its lease simply ends, and the row is due again. No other program has to notice the crash.

### The six loops of the dispatch worker

| Loop | Job | Needs Redis |
|---|---|---|
| `consumer` | Turns messages into dispatch jobs | Yes |
| `scheduler` | Searches riders, creates and expires offers | Yes |
| `reconciler` | Every 30 seconds: finds ready orders whose message was lost, and creates the job directly | No |
| `cleanup` | Removes old positions and finished messages | Yes |
| `acceptance timeouts` | Cancels paid orders that no restaurant accepted | No |
| `refunds` | Gives money back | No |

The loops are independent. If Redis is down, timeouts and refunds continue. After a failure, a loop pauses for 1, 2, 4 … up to 30 seconds. A
random part of the pause (*jitter*) keeps all of them from coming back in the same moment.

---

## 8. Live tracking

The customer opens `GET /api/orders/{order_id}/track`. The answer never ends: the server writes a new event into it whenever something changes.
This is **Server-Sent Events (SSE)**.

```mermaid
sequenceDiagram
    autonumber
    actor D as Rider
    participant A as API
    participant X as Redis
    participant G as Tracking gateway (inside the API)
    participant P as PostgreSQL
    actor C as Customer

    C->>G: Open the stream, with a token
    G->>P: Read the order
    G-->>C: snapshot, the complete state
    D->>A: New position
    A->>X: Store position and publish a notice, one step
    X-->>G: Rider has moved
    G->>X: Read positions of the riders concerned
    G->>P: Read all changed orders with one query
    G-->>C: tracking_update, the complete state
    Note over G,C: Heartbeat every 15 s, and a regular check every 5 s
```

| Design | Reason |
|---|---|
| **One gateway per API process** watches for all streams together ([tracking_gateway.py](app/services/tracking_gateway.py)) | If every stream asked the databases itself, 1,000 customers would need 1,000 connections. A waiting stream uses none |
| **Notices contain no data**, only "look again" | Pub/Sub messages can get lost or arrive late. The truth is always read from the source |
| **Every followed order is also read every 5 seconds** | A lost notice only means a short delay. This is also how a rider who goes silent is noticed |
| **Every event contains the complete state** | A client that missed some events needs only the newest one |
| **Each client has room for one waiting event** | A slow phone cannot fill the memory of the server. Newer states replace older ones |
| **At most about ten rounds per second** | The number of moving riders does not decide how often PostgreSQL is asked |

**What the customer may see:** the rider's position only between the assignment and the delivery. Before and after, it is private.

**In the browser** ([TrackingConnection.ts](frontend/src/features/tracking/TrackingConnection.ts)): the stream is read with `fetch`, because the
built-in `EventSource` cannot send a token in a header, and a token in the address would end up in logs. After an interruption, or 40 seconds
of silence, it connects again with growing, partly random pauses. Nginx passes events on without buffering.

---

## 9. Concurrency and data consistency

### Transactions and row locks

PostgreSQL runs with its default isolation level, *READ COMMITTED*. Whoever wants to change an order first locks its row
(`SELECT … FOR UPDATE`) and reads the state after that. A second request waits, and then sees what the first one has saved.

**Locks are always taken in the same sequence:**

`order → dispatch job (or refund) → offers → rider → demo session`

If two transactions took them in opposite directions, each could wait for the other forever (*deadlock*). If PostgreSQL still ends a transaction
because of a conflict, an acceptance is tried again, at most three times in total.

**Locks are short.** Nothing waits for the network while holding one. Redis, the payment system and the live notices are contacted before or after
the transaction, never inside it.

### Race conditions and their answers

| Race | Answer |
|---|---|
| Several riders accept one order | Order lock, new check, unique index |
| One rider accepts several orders | Rider lock, then count |
| Acceptance and expiration at the same moment | Both lock the order, and compare the same deadline with the clock of PostgreSQL, read after the last lock |
| Restaurant accepts while the worker cancels | Order lock. The worker passes over locked orders and checks again later |
| Two workers take the same job | `SKIP LOCKED` and claim token |
| Old and new message about the same order | Order lock and unique job |
| A demonstration ends while one of its orders is assigned | The session row is locked as the last step of the assignment, so ending waits or wins |

### Idempotency

*Idempotent* means: doing it twice has the same effect as doing it once. Networks lose answers, so clients must be able to repeat a request.

| Operation | Recognised by | Answer to a repetition |
|---|---|---|
| Place an order | `Idempotency-Key` of this customer, and a fingerprint of the content | 200 with the existing order instead of 201. The same key with other content: 409 |
| Payment message | Event ID, and a fingerprint of the content | "duplicate". The same ID with other content: 409 |
| Change a status | The order already has it | 200, without a second history entry or event |
| Accept an offer | The offer already won | 200, even if the rider is offline by now |
| Reject an order | The order is already rejected | 200. The first reason counts, and there is one refund |
| Dispatch message | A job exists for the order | Confirmed, nothing changes |
| Refund attempt | The refund ID is the key for the provider | The same receipt |

### Consistency between PostgreSQL and Redis

There is no shared transaction, so the two can differ for a moment. The design accepts this where it is harmless and removes it where it is not:

- **Rider positions:** possibly some seconds old. That is good enough for a suggestion.
- **Presence at acceptance:** Redis says how long the rider still counts as online. If waiting for the locks takes longer, Redis is asked again. A
  rider can still lose their connection right after accepting. No system can prevent that.
- **Ready orders:** outbox and reconciler make sure that the message arrives in the end (*eventual consistency*).

---

## 10. Security

The full review with findings, fixes and tests is [security_review.md](reports/security_review.md). It was done by the project itself, and an
independent penetration test did not take place.

| Topic | Implementation | Code |
|---|---|---|
| **Authentication** | JWT signed with HMAC-SHA256. The algorithm is fixed in the code and never read from the token. `sub`, `role`, `iat` and `exp` are required | [security.py](app/core/security.py) |
| **Authorization** | Two questions for every request: does the role allow this, and does this object belong to the caller? The customer of a new order comes from the token, never from the body | [auth.py](app/dependencies/auth.py), [orders.py](app/services/orders.py) |
| **Payment webhook** | HMAC-SHA256 over the time and the raw body, compared in constant time and valid for 300 seconds. Checked before the body is even parsed. The amount must equal the order total | [webhook_security.py](app/core/webhook_security.py) |
| **Rate limiting** | Three levels, see below | [rate_limit.py](app/core/rate_limit.py), [demo_limits.py](app/services/demo_limits.py) |
| **Weak settings** | In production, the program refuses to start with public, short or missing secrets, debug output, insecure cookies or the evaluator API. It names the setting, never its value | [config.py](app/core/config.py) |
| **Browser** | Content Security Policy, HSTS, `HttpOnly` and `SameSite=Strict` cookies. Tokens exist only in the memory of the page | [nginx.conf](frontend/nginx.conf), [routes/demo.py](app/routes/demo.py) |
| **Containers** | No administrator rights, read-only file system, databases in a network without internet | [compose.production.yaml](compose.production.yaml) |

### Rate limiting on three levels

1. **Nginx, for each network address:** 150 requests per second with a burst of 500, and 200 connections.
2. **API, for each demonstration and rider:** token buckets in memory, for example 20 requests per second for a demonstration. Quotas: 100 orders and
   12 live connections.
3. **Redis, for new demonstrations:** 10 per network address in 10 minutes. The production template also allows 20 at the same time and 60 new ones per
   hour.

`X-Forwarded-For` counts only if it comes from our own Nginx (`TRUSTED_PROXIES`). Otherwise, anybody could invent a new address for every request.

### Isolation of demonstrations

Everybody can start a demonstration without an account. They must never see each other, although all of them use the same tables.

- Every customer, restaurant, rider and order has a `demo_session_id`. It comes from the server and is never read from a request.
- The browser holds a random secret in an `HttpOnly` cookie. Redis stores only its hash.
- Each token contains the signed ID of its demonstration. With every request, PostgreSQL is asked whether it is still running, so ending a
  demonstration makes its tokens useless at once.
- Positions are stored in a separate Redis index for each demonstration, so a search cannot find a rider of another one. PostgreSQL checks the scope
  again before an offer and before an assignment.

---

## 11. Scalability and performance

### What 50,000 orders a day mean

50,000 / 86,400 seconds = **0.58 orders per second on average**. Nobody orders evenly through the night, so the tests assume a peak of 3 per second
(five times the average) and add a reserve test with 6. Both factors are our assumptions.

The orders are not the largest load. 1,000 riders who report every 5 seconds send **200 positions per second**. That is why positions go to Redis
and not to PostgreSQL.

### Design for this load

- **Short requests.** The API saves and answers. Searching, offering, cancelling and refunding happen in the background.
- **Connection pools.** Each of the three programs holds at most 20 PostgreSQL connections, so 60 of the 100 that PostgreSQL allows. In the load tests,
  at most 25 were open. The pool never grows beyond its size, because opening connections during a rush costs more than it helps.
- **No connection while waiting.** Live streams and searches in Redis hold no open transaction.
- **Batches.** Workers claim up to 10 or 20 rows at once. The tracking gateway reads all changed orders with one query.
- **Small indexes** for open work, see [section 4](#indexes).

### Measured results

**Conditions:** one MacBook (Apple M2, 8 GB, on battery in low power mode) played everything at once: API, workers, databases and all simulated people.
There was no real network. One API process, 50,000 old orders in the database, measured on 27 December 2026.
**These measurements were made before restaurant timeouts and refunds were added, and were not repeated afterwards.**

| p50 / p95 / p99 in milliseconds | 3 orders/s, 500 riders | 6 orders/s, 1,000 riders |
|---|---:|---:|
| Place an order | 11 / 19 / 27 | 10 / 23 / 78 |
| Report a position | 1.6 / 2.9 / 5.4 | 1.2 / 2.8 / 18 |
| Accept an offer | 22 / 39 / 67 | 22 / 45 / 147 |
| From READY to the first offer | 168 / 254 / 273 | 178 / 266 / 298 |
| Requests per second | 227 | 451 |
| Failed requests | 0 | 0 |
| API, average share of one processor core | 39 % | 57 % |

| Other test | Result |
|---|---|
| Ten minutes at 3 orders per second | 1,750 of 1,750 orders delivered. The last third was as fast as the first |
| 1,024 live connections | A movement reached the customer within 128 ms (p95). One connection costs about 54 KiB |
| Correctness | 298 checks over 5,944 orders. No broken rule, not even under overload |
| Production containers limited to 2 cores, 20 demonstrations at once | 7,975 requests, none failed. 117 of 117 orders delivered |

Method, all numbers and the raw data: [final_performance_report.md](reports/final_performance_report.md),
[final_benchmark_results.json](reports/final_benchmark_results.json).

**What this does not prove:** a whole day of operation, or the speed of the public server. That one has not been load-tested.

### Bottlenecks

1. **The API process comes first.** Python uses one processor core per process. At **6 to 12 orders per second** that core was full, while the queues stayed
   empty and PostgreSQL still had room. That is 10 to 20 times the daily average.
2. **The first offer mostly waits for a pause.** The publisher looks for new events every 0.2 seconds. This explains most of the 168 ms. It was left
   as it is, because it does not matter for food that has just been cooked.
3. **Accepting an offer is the slowest change**, because it takes the most locks and checks. Correctness is worth these milliseconds.

### Future scaling (not implemented)

Only the first step was tried in a test. The others are proposals.

| Step | When | What has to change |
|---|---|---|
| 1. A second API process (`WEB_CONCURRENCY=2`) | One core is full | Nothing in the code. At 9 orders per second, it placed 95 of 100 orders within 49 ms. The in-memory limits then count per process |
| 2. More workers | Searches wait | Nothing in the code. Claims and the consumer group already divide the work |
| 3. PostgreSQL and Redis on their own machines | The server is full | Two addresses in the settings |
| 4. Several API servers behind a load balancer | One machine is not enough | Move the rate limits to Redis. With 20 connections per program, five programs reach PostgreSQL's limit of 100, so add a connection pooler such as PgBouncer |
| 5. Split by city | Many cities | One GEO index and one stream per city. Orders of different cities never compete |
| 6. Archive old orders | Tables grow over months | Partition `orders` and its history by month |

---

## 12. Deployment architecture

The public demonstration runs on **one Linux virtual machine at Microsoft Azure** with Docker Compose:
<https://tomato-live-tanuj.indiasouthcentral.cloudapp.azure.com>

```mermaid
flowchart TB
    visitor(["Visitor"])
    le["Let's Encrypt<br/>certificates"]

    subgraph azure["Azure virtual machine (Linux)"]
        certbot["Certbot"]
        subgraph compose["Docker Compose"]
            subgraph front["Network front"]
                web["web<br/>Nginx and the finished website"]
            end
            api["api<br/>FastAPI, one process"]
            subgraph back["Network back: no way in from or out to the internet"]
                publisher["publisher"]
                worker["worker"]
                pg[("postgres<br/>volume")]
                redis[("redis<br/>volume")]
            end
        end
    end

    visitor -->|"443 HTTPS, 80 only redirects"| web
    web --> api
    api --> pg
    api --> redis
    publisher --> pg
    publisher --> redis
    worker --> pg
    worker --> redis
    le <-->|"proves the domain, issues"| certbot
    certbot -->|"new certificate, reload"| web
```

- **One way in.** Only `web` has open ports. `api` is in both networks and connects them. PostgreSQL, Redis and the workers cannot be reached from the
  internet.
- **One image for all Python programs** ([Dockerfile](Dockerfile)): API, publisher, worker and migrations always have the same version.
- **HTTPS** with TLS 1.2 and 1.3. Port 80 only redirects and answers the check of Let's Encrypt.
- **Start sequence:** `check` refuses unsafe settings, then the databases start, then `migrate` updates the tables, then the programs start, and
  Nginx comes last. A wrong setting stops everything before a single byte is stored.
- **Supervision:** every container has a health check, a memory limit and limited logs. Docker starts a crashed one again. The workers renew a file with
  every heartbeat, and Docker looks at its age.

**State on 27 December 2026:** all eleven outside checks of [check_server.py](deploy/check_server.py) passed, and all six containers were healthy. Not
recorded on the public server: a trial of the certificate renewal, a restart of the machine, and a load test.
See [deployment_readiness.md](reports/deployment_readiness.md).

Step-by-step instructions, updates and backups: [deploy/README.md](deploy/README.md).

---

## 13. Reliability and failure handling

The times below were measured on an isolated copy on a laptop, with programs killed by `SIGKILL`, not on the public server.

| Failure | What happens | How it recovers | Measured |
|---|---|---|---|
| **Redis is down** | Orders, payments and status changes still work. Positions, accepting offers and new demonstrations answer 503. Tracking shows the status without a position | Events wait in the outbox, with growing pauses between attempts. Riders send their positions again | 6.5 s outage, no backlog after 7.1 s |
| **Redis loses its data** | Messages about ready orders are gone | The reconciler finds published events without a job after 60 s and creates the job. Riders send their positions again | One lost message: repaired after 61 s |
| **PostgreSQL is down** | Changes are refused with 503. No wrong answer and no half-saved order | The pool tests each connection before using it and replaces broken ones. Workers retry | 6.4 s outage, no backlog after 8.0 s |
| **Publisher crashes** | Its claimed events stay reserved | The lease ends after 30 s. An event may be sent twice, which changes nothing | 30 to 31 s |
| **Worker crashes** | The message stays pending, or the job stays claimed | Another worker, or the restarted one, takes over after 30 s | 30 to 31 s |
| **API restarts** | Live streams end | Browsers connect again by themselves and get a new snapshot | 0.6 s |
| **Change notice is lost** | The customer sees the change later | The regular check every 5 s | All notices cut: p95 492 instead of 114 ms, no change lost |
| **The same message or request arrives twice** | It is recognised | See [Idempotency](#idempotency) | One result each time |
| **Refund provider fails** | The refund stays `REFUND_PENDING` | Up to 10 attempts, then `REFUND_FAILED` and [retry_refunds.py](app/commands/retry_refunds.py) | A worker killed before recording: one refund |
| **A message or event is invalid** | It is set aside with a reason, and the others go on | A person looks at it | |

No order was lost in any of these tests. In 161 rounds in which three riders accepted the same order at once, there was exactly one winner each time.
Details: [final_test_report.md](reports/final_test_report.md).

**General rules**

- **Every step has a time limit**, so a frozen server cannot block a program forever.
- **Programs stop politely.** On `SIGTERM`, a worker finishes its current step and gives its other claims back.
- **`/health` and `/health/live` answer different questions.** The first: can the databases be used? The second: is the program running?
- **Redis writes to its disk every second** (append-only file) and refuses new data when its memory is full, instead of silently deleting work.
- **Backups:** [backup.sh](deploy/backup.sh) saves PostgreSQL. It has to be scheduled by the operator. Restoring was tested on the local copy.

---

## 14. Architectural decisions and trade-offs

Every decision has a price. This table names it.

| Decision | Alternative | Why | Price |
|---|---|---|---|
| PostgreSQL | MongoDB | See below | Scaling writes over several servers is harder |
| Redis for positions | PostGIS in PostgreSQL | 200 small writes per second that are worthless after 5 seconds do not belong into the main database | A second system that can fail |
| Redis Streams | Kafka, RabbitMQ | Redis is needed anyway, and one message per order is little traffic | Weaker durability, balanced by outbox and reconciler |
| SSE | WebSocket, polling | Data flows in one direction only | Requests need a separate channel, which is ordinary HTTP |
| FastAPI | Django, Node.js, Go | Async, with checks and documentation from types | One process uses one core |
| Transactional outbox | Send directly after the commit | A crash between commit and sending would lose the order | One more table and program, and about 0.1 s of delay |
| Modular backend with separate workers | Microservices, or everything in the API | See below | All programs are released together |
| Pessimistic locks | Optimistic locks with a version number | With many riders for one order, conflicts are normal, and waiting some milliseconds is simpler than repeating | Requests for the same order wait for each other |
| Counting active orders | A stored counter | A counter can become wrong. A count cannot | One small query more, on a tiny index |
| One server | Kubernetes, managed services | The load needs a fraction of one processor | If the server fails, everything fails |

### PostgreSQL versus MongoDB

The data is relational: an order belongs to a customer, a restaurant and a rider, and has offers, payments and a refund. The hard part is not storing
documents, but making **several changes together under contention**. Accepting one offer changes an order, a job and several offers, and depends on a count of
other orders.

MongoDB has transactions with several documents too, so it would not be impossible. But PostgreSQL fits better:

- With `SELECT … FOR UPDATE`, a second transaction **waits** and then sees the result. In MongoDB, a transaction with a write conflict is aborted and has to
  be repeated by the application.
- `SKIP LOCKED` turns an ordinary table into a safe work queue. The outbox, the jobs and the refunds need it.
- Foreign keys, and `CHECK` rules over several columns, protect the data even against our own mistakes.

MongoDB would be the better choice for documents with very different shapes, or for writes that have to be spread over many servers. Neither is the case
here.

### Why Redis, although it may forget

Because everything in it is either **temporary** (positions, heartbeats), **repeated by itself** (notices), or **also stored in PostgreSQL** (messages). That is
the rule for what may live there. Without Redis, the main database would have to take every position.

Is the stream really necessary? With a single worker, it could read the outbox table directly, and that would be simpler. The stream separates the
two: new kinds of readers can be added without touching the outbox, and it wakes the worker without a pause. This is a choice, not a necessity.

### Why SSE and not WebSocket

A customer who watches an order only listens. SSE is an ordinary HTTP answer that stays open, so tokens, status codes and Nginx work as usual. A
WebSocket is made for both directions, and would need its own handling of login, errors and heartbeats. Polling every second would be simple, but most
questions would be answered with "nothing new". A chat between customer and rider would be a reason to change this decision.

### Why a modular backend with separate workers

- **Not everything in the API:** searches and refunds must go on when no request arrives or while the API restarts. A slow search must not slow down requests.
- **Not microservices:** orders, offers and jobs change *in the same transaction*. Split over several services with databases of their own, the simple guarantee
  "both or neither" would become a distributed problem. For one small team and this load, that is effort without a benefit.
- **The middle way:** one code base with clear layers, three programs, one shared image. The parts are separated where they fail differently, and
  together where they must agree.

---

## 15. Current limitations and future improvements

### What is implemented

Everything in sections 1 to 13 exists in the code, except the table [Future scaling](#future-scaling-not-implemented). These parts are
**simulated**: customers, restaurants, riders, their movement, and the payment provider. No real money moves.

### Known limitations and proposed improvements

| Today | Proposed, **not implemented** |
|---|---|
| **One server.** If it fails, the service is down until it is back | A managed PostgreSQL with a standby, and a second API server |
| **No reassignment.** If an assigned rider disappears, the order stays with that rider | Notice silent riders with active orders, and release orders that were not picked up yet |
| **Riders cannot decline.** They can only let an offer expire. The status `REJECTED` exists in the table, but nothing uses it | A decline button that starts the next round at once |
| **`BUSY` cannot be set.** The search respects it, but no endpoint changes it | A switch "pause" for riders |
| **Customers cannot cancel**, and unpaid orders have no time limit | Cancellation before acceptance, and an end for unpaid orders |
| **The client sends the order total.** There is no menu | Menus and prices on the server |
| **Distance in a straight line** | Travel times from a routing service |
| **No registration or login.** Actors come from a demonstration, or from the evaluator API, which cannot be used in production | Accounts with login |
| **Tokens of ordinary actors cannot be taken back** before they expire (one day). Tokens of a demonstration can | Short tokens with a refresh token |
| **Only one payment event** (`payment.succeeded`), and simulated refunds | A real provider with failed payments and disputes |
| **Nobody is alerted.** The control center shows problems, but sends no message | Metrics, tracing and alerts |
| **Rate limits count per API process** | Counters in Redis |
| **Backups stay on the same server** and are not encrypted | Encrypted copies in another place |
| **Tests are started by hand** | A pipeline that runs them with every push |
| **Measured on one laptop for at most ten minutes**, before timeouts and refunds existed | Load tests with the current version, against a server, for a whole day |

---

## AI assistance

Tomato Live was developed with the help of an AI coding assistant, Claude Code by Anthropic. It worked from task descriptions written by the author, and helped
with code, tests, reports and documentation, including this document.

The running system contains no AI. Riders are chosen by fixed rules that can be read in the code: distance, presence, capacity and earlier offers.
