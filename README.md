# Tomato Live

**Every ready order finds its rider, and the customer watches it arrive.**

### ▶ [Open the live demo](https://tomato-live-tanuj.indiasouthcentral.cloudapp.azure.com)

Click **Start demo**. No account, access code or installation is needed.
The API can be read and tried in [Swagger UI](https://tomato-live-tanuj.indiasouthcentral.cloudapp.azure.com/docs).

Tomato Live is the heart of a food delivery service. It takes orders and payments, looks for riders near the
restaurant, makes sure that exactly one of them gets each order, and shows the customer every step live on a
map. It is built for one city with 50,000 orders a day.

[Quick demo](#quick-demo) · [Simulated or real?](#what-is-simulated-and-what-is-real) · [Problem](#the-problem) · [Architecture](#architecture) ·
[How it works](#how-an-order-travels) · [API](#api) · [Getting started](#getting-started) ·
[Performance](#performance) · [Reliability](#reliability) · [Security](#security) ·
[Limitations](#limitations) · [Architecture in depth](ARCHITECTURE.md) · [All details](docs/reference.md)

## Quick demo

*For judges: about five minutes, no credentials.*

Open the [live demo](https://tomato-live-tanuj.indiasouthcentral.cloudapp.azure.com) and click **Start demo**. You get
three customers, three restaurants and three riders of your own. Other visitors have theirs, and nobody sees the others.
Every page has a box **How to test** with the steps, the expected result and the next page.

| | Do this | You see | It shows |
|---|---|---|---|
| **1** | Click **Watch a complete delivery**, then **Start** (35 s) | One order goes from the customer to the front door. Every line is a real request, and every check compares an answer of the backend | All parts work together: payment, events, search, live tracking |
| **2** | Start **Three Riders, One Order** (5 s) | Three riders accept at the same moment. One gets the order, two get "409 Conflict" | An order never gets two riders |
| **3** | Open **Dispatch activity** in the menu | Payment, event, search, offers and winner, each with its time | Nothing is staged: this is read from the database |
| **4** | Start **Offer Expiration and Retry** (40 s) and look at the **Fleet map** meanwhile | Nobody answers for 30 real seconds. Then the system asks somebody else by itself | Work continues without anybody pressing a button |
| **5** | Play it yourself, see below | The rider moves on the customer's map | Live updates over an open connection |

**Play it yourself.** Open the portals in three browser windows, side by side:

1. **Rider:** choose *Demo Rider 1* and click *Start sending locations*.
2. **Customer:** click *Place order*, then *Pay*. No real money is involved.
3. **Restaurant:** choose the same restaurant, click *Accept order* within two minutes, then *Mark as ready*. Now the search begins.
4. **Rider:** click *Accept* before the 30 seconds are over, then *Ride to the restaurant* (about 15 s), *Mark as picked
   up*, *Ride to the customer* (up to a minute and a half) and *Mark as delivered*. You need not wait until the rider is there.
5. Watch the **Customer** window all the time: status and map change by themselves.

### Run the same demo on your own computer

You need [uv](https://docs.astral.sh/uv/getting-started/installation/),
[Docker](https://docs.docker.com/get-started/get-docker/) and [Node.js](https://nodejs.org) 22, 24 or 26. These commands
start a complete system of its own, with its own databases. It uses no settings and no data of yours:

```bash
uv sync
(cd frontend && npm ci && npm run build)
uv run python -m load_testing stack --env isolated
```

Then open <http://127.0.0.1:4200>. Ctrl+C stops everything. `uv run python -m load_testing down` also deletes its data.

## What is simulated, and what is real

The people and the money are simulated. The processing is not.

| Simulated | Processed by the real backend |
|---|---|
| Customers, restaurants and riders: created for each demo | Every click is an HTTP request, with the same login checks and rules as for any other client |
| Rider movement: the browser calculates positions along straight lines | Positions are stored in Redis, and the search for nearby riders uses them |
| The payment provider: no money moves | The payment message is signed, checked and recorded. Refunds are recorded and retried like real ones |
| The guided scenarios press the buttons for you | PostgreSQL locks decide who wins an order. The outbox, the dispatch worker, the 30-second offers and the live updates run as described below |

The page **Performance** shows stored results of earlier measurements, not live numbers of the public server.

## The problem

A delivery service in a big city has to answer one question again and again: *the food is ready, who brings it?* That
sounds simple, but many things happen at once:

- About **50,000 orders a day**, most of them in a few busy hours.
- Every rider reports a **location every 5 seconds**. A phone that is silent for 60 seconds counts as offline.
- Several riders may want **the same order at the same moment**, but only one may get it. No rider may carry more than
  three.
- Riders do not always answer. An offer ends after **30 seconds**, and the search must go on.
- Customers want to **see** what happens, without pressing "refresh".
- Computers crash. **A paid order must never be forgotten**, whatever fails.

## What it can do

| For | What they can do |
|---|---|
| **Customers** | Order, pay (simulated), and follow every status and the rider's position live |
| **Restaurants** | Accept paid orders in time or reject them with a reason, cook, and mark them as ready. That starts the search |
| **Riders** | Share a location, see offers with their remaining time, accept, pick up, deliver |
| **The dispatch team** | See the fleet, the orders, every decision and the state of the background programs |
| **Judges** | Play [twelve situations](#the-twelve-scenarios) at the push of a button, with real requests and checked results |

## Architecture

This is the short version. [ARCHITECTURE.md](ARCHITECTURE.md) explains the design in depth: layers, database, concurrency, failures, and the reasons and
trade-offs behind each decision.

```mermaid
flowchart TB
    subgraph WEB["Website: React"]
        P1["Customer · Restaurant · Rider"]
        P2["Dispatch Control Center"]
    end
    NG["Nginx<br/>HTTPS and limits, only on a public server"]
    API["FastAPI<br/>who are you, may you do this, change the order"]
    PG[("PostgreSQL<br/>the truth: orders, payments,<br/>offers, events, jobs")]
    PUB["Outbox publisher"]
    WRK["Dispatch worker"]
    RD[("Redis<br/>positions, messages,<br/>notifications")]

    WEB -->|"requests"| NG --> API
    API -.->|"live events (SSE)"| WEB
    API -->|"transactions and locks"| PG
    API -->|"positions of riders"| RD
    PG -->|"1. waiting events"| PUB
    PUB -->|"2. send"| RD
    RD -->|"3. order is ready"| WRK
    WRK -->|"4. who is near?"| RD
    WRK -->|"5. offers"| PG
    RD -.->|"something has changed"| API
```

Three programs share one code base: the **API** answers requests, the **outbox publisher** passes events on, and the
**dispatch worker** looks for riders. Each can crash and restart without the others.

**PostgreSQL knows the truth. Redis is fast, but may forget.** Everything that must not be lost is in PostgreSQL.
Redis holds what comes back by itself within seconds, such as the positions of the riders.

Inside the API, every request takes the same way, and each layer has one task:

`Route` (address) → `Controller` (translate) → `Service` (business rules) → `Repository` (database)

### Technology

| Part | Technology | Why |
|---|---|---|
| API | Python 3.12, FastAPI, Uvicorn | Handles many waiting connections in one process, and checks every input |
| Main database | PostgreSQL 16, SQLAlchemy 2 (async), Alembic | Transactions and row locks: the reason why two riders cannot win |
| Fast memory | Redis 8 | Finds nearby riders (GEO), passes messages on (Streams), notifies (Pub/Sub) |
| Website | React 19, TypeScript, Vite, Tailwind CSS, TanStack Query, Leaflet with OpenStreetMap | Strictly checked types, one place for all answers of the server, and a map without a fee |
| Tests | pytest, Vitest, Playwright, an own load generator | From a single rule up to a real browser and simulated traffic |
| Operation | Docker Compose, Nginx, Let's Encrypt | One server is enough |

## How an order travels

```mermaid
stateDiagram-v2
    [*] --> PLACED: the customer orders
    PLACED --> ACCEPTED: the restaurant accepts, only after the payment
    ACCEPTED --> READY: the food is ready, the search begins
    READY --> PICKED_UP: the assigned rider has the food
    PICKED_UP --> DELIVERED: the assigned rider is at the door
    PLACED --> CANCELLED: rejected, or not accepted within 120 s after the payment
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Payment and search have statuses of their own, because they can change while the food status stays the same. "A rider was
found" does not mean "the rider has the food". The database refuses combinations that make no sense, for example food
that was picked up without a rider. Every change is written into a history that nobody can edit through the API.

### If the restaurant does not accept: cancellation and refund

A payment starts a clock of 120 seconds (`RESTAURANT_ACCEPTANCE_TIMEOUT_SECONDS`). The deadline is stored in PostgreSQL. If the restaurant
rejects the order or lets the time pass, one transaction cancels the order **and** requests the refund, so no money can be forgotten. This is
the *Saga pattern*: a step that cannot be undone gets a second step that balances it. A worker then carries out the refund:
`SUCCEEDED → REFUND_PENDING → REFUNDED`. If the (simulated) payment system fails, it tries again, and after ten attempts it says
`REFUND_FAILED` and waits for a person. [More about it](docs/reference.md#acceptance-timeout-and-refunds)

### Dispatch: finding a rider

1. The restaurant marks the order as `READY`. Only now does the search begin.
2. The dispatch worker asks Redis for online riders within 3 km of the **restaurant**, nearest first, and leaves out those
   who are full or busy.
3. It makes **offers**. An offer is a question and not an assignment. It lasts 30 seconds. `DISPATCH_OFFER_BATCH_SIZE`
   says how many riders are asked at the same time: `1` is calm, `3` is fast.
4. The first valid acceptance wins. If nobody accepts, the next riders are asked, and later the same ones again. If nobody is
   suitable, the worker looks again after a pause. It never gives up, and the order stays `READY`.

[More about the dispatch worker](docs/reference.md#dispatch-worker)

### Transactional outbox: no order is forgotten

Saving an order in PostgreSQL and sending a message to Redis are two separate actions. If the program crashes between
them, the order would be "ready", but nobody would look for a rider.

So the API writes the message **into the same transaction** as the status, like a letter that is put into the tray for
outgoing mail in the same moment as it is noted in the book. Either both exist or neither. The **outbox publisher**
empties the tray. It crosses a letter off only after Redis has confirmed it. If it crashes in between, the letter is sent
twice, which does no harm: the database allows only one search per order.

If Redis loses a message that was already sent, the worker notices after about a minute that a ready order has no search, and starts one.
[More about the outbox](docs/reference.md#outbox-publisher)

### Redis GEO and presence: who is near, and awake?

Redis keeps the positions in an index that is made for the question "who is within 3 km of this point?". A second list
keeps the time of each rider's last message. Both are updated in one step. Whoever has been silent for 60 seconds gets no
more offers, without any message like "I am going offline": a phone without a signal cannot send one.
[More about rider locations](docs/reference.md#rider-locations)

### One order, one rider

Every acceptance runs in a PostgreSQL transaction, which first **locks the order**. A lock is like the single key to a room: the
second rider waits at the door, and then sees that the order is taken. They get "409 Conflict", with the reason. If the winner sends the same request
again, for example because the answer was lost, they get the same "200 OK" again.

As a second safety net, the database itself refuses a second accepted offer (a *unique index*). Even a mistake in our code could
not give an order to two riders. [The exact sequence of the locks](docs/reference.md#how-two-riders-cannot-both-win)

### Never more than three orders

A rider can accept two different orders at the same moment. These are two different order locks, so the transaction
also **locks the rider** and counts the open orders only after that. Without this second lock, both
requests could see "two of three" and both would add one.

### Live tracking with Server-Sent Events

The customer's browser opens one connection, and the server writes into it whenever something changes (**SSE**: like a radio
broadcast, only from the server to the listener). Between two events, a heartbeat every 15 seconds shows that the line is alive. After an
interruption, the browser connects again and first gets the complete current state.

Redis tells the API only *that* something has changed, and the API then reads the truth. As a safety net, it also looks
every 5 seconds by itself. So a lost notification only means a short delay.
[More about live tracking](docs/reference.md#live-tracking)

## Database

```mermaid
erDiagram
    customers ||--o{ orders : "places"
    restaurants ||--o{ orders : "receives"
    riders |o--o{ orders : "delivers"
    orders ||--o{ rider_offers : "is offered through"
    riders ||--o{ rider_offers : "receives"
    orders ||--o{ order_status_history : "records"
    orders ||--o{ payment_events : "is paid by"
    orders ||--o| refunds : "is refunded by"
    refunds ||--o{ refund_events : "records"
    orders ||--o{ outbox_events : "emits"
    outbox_events ||--o| dispatch_jobs : "starts"
    orders ||--o| dispatch_jobs : "is dispatched by"
    demo_sessions |o--o{ orders : "separates"

    orders {
        uuid id PK
        uuid rider_id FK "empty until assigned"
        varchar current_status
        varchar payment_status
        varchar dispatch_status
        varchar idempotency_key "unique per customer"
        uuid demo_session_id FK "empty: no demo"
    }
    rider_offers {
        uuid id PK
        varchar status "one ACCEPTED per order"
        timestamptz expires_at
    }
    outbox_events {
        uuid id PK
        timestamptz published_at "empty until Redis has it"
    }
    dispatch_jobs {
        uuid order_id FK "unique: one search per order"
        timestamptz finished_at
    }
```

| Table | Keeps |
|---|---|
| `orders` | The order with its three statuses |
| `order_status_history` | When each status began |
| `payment_events` | Every payment message, so that the same one never counts twice |
| `refunds`, `refund_events` | At most one refund per order, and every attempt |
| `outbox_events` | Messages for the dispatch worker, sent or not |
| `dispatch_jobs` | The search for a rider: which round, what comes next |
| `rider_offers` | Who was asked when, and what became of it |
| `customers`, `restaurants`, `riders` | The people and places |
| `demo_sessions` | Demonstrations. Customers, restaurants, riders and orders can belong to one |
| `rejected_messages` | Messages that nobody could read, for a person to look at |

[Every column](docs/reference.md#database) · [constraints and indexes, with their reasons as comments](app/models/)

## API

Swagger UI, where you can read and try every request, is at [/docs on the live server](https://tomato-live-tanuj.indiasouthcentral.cloudapp.azure.com/docs), and in the
website under "API documentation". On your own computer it is at <http://localhost:8000/docs>.

| Request | Who | Purpose |
|---|---|---|
| `POST /api/orders` | Customer | Place an order. The header `Idempotency-Key` makes repetitions safe |
| `GET /api/orders`, `GET /api/orders/{id}` | Everybody involved | Read orders |
| `GET /api/orders/{id}/track` | Customer | Follow an order live |
| `POST /api/orders/{id}/status` | Restaurant, rider | Next step in the life of an order |
| `POST /api/orders/{id}/reject` | Restaurant | Reject a paid order with a reason. Starts the refund |
| `POST /api/riders/{id}/location` | Rider | Report a position |
| `GET /api/riders/{id}`, `GET /api/riders/{id}/offers` | Rider | Own state, open offers |
| `POST /api/riders/{id}/offers/{offer_id}/accept` | Rider | Accept an offer |
| `POST /api/payments/webhook` | Payment provider | Signed payment message, see below |
| `POST /api/eval/actors` | Evaluators | Create test people with tokens. Never exists in production |
| `/api/demo/...`, `/api/operations/...` | Website | Demonstrations and control center |
| `GET /health`, `GET /health/live` | Monitoring | Is it usable? Is it running? |

People identify themselves with a signed token (JWT) in the header `Authorization: Bearer ...`. 401 means "we do not know who you
are", and 403 "we know, but you may not". [Every field, answer and example](docs/reference.md#endpoints)

### Payment webhook

The payment provider signs each message with a shared secret (HMAC-SHA256) in the header `X-Signature`. A wrong signature, an
old message or a wrong amount is refused, and a repeated one changes nothing.
[Format and examples](docs/reference.md#payment-webhook)

## Getting started

This is the setup for development, with your own `.env` file and data that stays. If you only want to look at the project, the
[quick demo](#quick-demo) is easier. Run every command in the project folder.

### 1. Install dependencies

```bash
uv sync
```

uv downloads Python 3.12 if you do not have it.

### 2. Create your environment file

```bash
cp .env.example .env
```

Open `.env` and replace every `change-me` with a different value of your own. `openssl rand -hex 24` creates one. For the website, also
change these two lines:

```bash
DEMO_MODE_ENABLED=true
DISPATCH_OFFER_BATCH_SIZE=3
```

The file explains every setting, and the other values are fine for the beginning. If port 5434 or 6379 is already in use, change
`POSTGRES_PORT` or `REDIS_PORT`. `PAYMENT_WEBHOOK_SECRET` is the public test value of the hackathon. Use another one anywhere else.

### 3. Start PostgreSQL and Redis

```bash
docker compose up -d --wait
```

### 4. Create the tables

```bash
uv run alembic upgrade head
```

Run this again whenever there are new migrations. It changes tables and does not delete data.

### 5. Start the backend

```bash
uv run uvicorn app.main:app --reload --timeout-graceful-shutdown 3
```

The API is at <http://localhost:8000>, Swagger UI at <http://localhost:8000/docs>. `--reload` restarts it when code changes.
`--timeout-graceful-shutdown 3` keeps open live connections from delaying a stop.

### 6. Start the outbox publisher

In a second terminal:

```bash
uv run python -m app.workers.outbox_publisher
```

### 7. Start the dispatch worker

In a third terminal:

```bash
uv run python -m app.workers.dispatch_worker
```

Without these two programs, orders can be placed, but nobody looks for a rider. The website says so.

### 8. Start the website

In a fourth terminal:

```bash
cd frontend
npm ci
npm run dev
```

Open <http://localhost:5173> and click **Start demo**. If the page says that the demo is switched off, set `DEMO_MODE_ENABLED=true` and
`DEMO_COOKIE_SECURE=false` in your `.env` and restart the backend.

**To stop:** Ctrl+C in each terminal, then `docker compose stop`. Your data stays.

## Using the website

| Page | Address | For |
|---|---|---|
| Landing page | `/` | Start and end a demo, state of the system |
| Customer Portal | `/customer` | Order, pay, follow live |
| Restaurant Portal | `/restaurant` | Accept and prepare orders |
| Rider Portal | `/rider` | Three simulated phones: positions, offers, deliveries |
| Dispatch Control Center | `/operations` | Overview, fleet map, orders, riders, activity, performance |
| Demo scenarios | `/operations/scenarios` | [Twelve situations](#the-twelve-scenarios) at the push of a button |

A demo lasts two hours and survives a reload. The riders are simulated by the browser tab, so keep it visible. No token
is stored in the browser. [More about the website](docs/reference.md#frontend)

### The twelve scenarios

Each one sends the same requests as the portals. PostgreSQL, Redis and the workers do the work, and the page checks their answers. Nothing
is shortened: if a rule says 30 seconds, the scenario waits for 30 seconds.

| Scenario | What happens | About |
|---|---|---|
| **Complete Delivery Journey** | One order from the click to the front door | 35 s |
| **Three Riders, One Order** | Three simultaneous acceptances, exactly one winner | 5 s |
| **Offer Expiration and Retry** | Nobody answers, and the search goes on by itself | 40 s |
| **Offline Rider Detection** | A phone goes silent and gets no more offers after 60 seconds | 65 s |
| **Rider Capacity Enforcement** | A rider with three orders is full, and the fourth goes to somebody else | 20 s |
| **Duplicate Order Protection** | The same order arrives several times and is created once | 2 s |
| **Nearby Rider Selection** | Only riders inside the search radius are asked | 5 s |
| **Restaurant Acceptance Timeout** | Nobody accepts a paid order. After the real two minutes it is cancelled and refunded | 125 s |
| **Restaurant Rejection and Refund** | The restaurant rejects a paid order. The customer gets the money back exactly once | 3 s |
| **Multiple Customers and Restaurants** | Three customers, three restaurants and four orders at once, without mixing anything up | 13 s |
| **Restaurant Acceptance Near Timeout** | Accepting just before, exactly at, and after the deadline. There is always one result only | 130 s |
| **Duplicate Refund Protection** | The same order is rejected five times at once. One refund | 7 s |

[How to use them, and what they cannot do](docs/reference.md#demo-scenarios)

## Performance

50,000 orders a day are **0.58 per second on average**. But nobody orders at four in the morning, so we assume 3 per second in the
busiest hour, and tested twice as much on top. One laptop (Apple M2, on battery in low power mode) played everything at once: the
server, both databases, up to 1,000 riders and their customers. 95 of 100 requests were at least this fast:

|  | 1 order per second | 3 per second | 6 per second |
|---|---:|---:|---:|
| Compared with the average of a day | 1.7 times | 5 times | 10 times |
| Riders, each with a position every 5 s | 100 | 500 | 1,000 |
| Requests per second | 47 | 227 | 451 |
| **Failed requests** | **0** | **0** | **0** |
| Place an order | 25 ms | 19 ms | 23 ms |
| Report a position | 5 ms | 3 ms | 3 ms |
| Accept an offer | 50 ms | 39 ms | 45 ms |
| From "ready" to the first offer | 244 ms | 254 ms | 266 ms |
| From the rider's report to the customer's map | 116 ms | 114 ms | 125 ms |
| Work of the API, in percent of one processor core | 18 % | 39 % | 57 % |
| **Broken business rules** | **0** | **0** | **0** |

- **The limit** lies between 6 and 12 orders per second for one API process, 10 to 20 times the average. A second process helps.
- **Ten minutes without a break:** 1,750 of 1,750 orders were delivered, and the last third was as fast as the first.
- **Live tracking:** 1,024 customers watched at the same time. One open connection costs about 54 KiB of memory.
- **What this does not prove:** 24 hours of operation, or the speed of a public server with another processor and a real network.

How it was measured, all results, and how to repeat it:
[reports/final_performance_report.md](reports/final_performance_report.md).

## Reliability

Every failure below was really caused, on an isolated copy of the system, while simulated people were ordering or at the worst possible moment.

| What was broken | What happened | Lost orders |
|---|---|---|
| Redis killed for 6.5 s | Orders were still accepted. Everything normal again 7.1 s after the return | 0 |
| PostgreSQL killed for 6.4 s | Requests got an error instead of a wrong answer. Everything normal again after 8.0 s | 0 |
| API restarted | All live connections were back after 0.6 s | 0 |
| All live messages interrupted | Customers got every change a little later | 0 |
| Publisher or dispatch worker killed in the worst moment | The next one continued after 30 s, when the reservation had ended. Always exactly one delivery | 0 |
| The message about a READY order deleted | Found and repaired after 61 s | 0 |

And when many people click at the same moment:

| Race | Result |
|---|---|
| Three riders accept the same order at once, 161 times | Always exactly one winner. The others get HTTP 409 |
| A rider with room for one order accepts up to three at once, while delivering another one | Never two active orders. All 60 orders got delivered, one after the other |
| Acceptance within 50 ms of the end of the offer | Either accepted or expired, never both |

Public visitors cannot start such failures. The page **Performance** shows the stored results. All details:
[reports/final_test_report.md](reports/final_test_report.md).

## Security

- **Every request is checked by the server:** who are you, may you do this, and is this order yours? A test runs through all
  32 routes with wrong, missing and foreign tokens.
- **Demonstrations never meet.** The server finds a visitor's demo through an HttpOnly cookie that no script can read. No address or
  parameter can name another one.
- **No secrets in the website:** no token is in its files, in an address or in the browser's storage.
- **Limits:** requests, orders and live connections per demo, new demos per network address and in total, and at most 64 KiB per request.
- **Production refuses weak settings:** default passwords, short secrets, debug output and the evaluator API stop the start.
- **Payments** need a valid signature, the right amount and a fresh timestamp. Each counts once.

[security_review.md](reports/security_review.md) lists the ten weaknesses that were found and fixed, with their tests, and what remains.

## Limitations

- **The public server was not load-tested.** It was checked from outside, but all speed and failure results come from a laptop.
- **One server.** If the machine fails, the service is down until it is back. There is a backup, but no second server that takes over.
- **Measured on one laptop**, with people who were simulated by a program on the same machine, for ten minutes at most. That does not prove
  24 hours of operation.
- **Payments are simulated**, and riders move in straight lines instead of along streets.
- **Customers cannot cancel** an order themselves. Only a rejection or the time limit of the restaurant cancels one. Unpaid orders have no time limit.
- **No alarm.** The control center shows a program that is silent, but nobody is woken up at night.
- With `APP_ENV=production`, the evaluator API does not exist. Evaluators need the local setup or a separate server.

## Deployment

The project runs on one Linux server at Microsoft Azure: <https://tomato-live-tanuj.indiasouthcentral.cloudapp.azure.com>.
`compose.production.yaml` starts Nginx, the API, both workers, PostgreSQL and Redis in containers of their own. Only Nginx can be reached from
the internet, with a trusted certificate from Let's Encrypt. A check refuses to start with unsafe settings.

- [deploy/README.md](deploy/README.md): step by step, from an empty server to the finished demo, with updates and backups
- [reports/deployment_readiness.md](reports/deployment_readiness.md): state of the deployment, what was tested, and what was not

## Tests

| What is tested | Command | Last result |
|---|---|---|
| Every business rule, with a real PostgreSQL and a real Redis | `uv run pytest` | 1,383 passed |
| Every page and message of the website, with a simulated backend | `cd frontend && npm test` | 373 passed |
| A real browser and the real system together | `cd frontend && npm run test:e2e` | 42 passed, with all twelve scenarios. Four more tests, which stop programs, last passed one release earlier |
| Programs killed at the worst moment | `uv run python -m load_testing crashes --env isolated` | Always exactly one delivery |
| Databases killed, connections cut, many people at once | the same with `outages` or `races` | No order lost, no rule broken |
| Style and types | `uvx ruff@0.17.8 check .` and `cd frontend && npm run lint && npm run typecheck` | No message |

These are the results of 27 December 2026, on a laptop. The automated tests were not run against the public server.

The backend tests need the containers of [step 3](#3-start-postgresql-and-redis), and create a database of their own beside your data. The
browser tests and the last tests need the isolated system: `uv run python -m load_testing up`. No test ever touches your data.

What was tested, what was found, and what was **not** tested: [reports/final_test_report.md](reports/final_test_report.md).

## Folder structure

```
app/                Backend
  routes/           Addresses and HTTP methods
  controllers/      Translate between HTTP and business logic
  services/         Business rules
  repositories/     PostgreSQL queries and Redis commands
  models/ schemas/  Tables; formats of requests and answers
  dependencies/     Reusable checks: who is asking, limits
  workers/          Outbox publisher and dispatch worker
  commands/         Tools: check the settings, delete old demonstrations
frontend/           Website, with unit tests (src/) and browser tests (e2e/)
migrations/         One file per change of the tables
tests/              Backend tests: unit/ needs nothing, integration/ needs PostgreSQL and Redis
load_testing/       Simulated traffic, failure tests, and the isolated copy of the system
deploy/             Runbook and scripts for a public server
reports/            Measured results
docs/reference.md   Every endpoint and every command in detail
```

## More

| Document | Content |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | How the system is built and why, with diagrams, decisions and trade-offs |
| [docs/reference.md](docs/reference.md) | Every endpoint and command, with examples to try. Settings are explained in [.env.example](.env.example) |
| [final_performance_report.md](reports/final_performance_report.md) | All measurements, and how they were made |
| [final_test_report.md](reports/final_test_report.md) | What was tested, and what was not |
| [security_review.md](reports/security_review.md) | Weaknesses, corrections, remaining risks |
| [requirements_audit.md](reports/requirements_audit.md) | Each requirement, where it is implemented, which test proves it |
| [deployment_readiness.md](reports/deployment_readiness.md) | The Azure deployment: state, checks, open points |
