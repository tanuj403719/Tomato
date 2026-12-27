# Tomato Live: reference

Every endpoint and every command in detail. The [README](../README.md) gives the overview. The reasons
behind a rule are written as comments beside the code. Every setting is explained in
[.env.example](../.env.example), and those that belong to a chapter are also listed there.

**API:** [Endpoints](#endpoints) · [Authentication](#authentication) · [Evaluator API](#evaluator-api) ·
[Orders](#orders) · [Payment webhook](#payment-webhook) · [Rider locations](#rider-locations) ·
[Accepting offers](#accepting-offers) · [Live tracking](#live-tracking) · [Limits](#limits)

**Demonstrations:** [Demo mode](#demo-mode) · [Demo scenarios](#demo-scenarios) ·
[Dispatch Control Center](#dispatch-control-center) · [Deleting old demonstrations](#deleting-old-demonstrations)

**Inside:** [Outbox publisher](#outbox-publisher) · [Dispatch worker](#dispatch-worker) · [Database](#database) ·
[Frontend](#frontend)

**Working on it:** [Tests](#tests) · [Load testing](#load-testing) · [Docker commands](#docker-commands) ·
[Running it on a public server](../deploy/README.md)

Run all commands in the project folder, unless something else is said.

## Endpoints

The API runs at <http://localhost:8000>. Swagger UI is at <http://localhost:8000/docs>, and in the website under
"API documentation" at the bottom of each page. There you can read every request and answer, and try them out.

Every endpoint can also answer 413 if the request is larger than 64 KiB, and requests of a demonstration can be answered
with 429, see [Limits](#limits).

| Endpoint | Purpose | Response |
|---|---|---|
| `GET /` | Welcome message | 200 |
| `GET /health` | Readiness: are PostgreSQL and Redis usable? It says nothing about the [background programs](#are-the-workers-alive) | 200, or 503 if either is not |
| `GET /health/live` | Liveness: is the application running? | 200, regardless of the databases |
| `POST /api/eval/actors` | Create test actors and tokens | See [Evaluator API](#evaluator-api) |
| `POST /api/orders` | Place an order | See [Orders](#orders) |
| `GET /api/orders` | List your orders | See [Orders](#list-your-orders-get-apiorders) |
| `GET /api/orders/{order_id}` | Read an order | See [Orders](#orders) |
| `GET /api/orders/{order_id}/track` | Follow an order live | See [Live tracking](#live-tracking) |
| `POST /api/orders/{order_id}/status` | Accept, prepare, pick up or deliver an order | See [Orders](#change-the-status-post-apiordersorder_idstatus) |
| `POST /api/orders/{order_id}/reject` | Reject a paid order | See [Timeout and refunds](#acceptance-timeout-and-refunds) |
| `POST /api/riders/{rider_id}/location` | Report a rider's location | See [Rider locations](#rider-locations) |
| `GET /api/riders/{rider_id}` | A rider's capacity, and whether they are online | See [Rider locations](#read-a-riders-state-get-apiridersrider_id) |
| `GET /api/riders/{rider_id}/offers` | See the orders a rider can accept | See [Dispatch worker](#see-your-offers-get-apiridersrider_idoffers) |
| `POST /api/riders/{rider_id}/offers/{offer_id}/accept` | Accept an offer | See [Accepting offers](#accepting-offers) |
| `POST /api/payments/webhook` | Receive a signed payment event | See [Payment webhook](#payment-webhook) |
| `POST`, `GET`, `DELETE /api/demo/session` | Start, read or end a demonstration | See [Demo mode](#demo-mode) |
| `GET /api/demo/restaurants` | List the restaurants of the demonstration | See [Demo mode](#demo-mode) |
| `POST /api/demo/orders/{order_id}/payment` | Pay with simulated money | See [Demo mode](#demo-mode) |
| `GET /api/demo/operations/...` | See your own demonstration from above | See [Control center](#endpoints-of-the-control-center) |
| `POST`, `DELETE /api/operations/session`, `GET /api/operations/system` | Queues of the whole system, only for operators | See [Control center](#endpoints-of-the-control-center) |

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
`false` when missing, and `true` in `.env.example` for local use. With
`APP_ENV=production`, the application refuses to start while it is `true`.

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

## Demo mode

The website needs actors: somebody who orders, a restaurant that cooks, and riders. Demo mode creates
them for every visitor who clicks **Start demo**. No code is needed, and [limits](#limits) protect the server. It is
**off by default**.

### Turn it on

Add this to `.env` and restart the backend:

```bash
DEMO_MODE_ENABLED=true
DEMO_COOKIE_SECURE=false    # Only for local development over http://
```

Without the last line, some browsers do not store the cookie on `http://localhost`, and the visitor
seems to have no session.

| Setting | Default | Meaning |
|---|---|---|
| `DEMO_MODE_ENABLED` | `false` | Adds the endpoints below. Otherwise they answer 404 |
| `DEMO_COOKIE_SECURE` | `true` | Sends the cookie only over HTTPS. Must be `true` in production |
| `DEMO_SESSION_LIFETIME_SECONDS` | 7200 | A session ends after this time, however much it is used |
| `DEMO_TOKEN_LIFETIME_SECONDS` | 900 | Lifetime of the tokens. The website fetches new ones |
| `DEMO_MAX_ACTIVE_SESSIONS` | 5 | Sessions at the same time |
| `DEMO_MAX_NEW_SESSIONS_PER_HOUR` | 20 | New sessions of all visitors together |
| `DEMO_MAX_ATTEMPTS`, `DEMO_ATTEMPT_WINDOW_SECONDS` | 10 in 600 s | New sessions per network address. Continuing a running one does not count |
| `DEMO_LATITUDE`, `DEMO_LONGITUDE` | 28.61, 77.03 | Centre of the demonstration |

What one demonstration may do is under [Limits](#limits).

### Endpoints

Requests that change something need the header `X-Demo-Request` with any value. It protects against
other websites, see [Security of the demo](#security-of-the-demo).

| Endpoint | Purpose | Answers |
|---|---|---|
| `POST /api/demo/session` | Start | 201 new, 200 already running, 403 missing header, 429 too many new sessions, 503 all places taken |
| `GET /api/demo/session` | Read the session and get new tokens | 200, with `"session": null` if there is none |
| `DELETE /api/demo/session` | End | 204, also without a session |
| `GET /api/demo/restaurants` | Restaurants of this session | 200, 401 without a session |
| `POST /api/demo/orders/{order_id}/payment` | Pay with simulated money. Also needs the customer's token | 200 with the order, 401, 403 for somebody else's order, 404, 409 if cancelled |

`POST /api/demo/session` has no body and returns, together with the cookie:

```json
{
  "id": "0b0c1a52-5d1c-4c39-9b0e-0b6a3e5f7c11",
  "expires_in_seconds": 7200,
  "tokens_expire_in_seconds": 900,
  "customer": { "id": "6b796ff5-b55f-4608-bcb8-021118598748", "token": "..." },
  "restaurant": { "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "token": "..." },
  "riders": [{ "id": "...", "token": "...", "name": "Demo Rider 1", "capacity": 3 }],
  "location": { "lat": 28.61, "lng": 77.03 }
}
```

(There are always three riders; the example is shortened. Each token works only for its own rider.)

`GET /api/demo/session` wraps the same object: `{"session": {...}}`. The payment has **no body**: the
server takes the amount from the order, signs a payment event and hands it to the same code that
handles the [payment webhook](#payment-webhook).

### Try it with curl

This creates a customer, a restaurant, three riders and an order in your development database.

```bash
API=http://localhost:8000
JAR=$(mktemp)      # curl keeps the cookie in this temporary file

# 1. Start. Then again: 200 instead of 201, with the same actors
start_demo() {
  curl -s -b "$JAR" -c "$JAR" -X POST $API/api/demo/session -H "X-Demo-Request: 1" "$@"
}
DEMO=$(start_demo)
start_demo -o /dev/null -w 'HTTP %{http_code}\n'      # HTTP 200
CUSTOMER=$(jq -r .customer.token <<< "$DEMO")
RESTAURANT=$(jq -r .restaurant.token <<< "$DEMO")
RESTAURANT_ID=$(jq -r .restaurant.id <<< "$DEMO")

# 2. Order, then pay without naming an amount
ORDER_ID=$(curl -s -X POST $API/api/orders -H "Authorization: Bearer $CUSTOMER" \
  -H "Idempotency-Key: $(uuidgen)" -H "Content-Type: application/json" \
  -d "{\"restaurant_id\": \"$RESTAURANT_ID\", \"delivery_address\": \"221 Sector 3, Dwarka\", \"delivery_location\": {\"lat\": 28.6, \"lng\": 77.04}, \"total\": 349.5}" | jq -r .id)
curl -s -b "$JAR" -X POST $API/api/demo/orders/$ORDER_ID/payment -H "X-Demo-Request: 1" \
  -H "Authorization: Bearer $CUSTOMER" | jq '{status, payment_status}'   # PLACED, SUCCEEDED

# 3. The restaurant sees the paid order
curl -s "$API/api/orders?status=PLACED&limit=5" -H "Authorization: Bearer $RESTAURANT" \
  | jq '.orders[] | {id, payment_status}'

# 4. End
curl -s -o /dev/null -w 'HTTP %{http_code}\n' -b "$JAR" -c "$JAR" -X DELETE \
  $API/api/demo/session -H "X-Demo-Request: 1"          # HTTP 204
rm "$JAR"
```

### Life of a session

1. No limit is reached and there is a free place: PostgreSQL gets the session, one customer, one restaurant and
   three riders. Redis stores the way from the cookie to the session, and the browser receives the cookie.
2. Starting again in the same browser returns the same session. Nothing new is created.
3. While the session lasts, the website fetches new tokens before the old ones expire.
4. After two hours, or after "End demo", the session is over. All of its tokens are refused at once, live
   connections are closed, open searches for riders end, and the positions of its riders are deleted from Redis.

Actors and orders stay in PostgreSQL after the end. If Redis loses its data, all visitors have to start again.

### Deleting old demonstrations

Nothing is ever deleted automatically. This command shows what could be deleted, and changes nothing (a *dry run*):

```bash
uv run python -m app.commands.clean_demos
```

With `--apply`, it deletes the records of demonstrations that ended more than `DEMO_RETENTION_DAYS` (7) days ago, the
oldest first, at most 200 in one run (`--limit N`). This time is called the *retention*.

- Every record of a demonstration names it in `demo_session_id`, or belongs to an order that does. Records without a
  demonstration, such as actors of the [Evaluator API](#evaluator-api) and their orders, are **never** touched.
- Each demonstration is deleted in one transaction, from the outside to the inside: offers, jobs, events, payments and
  history first, then orders, then the actors, then the session. The *foreign keys* of PostgreSQL refuse any other
  sequence, and they refuse to delete something that another record still needs. Then this demonstration stays complete.
- A demonstration with an event that waits to be sent, or with an unfinished search, is left alone.
- Two cleanups at the same time do not disturb each other, and neither do running orders.

### Two demonstrations never meet

All demonstrations happen in the same area, and riders are searched for by distance. Without a border, a rider
of one judge would get the orders of another. So every customer, restaurant, rider and order has a **scope**:
the column `demo_session_id`. Empty means ordinary traffic, such as that of the
[Evaluator API](#evaluator-api).

```mermaid
flowchart LR
    subgraph A[Demo A]
      CA[Customer] --> OA[Order A]
      RA[Riders]
    end
    subgraph B[Demo B]
      CB[Customer] --> OB[Order B]
      RB[Riders]
    end
    subgraph N[Ordinary traffic]
      ON[Orders]
      RN[Riders]
    end
    OA --> D[Dispatch worker]
    OB --> D
    ON --> D
    D -->|"searches only in the positions of A"| RA
    D -->|"only in B"| RB
    D -->|"only in the ordinary ones"| RN
```

- **Where the scope comes from:** from the customer's row in PostgreSQL. No header, no field of a request and no
  setting of the browser can choose it.
- **Positions:** each demonstration has its own set in Redis (`tomato:demo-riders:<session>:geo`). A search in one
  cannot find anybody from another.
- **Checked again:** the worker compares the scope in PostgreSQL before it makes an offer, and once more, under a lock,
  when a rider accepts.
- **Old demo data** from before this change has no scope. Nobody guessed its session. It counts as ordinary traffic and
  never appears in a new demonstration. Start a new one instead.

### Security of the demo

- **It is not a user registration.** Everybody who opens the website may play, but only with actors and orders of their own.
- The session's secret is only in an HttpOnly cookie, which JavaScript cannot read. Redis stores only its
  SHA-256 hash. The tokens are only in the memory of the page, never in `localStorage` or in an address.
- `SameSite=Strict` and the header `X-Demo-Request` keep other websites from acting for a visitor.
- After "End demo", all tokens of the session are refused. The backend looks up the session for each request of a
  demo actor. Tokens of ordinary actors need no such question.
- Two demonstrations are separate, see [above](#two-demonstrations-never-meet).
- New sessions are counted per network address, so one visitor cannot start any number of them. Behind a proxy, such as
  the one of Vite, all visitors seem to have the same address and share one limit. On a public server, `TRUSTED_PROXIES`
  tells the API which proxy may name the real one, see [Limits](#limits).

## Demo scenarios

The page **Demo scenarios** of the control center (<http://localhost:5173/operations/scenarios>) plays twelve situations at the push of a
button. Everything in them is real: the page sends the same requests as the portals, with the tokens of your own customers, restaurants and
riders. PostgreSQL, Redis and the workers do the work, and the page checks their answers. If an answer is wrong, the scenario fails and
shows what the backend has really said.

| Scenario | What you see | Takes about |
|---|---|---|
| **Complete Delivery Journey** | One order from the click to the front door, through every part of the system | 35 s |
| **Three Riders, One Order** | Three riders accept at the same moment. Exactly one gets the order, two get HTTP 409 | 5 s |
| **Offer Expiration and Retry** | Nobody answers for 30 real seconds. The offer expires, and the search goes on by itself | 40 s |
| **Offline Rider Detection** | A phone goes silent. After 60 real seconds, dispatch no longer asks this rider | 65 s |
| **Rider Capacity Enforcement** | A rider with three orders is full. The fourth goes to somebody else | 20 s |
| **Duplicate Order Protection** | The same order arrives several times, also at the same moment. It is created once | 2 s |
| **Nearby Rider Selection** | Three riders at three distances. Only those inside the search radius are asked | 5 s |
| **Restaurant Acceptance Timeout** | Nobody accepts a paid order. After the real two minutes it is cancelled and refunded | 125 s |
| **Restaurant Rejection and Refund** | The restaurant rejects a paid order. The customer gets the money back exactly once | 3 s |
| **Multiple Customers and Restaurants** | Three customers, three restaurants and four orders at once, without mixing anything up | 13 s |
| **Restaurant Acceptance Near Timeout** | Accepting just before, exactly at, and after the deadline. There is always one result only | 130 s |
| **Duplicate Refund Protection** | The same order is rejected five times at once. One refund | 7 s |

The times were measured in Chromium with the whole system on one laptop (Apple M2). Nothing is shortened: if a rule says 30 seconds, the
scenario waits for 30 seconds.

### How to use it

1. Start a demo, or click **Watch a complete delivery** on the landing page.
2. Click **Start** on a card. The run appears at the top: every step, every check, and under "real requests" what was sent and answered.
3. Meanwhile you can open other pages in the same tab, for example the fleet map. A bar at the top leads back to the run.
4. At the end, "What you have just seen" explains the idea. The links show the same order in the control center and in the customer portal.

### Good to know

- **One at a time.** Only one scenario of a demo can run, also if you open a second tab. Two of them would take each other's riders away.
- **Cancel** stops all further steps. What the backend has already stored stays stored, as in real life. If an order is left over, the page
  offers **Finish the open orders**, which delivers it properly.
- **A reload ends the run**, because the browser tab plays the phones. The page tells you what was left behind.
- **Keep the tab visible.** Browsers slow down hidden tabs, and a phone that sends too rarely counts as offline.
- **Preconditions** are checked first, for example that both workers are running. If one of them is not true, nothing is changed.
- For **Three Riders, One Order**, all three riders must be asked at once: set `DISPATCH_OFFER_BATCH_SIZE=3` in `.env` and restart the
  worker. With another value, the scenario stops and says so.

Killing Redis or a worker is not possible here, because all visitors share these programs. The lower half of the page shows the results of
such tests, which were made on an isolated copy. They are labelled "Historical result" and come from `reports/final_benchmark_results.json`.

### Try it without touching your own data

This starts a complete second system with its own database, its own Redis, both workers and the built website. All settings are right for the
scenarios, and `.env` is not read:

```bash
(cd frontend && npm run build)
uv run python -m load_testing stack --env isolated
```

Open <http://127.0.0.1:4200> and click **Start demo**. Ctrl+C stops it. `uv run python -m load_testing down` deletes its data.

## Dispatch Control Center

`/operations` on the website shows a demonstration from above. It only looks: nobody can accept, cancel or
assign anything there. Every number comes from PostgreSQL or Redis at the moment of the question, and each tile says what
exactly it counts.

```mermaid
flowchart LR
    B[Browser<br>TanStack Query, asks every 5 s]
    B -->|cookie of the demo| D["/api/demo/operations/..."]
    B -->|cookie of an operator| O["/api/operations/system"]
    subgraph API[FastAPI]
      D --> S[OperationsService<br>only this demo]
      D --> M[SystemMonitor<br>shared for 5 s]
      O --> M
    end
    S --> P[(PostgreSQL<br>orders, offers, events, jobs)]
    S --> R[(Redis<br>positions of this demo)]
    M --> P
    M --> H[(Redis<br>stream, heartbeats)]
    W1[Outbox publisher] -.->|every 5 s| H
    W2[Dispatch worker] -.->|every 5 s| H
```

### Who may see what

| | A visitor of a demonstration | An operator |
|---|---|---|
| Needs | The cookie of the demo session | The operator code, once |
| Sees | Riders, orders, offers and events **of this one session**, and whether the workers are alive | The queues of **all** users together, and each worker process. No names, addresses or order IDs |
| Exists if | `DEMO_MODE_ENABLED=true` | `OPERATIONS_MODE_ENABLED=true` |

Three different questions are answered one after the other:

1. **Who are you?** (authentication) The secret in the cookie, which JavaScript cannot read.
2. **May you do this?** (authorization) A session opens the first group of addresses, an operator's cookie the second one. Neither
   opens the other. The token of a customer, a restaurant or a rider opens none of them.
3. **Whose data?** (scope) The server finds the session through the cookie and puts its ID into every query. No address, header or
   parameter can name another one, so there is nothing to try out. An order of somebody else gets the same 404 as an order
   that does not exist.

Answers may not be stored by the browser or a proxy (`Cache-Control: no-store`). The header `X-Demo-Session` of an answer names
the session it belongs to. All tabs share one cookie, so a tab notices at once if another one has started a new demonstration, and never mixes
the two. The header is only an answer: the server never reads it.

### Endpoints of the control center

For visitors. All are `GET`, below `/api/demo/operations`, and answer 401 without a session:

| Endpoint | Answer |
|---|---|
| `/overview` | Riders online, places, orders by status, open offers, and how far the events are |
| `/riders` | Each rider: position, presence, capacity, orders, open offers |
| `/orders?status=&dispatch_status=&limit=&cursor=` | Orders, newest first. A filter can be repeated for several values |
| `/orders/{order_id}` | One order: history, event, search and all offers. 404 if it is not in your demonstration |
| `/activity?kind=&order_id=&limit=&cursor=` | What happened, newest first |
| `/metrics` | How long the steps of your own orders took: number, shortest, median, longest |
| `/workers` | State of the publisher and the dispatch worker, without details |

For operators, below `/api/operations`. All three answer 404 as long as the operator mode is off:

| Endpoint | Answer |
|---|---|
| `POST /session` with `{"access_code": "..."}` | 200 and the cookie, 403 wrong code or missing header `X-Demo-Request`, 429 too many attempts, 503 without Redis |
| `DELETE /session` | 204. Removes the cookie |
| `GET /system` | Queues and worker processes. 401 if nobody is signed in. A part that cannot be read is `null` |

To turn the second group on, add this to `.env` and restart the backend:

```bash
OPERATIONS_MODE_ENABLED=true
OPERATIONS_ACCESS_CODE=...        # At least 16 characters. For example: openssl rand -hex 16
OPERATIONS_COOKIE_SECURE=false    # Only for local development over http://
```

Then open **Performance**, click **Open operator view** and enter the code. After 30 minutes (`OPERATIONS_SESSION_LIFETIME_SECONDS`) it is
needed again. The proof in the cookie is signed and needs neither PostgreSQL nor Redis, so somebody who is already signed in can still look when
one of them is down. Signing in needs Redis, because the attempts are counted there.

### Are the workers alive?

`GET /health` asks PostgreSQL and Redis. The two background programs have no address that could be asked. So they report by themselves:
every 5 seconds, each process writes a small message into Redis that Redis deletes after 20 seconds (its **TTL**, "time to live"). Such a
regular sign of life is called a **heartbeat**.

| State | What we know |
|---|---|
| Running | Reports arrive, and no part of the program has a problem |
| Running with errors | Reports arrive, but they say that something fails, or that one loop has made no progress for two minutes longer than planned |
| Stopped | The program has said goodbye, for example after Ctrl+C |
| No heartbeat | The reports ended without a goodbye: it crashed, is frozen, or cannot reach Redis |
| Not seen today | No such program has reported within the last day |
| Unknown | Redis cannot be asked. The program may be perfectly well |

- **Process and kind:** you can start several dispatch workers. Each process has a name of its own. The kind counts as running as long as one
  process works, so a restart does not look like a failure.
- **Alive is not the same as useful.** "Last success" is the last round of work without an error, even if there was nothing to do. A program that
  reports but has no success for a long time is stuck.
- **Liveness and readiness:** liveness asks "does the program run at all?", readiness asks "can it do its work right now?". For the API these are
  `/health/live` and `/health`. For a worker, the heartbeat is the first, and its problems and last success are the second.
- Reporting never disturbs the work: it is a task of its own with a limit of two seconds, and a failure is only noted in the log.

| Setting | Default | Meaning |
|---|---|---|
| `WORKER_HEARTBEAT_INTERVAL_SECONDS` | 5 | Pause between two reports |
| `WORKER_HEARTBEAT_TTL_SECONDS` | 20 | A worker without a report for this long is silent. At least twice the interval |
| `SYSTEM_METRICS_MAX_AGE_SECONDS` | 5 | For this long, all callers get the same answer about workers and queues |
| `OPERATIONS_MAX_ATTEMPTS`, `OPERATIONS_ATTEMPT_WINDOW_SECONDS` | 5 in 600 s | Wrong operator codes per network address. Right ones do not count |

### What the numbers mean

**Live**, from your own demonstration:

| Number | Exactly |
|---|---|
| Riders online | Riders who sent a location within the last 60 seconds |
| Active orders | Neither delivered nor cancelled |
| Awaiting a rider | The food is READY, and nobody has accepted yet |
| Open offers | Offers that a rider can accept at this moment. Expired ones do not count, even before the worker has closed them |
| Places taken | Orders that riders carry now, out of three places per rider |
| Speed of your orders | Difference between two times of PostgreSQL. There are no percentiles: with six orders, "the 99th percentile" would only be the largest one |

**Queues**, only for operators. Five numbers that are easily confused:

| Number | Question | Normal |
|---|---|---|
| Outbox: waiting | Which events has the publisher not sent to Redis yet? | 0, or a few for a moment |
| Stream: not received (*lag*) | Which messages has no dispatch worker taken yet? | 0, or a few for a moment |
| Stream: not confirmed (*pending*) | Which messages did a worker take, but not finish? | A few. If it stays, a worker has crashed, and another one takes over |
| Stream: length | How many messages does the stream contain, **finished ones included**? | Grows to about 10,000 (`DISPATCH_STREAM_MAX_LENGTH`). A large number is no problem |
| Dispatch jobs: due | Which searches should happen right now? | Close to 0. Unfinished jobs mostly wait for the answer of a rider |

**Historical:** "Earlier load tests" shows results from the [final performance report](../reports/final_performance_report.md), with date and
computer, and always says that it is not live. **Throughput** is how much was done per second. **Latency** is how long one request took.
**p95 = 27 ms** means that 95 of 100 requests took at most 27 ms, so it also shows the slow ones that an average hides.

These tests ran on one laptop, which also played all customers and riders, and there was no real network. So they show what gives way first,
and not how fast a real server would be. The report lists [all limitations](../reports/final_performance_report.md#limitations). Nobody types the
numbers by hand. This command copies them, and a test compares the copy with the source:

```bash
uv run python -m load_testing.website
```

### Why the page asks again instead of keeping a connection open

The customer's page gets every position [live](#live-tracking) through Server-Sent Events, because a few seconds matter there. The control center
asks every 5 seconds (workers: 10, durations: 15). The reasons:

- Riders report every 5 seconds, so asking more often would not show more.
- The page shows sums of many rows. A connection would need a message for each change of anything, and code that keeps the sums right.
- A lost answer repairs itself with the next question.

The price is a delay of up to 5 seconds and questions that sometimes change nothing. The page keeps the price low: it never sends a second
question before the first is answered, asks nothing in a hidden tab, and stops for finished orders and after the end of the session.

### If something is down

A number that nobody knows is never shown as 0.

| What is down | What a visitor sees | What an operator sees |
|---|---|---|
| Dispatch worker crashed | "No heartbeat" after 15 to 35 seconds. Everything else stays "Up". New orders wait, and nothing is lost | The process, its last heartbeat, and a growing "not received" |
| Outbox publisher stopped | "Stopped" within 15 seconds. The events wait in the outbox | "Outbox: waiting" grows |
| Redis | "This is out of date" with the last known numbers, "Redis: Down", workers "Unknown". The connection from the cookie to the session is stored in Redis, so without it the server cannot know whose numbers to show | The numbers of PostgreSQL. The stream is "Unavailable" |
| PostgreSQL | The same, with "PostgreSQL: Down" | The numbers of Redis. Outbox and jobs are "Unavailable" |

All of this was tried with real outages. Afterwards, everything continued without a restart. The times vary, because a report is up to 5 seconds
old when a program dies, and the page asks for the workers every 10 seconds.

### What watching costs

Measured on one laptop with the load test profile `peak`: 3 orders per second, 500 riders, 100 live streams. "Ten people watch" means ten
open control centers of five demonstrations and one operator, together about 9 questions per second. Each number is the average of two
runs of 40 seconds:

| | Before the control center existed | Nobody watches | Ten people watch |
|---|---|---|---|
| Place an order, p95 | 14.7 ms | 15.5 ms | 14.1 ms |
| Report a location, p95 | 2.8 ms | 2.5 ms | 2.5 ms |
| Read an order, p95 | 5.8 ms | 5.3 ms | 6.7 ms |
| READY to first offer, p95 | 242 ms | 239 ms | 233 ms |
| Processor time of the API (100 % is one core) | 36 % | 34 % | 33 % |
| Processor time of PostgreSQL | 6.5 % | 7.8 % | 8.6 % |
| Memory of PostgreSQL | 249 MiB | 249 MiB | 277 MiB |
| Lost orders, broken rules | 0 | 0 | 0 |

The dispatch did not become slower: most differences are as large as those between two runs of the same version. What ten people do cost is
about 2 percentage points of one processor core and 28 MiB of memory in PostgreSQL, and reading a single order took about 1 ms longer. Two short runs can only
show large effects, so this is no proof for a city with a thousand watchers.

Every query for a demonstration starts from an index. With 50,000 orders in the database, PostgreSQL needs less than 0.3 ms for each page of a demonstration with ten
orders, and at most 8.3 ms (the timeline) for one with 610.

### Try it

You need the four terminals of [Try the whole flow](#try-the-whole-flow).

1. Start a demo and click **Open Dispatch Control Center**, best in a window of its own. It shows 0 of 3 riders online.
2. In the rider portal, click **Start sending locations** for all three riders. Within 5 seconds each, they are online and on the map.
3. Place an order, pay, accept it in the restaurant and mark it as ready. The timeline shows each step and which part of the system did it.
4. Accept with one rider. The page of the order shows who got it, and that the offers of the others were cancelled. "Places taken" is 1 of 9.
5. Deliver it. "Delivered" is 1, and the place is free again. **Performance** shows how long each step took.
6. Stop the dispatch worker with Ctrl+C: "Stopped" within 15 seconds. Start it again. Then let it crash, from another terminal:
   `pkill -9 -f app.workers.dispatch_worker`. After 15 to 35 seconds, the page says "No heartbeat". Start it again: it catches up on waiting orders.
7. Start a second demo in a private window. It shows nothing of the first. Copy the address of an order of the first one: "Order not found".

### What the control center does not show

- The timeline covers the newest 500 orders of a session, the durations the newest 200, and the map 50 open orders.
- The time at which an offer was cancelled is not stored. The timeline says so and puts the entry next to the event that caused it.
- The queues are a picture of this moment. There is no history and no alarm. For that, a system would use Prometheus and Grafana.
- With several API processes, each one has its own shared answer. Two questions in a row can then be up to 5 seconds apart.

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

### List your orders: `GET /api/orders`

A customer receives their own orders, a restaurant the orders placed there, and a rider the orders assigned to
them, newest first. There is no parameter for the owner: it always comes from the token. What a rider still has to
deliver: `?status=READY&status=PICKED_UP`.

| Parameter | Meaning |
|---|---|
| `status` | Only orders with this status. Repeat it for several: `?status=PLACED&status=ACCEPTED` |
| `limit` | Orders per page, 1 to 50. Default 20 |
| `cursor` | Continue after the previous page. Send the `next_cursor` you received |

```json
{ "orders": [{ "id": "a56d1025-fb4e-411f-8b85-3a5962021d80", "status": "PLACED" }], "next_cursor": null }
```

Each entry has all fields of an order; the example is shortened. `next_cursor` is null on the last
page. Invalid parameters give 422.

The cursor names the last order of the page. The next page begins behind it, so new orders do not
move entries to another page, and late pages are as fast as the first one.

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
    PLACED --> CANCELLED: rejection, or time limit of the restaurant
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
- **`CANCELLED` gives 409 here.** A restaurant uses the endpoint below. Customers cannot
  cancel.

### Acceptance timeout and refunds

`POST /api/orders/{order_id}/reject` with `{ "reason": "ITEM_UNAVAILABLE" }` rejects a paid order before it was accepted. Other reasons:
`KITCHEN_TOO_BUSY`, `RESTAURANT_CLOSED`, `TECHNICAL_PROBLEM`. Only the restaurant of the order may do it (otherwise 403). Repeating it
returns 200 and changes nothing. 409 means: not paid, already accepted, or too late.

**The time limit.** The first successful payment stores `acceptance_deadline`. A repeated payment message never moves it. Accepting is
possible *before* the deadline, and the worker cancels *from* the deadline on. Both lock the row of the order and then ask the clock of the
database. So even in the last millisecond there is exactly one result.

| Payment status | Meaning |
|---|---|
| `PENDING` | Not paid |
| `SUCCEEDED` | Paid |
| `REFUND_PENDING` | The order was cancelled. The refund is stored and being carried out |
| `REFUNDED` | The payment system has confirmed the refund |
| `REFUND_FAILED` | Ten attempts have failed. A person must look at it |

**How a refund works.** The cancellation, its reason and one row in `refunds` are stored in the same transaction. The dispatch worker takes
the row, asks the simulated payment system outside any transaction, and stores the answer. It needs no Redis. If it crashes in between,
another attempt follows after a while.

**Why nobody gets the money twice.** An order can have only one row in `refunds` (`UNIQUE`). A worker marks the row with a token before it
works on it. And every attempt sends the ID of the refund, so the payment system recognises a repetition.

| Setting | Default | Meaning |
|---|---|---|
| `RESTAURANT_ACCEPTANCE_TIMEOUT_SECONDS` | 120 | Time to accept a paid order |
| `REFUND_MAX_ATTEMPTS` | 10 | Attempts before `REFUND_FAILED` |
| `REFUND_RETRY_BASE_SECONDS`, `REFUND_RETRY_MAX_SECONDS` | 2, 300 | Pause after a failure. It doubles each time, up to the maximum |

`uv run python -m app.commands.retry_refunds` lists failed refunds, and with `--apply` it starts them again.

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

### Read a rider's state: `GET /api/riders/{rider_id}`

Only the rider can ask, with their own token.

```json
{
  "id": "139fb8a9-cced-487b-9d63-1ddf6d5c550f",
  "name": "Demo Rider 1",
  "capacity": 3,
  "active_orders": 1,
  "is_online": true,
  "location": { "lat": 28.61, "lng": 77.03 },
  "last_seen_at": "2026-12-24T10:58:54.061000Z"
}
```

`active_orders` counts all orders that are assigned and not delivered. `location` is the last known one and can be old.
Refusals are the same as for [reporting a location](#report-a-location-post-apiridersrider_idlocation).

### How it is stored

| Redis key | Type | Content |
|---|---|---|
| `tomato:riders:geo` | Geospatial index (a sorted set) | Rider ID and position |
| `tomato:riders:last_seen` | Sorted set | Rider ID and time of the last update, in ms |
| `tomato:demo-riders:<session>:geo`, `...:last_seen` | The same | Riders of one [demonstration](#two-demonstrations-never-meet). Deleted at its end, at the latest an hour after the last update |

- **Online:** the last update is at most 60 seconds old. Only Redis decides this.
- **Can take an order:** online, fewer active orders than their capacity, and not
  `BUSY`. PostgreSQL knows orders and capacity.

`riders.availability_status` does not say who is online: it is `OFFLINE` for every
rider and nothing changes it yet.

### Settings for rider locations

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
keys. Close other programs for steadier numbers.

Results of Task 4, before the later optimisations: Apple M2 with 8 GB of memory, macOS 26.5.2, Docker 29.7.2, Redis 8.12.2,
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

These are latencies of single requests on one computer. For the complete system under load, see the
[performance report](../reports/final_performance_report.md).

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

### Settings of the publisher

| Variable | Default | Higher value | Lower value |
|---|---|---|---|
| `OUTBOX_POLL_INTERVAL_SECONDS` | 0.2 | Riders are searched for later: by half of it on average | More queries: each idle publisher runs one per interval |
| `OUTBOX_BATCH_SIZE` | 20 | Fewer queries in a rush, a little more memory, more events wait after a crash | More, smaller claims |
| `OUTBOX_RETRY_BASE_SECONDS` | 1 | Slower return after short problems | More attempts during an outage |
| `OUTBOX_RETRY_MAX_SECONDS` | 60 | Slower return after long outages | More attempts during an outage |
| `OUTBOX_CLAIM_LEASE_SECONDS` | 30 | Events of a crashed publisher wait longer | Less time for a batch |
| `OUTBOX_OPERATION_TIMEOUT_SECONDS` | 5 | A frozen server is noticed later | Slow answers count as failures, which causes more duplicates |
| `DISPATCH_STREAM_NAME` | `dispatch:stream` | | |
| `DISPATCH_STREAM_MAX_LENGTH` | 10000 | More memory in Redis | Less history to look at. Finished messages beyond this number are removed by the dispatch worker. A message that somebody still needs is never removed |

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
    K -->|remove finished messages| R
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
- If nobody is found, the worker searches again about every 5 seconds, without end. Only the end of a
  [demonstration](#life-of-a-session) ends its searches: `dispatch_status` becomes `FAILED`.
- Riders and orders of different demonstrations never meet, and neither do demonstrations and ordinary traffic.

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

### Settings of the dispatch worker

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

### Settings for live tracking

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

## Limits

A public server gets requests from everybody: from curious people, from broken programs, and from people who try to break it. Limits make sure
that one of them cannot take the server away from the others.

### Kinds of limits

- **Rate limit:** how *often* something may be done. We use a **token bucket**. Imagine a bucket with room for 100 coins. Every request costs one
  coin, and 20 new coins fall in every second. After a pause, 100 requests at once are fine, but in the long run only 20 per second. That suits people,
  who click in bursts.
- **Quota:** how *much* somebody may have in total, for example 100 orders. Waiting does not help.
- **Limit at the same time**, for example 12 open live connections.
- **429 Too Many Requests** is the answer to a request over a limit. For rate limits, the header `Retry-After` says after how many seconds the next
  attempt makes sense. The website waits for that long.

Dispatch, payments and all other business rules have nothing to do with these limits.

### All limits

| What | Setting | Default | Counted | Answer |
|---|---|---|---|---|
| Size of a request | `MAX_REQUEST_BODY_BYTES` | 65,536 bytes | each request | 413 |
| Orders of one demonstration | `DEMO_MAX_ORDERS` | 100 | in PostgreSQL, in the transaction of the order | 429 without `Retry-After` |
| Requests of one demonstration | `DEMO_REQUESTS_PER_SECOND` | 20 per second, 100 at once | per API process | 429 |
| Questions of its control center | `DEMO_OPERATIONS_PER_SECOND` | 10 per second, 50 at once | per API process | 429 |
| Reported positions of one rider | `DEMO_LOCATIONS_PER_SECOND` | 2 per second, 10 at once | per API process | 429 |
| Attempts of one rider to accept | `DEMO_ACCEPTANCES_PER_SECOND` | 2 per second, 10 at once | per API process | 429 |
| Live connections of one demonstration | `DEMO_MAX_STREAMS` | 12 | per API process | 429 |
| Live connections of everybody | `TRACKING_MAX_STREAMS` | 2000 | per API process | 503 |
| New demonstrations of one address | `DEMO_MAX_ATTEMPTS`, `DEMO_ATTEMPT_WINDOW_SECONDS` | 10 in 600 s | per network address, in Redis | 429 |
| Demonstrations at the same time | `DEMO_MAX_ACTIVE_SESSIONS` | 5 | all visitors, in Redis | 503 |
| New demonstrations | `DEMO_MAX_NEW_SESSIONS_PER_HOUR` | 20 | all visitors, in Redis | 429 |
| Wrong operator codes | `OPERATIONS_MAX_ATTEMPTS`, `OPERATIONS_ATTEMPT_WINDOW_SECONDS` | 5 in 600 s | per network address, in Redis | 429 |
| Requests of any kind | in [nginx.conf](../frontend/nginx.conf) | 150 per second, 500 more at once | per network address | 429 |
| Connections of any kind | in [nginx.conf](../frontend/nginx.conf) | 200 | per network address | 429 |

The limits of a demonstration apply only to tokens that belong to one. Ordinary actors, such as those of the [Evaluator API](#evaluator-api), are
not limited by them. One round of all twelve [scenarios](#demo-scenarios) needs about 22 orders. In the busiest five seconds of the browser tests, two
visitors with several tabs together sent 59 requests with a token and 34 questions of the control center. The limits allow each of them 200 and
100 in this time, so normal visitors never notice a limit.

### What happens if a limit cannot be checked?

A limiter can fail in two ways. **Fail-open:** if it is broken, everybody may pass. **Fail-closed:** nobody may pass.

| Limiter | If its memory is down |
|---|---|
| Token buckets and live connections | Cannot happen. They are in the memory of the API itself |
| Active and new demonstrations, operator sign-in | **Closed.** Without Redis, nobody can start a demonstration or sign in (503). Otherwise, an outage would allow any number of demonstrations and endless guesses of the operator code |
| Orders of a demonstration | **Closed.** The number is counted in PostgreSQL, in the same transaction as the order. Without PostgreSQL there is no order anyway |

### Who is asking? Proxies and network addresses

Some limits count per network address. On a public server, a **reverse proxy** (Nginx) stands in front of the API: it takes all requests and passes
them on. For the API, every request then comes from the address of Nginx. So Nginx writes the address of the visitor into the header
`X-Forwarded-For`, and `X-Forwarded-Proto` says whether the visitor used HTTPS.

But everybody can write any address into a header. This is called **IP spoofing**. Whoever believes the header blindly allows a new "address" for
every guess. So there are two rules:

- `TRUSTED_PROXIES` lists the addresses that may report a visitor, separated by commas, for example `172.30.250.0/28`. The header of anybody else is
  ignored. Empty means that nobody may, which is right for development. "Everybody" (`*`, `0.0.0.0/0`) is refused.
- Nginx never passes on what the visitor wrote. It replaces the header with the address that it sees itself.

With **IPv6**, one household gets not one address but a whole network (`/64`) with more addresses than the internet had before. So we count the
network, and not the single address.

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
    demo_sessions |o--o{ customers : "scope (optional)"
    demo_sessions |o--o{ restaurants : "scope (optional)"
    demo_sessions |o--o{ riders : "scope (optional)"
    demo_sessions |o--o{ orders : "scope (optional)"

    demo_sessions {
        uuid id PK
        timestamptz expires_at
        timestamptz ended_at "null until ended early"
        timestamptz created_at
        timestamptz updated_at
    }
    customers {
        uuid id PK
        varchar name
        uuid demo_session_id FK "null: ordinary traffic"
        timestamptz created_at
        timestamptz updated_at
    }
    restaurants {
        uuid id PK
        varchar name
        varchar address
        double latitude
        double longitude
        uuid demo_session_id FK "null: ordinary traffic"
        timestamptz created_at
        timestamptz updated_at
    }
    riders {
        uuid id PK
        varchar name
        varchar availability_status
        integer capacity "1 to 3"
        uuid demo_session_id FK "null: ordinary traffic"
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
        uuid demo_session_id FK "copied from the customer"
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

Every constraint and index is defined in [app/models/](../app/models/), with a comment where the reason is not obvious.

### Migrations

Alembic manages the schema. Never change tables by hand.

```bash
uv run alembic current        # Revision this database is at
uv run alembic history        # All revisions
uv run alembic check          # Do the models match the database?
uv run alembic upgrade head   # Apply all missing migrations
uv run alembic downgrade -1   # Undo the latest one; may DELETE DATA
```

**Newest migration:** `e8f1a6c2d947` adds the time limit and the cancellation to `orders`, a home address to `customers`, and the tables
`refunds` and `refund_events`. Existing orders are not changed and get no deadline. Stop the API and the workers before, because older
programs do not know the new payment statuses.

**The one before:** `d7e4b91c3a58` adds the table `demo_sessions` and the empty column `demo_session_id` to customers,
restaurants, riders and orders. It changes and deletes no existing row. After pulling it, stop the backend and the two
workers, run `uv run alembic upgrade head`, and start them again. Without it, requests that read these tables
fail. Undoing it removes the column and with it the knowledge which data belongs to which demonstration.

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

## Frontend

The website in `frontend/` shows the system from four sides: customer, restaurant, riders, and the
[control center](#dispatch-control-center), which sees everything together. All of them work with real data.

| Address | Page |
|---|---|
| `/` | Landing page: start the demo, system status, way to all interfaces |
| `/customer` | Place an order, and see your orders |
| `/customer/orders/{order_id}` | One order: progress, payment, and the rider live on a map |
| `/restaurant` | Board with the orders, accept them and mark them as ready. `?show=ready` shows one part |
| `/rider` | Three riders: locations, offers, deliveries. `?rider=2` shows the second one |
| `/operations` | Dispatch Control Center: the most important numbers, a map, the system status, the latest events |
| `/operations/map`, `/operations/riders` | Where the riders are, who is online, and how many orders each one carries |
| `/operations/orders`, `/operations/orders/{order_id}` | All orders of the demonstration, and the whole way of one of them |
| `/operations/activity` | Timeline of every payment, event, offer and assignment |
| `/operations/performance` | Speed of your own orders, results of earlier load tests, and the queues for operators |
| `/operations/scenarios` | Seven [demo scenarios](#demo-scenarios) that play themselves, and results of failure tests |
| `/docs` | Swagger UI of the API. This page comes from the backend |

Built with React, TypeScript, Vite, Tailwind CSS, shadcn/ui, React Router, TanStack Query, Axios, Leaflet and React
Leaflet.

### Install and start it

You need [Node.js](https://nodejs.org) 22.22.2 or newer (24.15 or newer for version 24), which includes npm.

```bash
cd frontend
npm ci          # Installs exactly the versions in package-lock.json
npm run dev     # http://localhost:5173
```

The backend should run on port 8000, see [Getting started](../README.md#getting-started). Without it, the
website shows "API unreachable". The portals and the control center need [demo mode](#demo-mode).

To stop everything: press Ctrl+C in the terminals of the frontend, the backend and the workers. Then run
`docker compose stop` in the project root to stop PostgreSQL and Redis. The data is kept.

### Try the whole flow

You need four terminals: the [backend](../README.md#5-start-the-backend) with [demo mode](#demo-mode) turned on, the
[outbox publisher](../README.md#6-start-the-outbox-publisher), the [dispatch worker](../README.md#7-start-the-dispatch-worker) and
the [website](../README.md#8-start-the-website). Without the two workers everything works except the search for a rider.

To let all three riders see each offer, start the dispatch worker like this:

```bash
DISPATCH_OFFER_BATCH_SIZE=3 uv run python -m app.workers.dispatch_worker
```

With the default of 1, the nearest rider is asked first, and the next one after 30 seconds.

1. Open <http://localhost:5173> and click **Start demo**.
2. Open **Customer**. The form already contains example values. Click **Place order**. The page of
   the order opens: placed, payment pending.
3. Open **Restaurant** in a second tab. The order waits under "Awaiting payment" and has no button.
4. In the first tab, click **Pay**. The payment succeeded, but the order is still only placed.
5. Within about four seconds, the restaurant sees it under "New paid orders". Click **Accept order**,
   then **Mark as ready**.
6. The customer's page follows. It then says that a rider is being searched for. Nobody is online yet.
7. Open **Rider** in a third tab. For each of the three riders: choose them, then click
   **Start sending locations**. They become online.
8. Within about five seconds, "1 offer waiting" appears. Choose a rider and click **Accept**. The offers of the
   others disappear. The customer sees the rider on the map.
9. Click **Ride to the restaurant**. In the customer's tab, the marker moves about every five seconds. When the rider has
   arrived ("Sending the same place"), click **Mark as picked up**.
10. Click **Ride to the customer**, wait, then **Mark as delivered**. The customer sees "Delivery completed", and the rider
    has a free place again.
11. Click **End demo**: the portals are closed, and all tokens are refused.

Keep the rider's tab visible, best in a window of its own. Browsers slow down the timers of hidden tabs, sometimes to
once a minute.

**More to try**

- **Two riders at once:** open `/rider?rider=1` and `/rider?rider=2` in two windows of the same browser, and accept the same offer in
  both. One gets the order, the other one reads why not.
- **Full capacity:** give three orders to one rider. The fourth is only offered to the others.
- **Offline:** click **Pause**. The rider stays online for 60 seconds, then the customer reads "Last known position".
- **Interruption:** stop the backend with Ctrl+C while the customer's page is open, wait, and start it again. The page says
  "Reconnecting", keeps the last position, and continues by itself.
- **Two demonstrations:** start a second demo in a private window, also with riders online. Neither sees the other's orders.

### Rider portal and simulation

There is no real GPS. The website plays the phones of the riders: it moves a point on the map and reports it to the same
[API](#rider-locations) that a real app would use.

- Each rider has a simulation and a token of their own. Showing another rider, or another page of the website, stops nobody. Closing
  or reloading the tab stops all of them. Afterwards, they continue where the backend has seen them last.
- The next position is sent only after the answer to the last one, so a slow network never leads to several requests at once.
- Riders go in a straight line, and at 120 km/h, so that nobody has to wait long. The website shows no route and no time of arrival,
  because nobody has calculated any.
- "Last location confirmed by the server" shows the time of the server's answer, never that of an attempt.
- The countdown of an offer uses `expires_at` and the clock of the server, which is in the `Date` header of every answer. So it is right
  even if the clock of the computer is wrong. The backend alone decides whether an offer is still valid.
- The website never decides who gets an order. It asks the backend and shows the answer.

### Live tracking in the browser

```mermaid
flowchart TD
    A[Open the order page] --> B[Connecting]
    B -->|snapshot| C[Live]
    C -->|tracking_update| C
    C -->|completed| D[Delivery completed]
    C -->|token expired: fetch a new one| B
    C -->|connection lost, or silent for 40 s| E[Reconnecting]
    E -->|wait 1, 2, 4 ... 30 s, half of it random| B
    E -->|4 failures in a row| F[Tracking unavailable]
    F -->|goes on trying| B
    B -->|403, 404 or no session| G[Tracking unavailable, no more attempts]
```

The customer's page reads the [stream](#live-tracking) with `fetch`, because `EventSource` cannot send the token in a header. While it
is live, the page does not ask regularly. While it is not, the page asks every four seconds for the state of the order, and calls the
position "last known". Leaving the page closes the connection at once.

### Map

The images come from the OpenStreetMap server by default. It is free, but
[only for little traffic](https://operations.osmfoundation.org/policies/tiles/), and it sees the network address of the visitor and
the visible area. Addresses and names of customers are never sent there. For a public website, set `VITE_MAP_TILE_URL` and
`VITE_MAP_ATTRIBUTION` to a provider with a contract. If the images cannot be loaded, the markers and a list with all positions
still work. The map libraries are a file of their own, which is loaded only with the first map.

### Commands

Run them in `frontend/`.

| Command | Purpose |
|---|---|
| `npm run dev` | Development server. Changes appear at once |
| `npm run typecheck` | Checks the types |
| `npm run lint` | Looks for typical mistakes |
| `npm test` | Runs all tests once. They need neither the backend nor a browser |
| `npm run test:e2e` | Tests the finished website in a real browser, see [Browser tests](#browser-tests) |
| `npm run test:watch` | Repeats the tests after each change |
| `npm run build` | Checks the types and creates the finished website in `dist/` |
| `npm run preview` | Shows the finished website at <http://localhost:4173>. Not a server for production |
| `npm run format` | Formats the code |

### Settings of the website

All are optional. To change one, copy `.env.example` to `.env.local` inside `frontend/`, and start
the development server again.

| Setting | Default | Meaning |
|---|---|---|
| `VITE_API_BASE_URL` | empty | Address of the backend, **without** `/api`. Empty means "the same address as the website". Demo mode needs that, because of its cookie |
| `VITE_API_TIMEOUT_MS` | 10000 | Longest time a request may take |
| `VITE_HEALTH_POLL_INTERVAL_MS` | 15000 | Time between two health checks, at least 5000 |
| `VITE_RIDER_LOCATION_INTERVAL_MS` | 5000 | Pause between two simulated positions, at least 1000 |
| `VITE_RIDER_SPEED_KMH` | 120 | Speed of simulated riders |
| `VITE_MAP_TILE_URL` | OpenStreetMap | Address of the map images, with `{z}`, `{x}` and `{y}` |
| `VITE_MAP_ATTRIBUTION` | © OpenStreetMap contributors | Shown on every map, as the licence demands |
| `BACKEND_URL` | `http://127.0.0.1:8000` | Where the development server forwards requests. Never reaches the browser |

**`VITE_` settings are public.** They are copied into the files that every visitor downloads. Never
put a password, a token or a signing secret there.

### How it reaches the backend

The browser only talks to the address of the website. The server behind it passes `/api/...`, `/health`, `/docs` and
`/openapi.json` on to FastAPI: Vite during development ([vite.config.ts](../frontend/vite.config.ts)), Nginx on a public
server ([nginx.conf](../frontend/nginx.conf)). For the browser, everything has the same origin, so the backend needs no
CORS permission.

Every other unknown path is answered with `index.html`, because `/rider` exists only inside the website. Answers of
`/api/orders/{order_id}/track` are passed on at once, instead of being collected first (*buffering*).

### A public website

[deploy/README.md](../deploy/README.md) describes the whole way to a public server: HTTPS, Nginx, passwords, backups and
updates. Three points concern the website itself:

- **A provider for map images**, see [Map](#map). `VITE_MAP_TILE_URL` and `VITE_MAP_ATTRIBUTION` are read when the images of
  the containers are built.
- **`VITE_` settings are public**, see [Settings](#settings-of-the-website).
- **Operators:** leave `OPERATIONS_MODE_ENABLED=false` if nobody needs the queues.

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

Two more checks look at the text of the Python code: for typical mistakes, and for a uniform layout. The version is fixed,
because each one brings new rules:

```bash
uvx ruff@0.17.8 check .
uvx ruff@0.17.8 format --check .
```

### Browser tests

These tests use the finished website like a visitor: they click, type and look. Behind it is the whole isolated system of
[Load testing](#load-testing) with real PostgreSQL, Redis, API and workers. The tests also read the database, so a page that only looks right
does not pass. Nothing of it touches the development data.

```bash
cd frontend
npm ci
npx playwright install chromium    # Once: downloads the browser for the tests
npm run test:e2e                   # Builds the website, then tests in Chromium. About 4 minutes
```

`npm run test:e2e:all` also uses WebKit (the engine of Safari) and Firefox. They need `npx playwright install webkit firefox` once.
On macOS 26.5, the WebKit of Playwright 1.66 sends clicks to wrong places, also on an empty page, so its results mean nothing there.
In the Linux container `mcr.microsoft.com/playwright` it works. A single browser: `npx playwright test --project=firefox`.

| File in `frontend/e2e/` | What it proves |
|---|---|
| `delivery.spec.ts` | An order through all four portals with live tracking; double clicks change nothing |
| `scenarios.spec.ts` | All twelve scenarios, cancelling, two tabs, a reload |
| `session.spec.ts` | Start, reload and end of a demo; no token is stored in the browser |
| `isolation.spec.ts` | Two visitors cannot see or change anything of each other |
| `docs.spec.ts` | Swagger UI loads and can send a request. Skipped without internet, because its program comes from there |
| `pages.spec.ts` | Every address directly, four screen widths, rules of accessibility, keyboard, quiet console |
| `failures.spec.ts` | API, worker, Redis and the network of the visitor fail, and everything recovers |

At the end, a check over all orders of all tests looks for broken business rules, such as an order with two riders. To test another copy of
the system, set `E2E_BASE_URL`, see
[Trying it on your own computer](../deploy/README.md#trying-it-on-your-own-computer).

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

The results are in the [final performance report](../reports/final_performance_report.md). The
[first one](../reports/performance_report.md) describes how the backend became faster, before there was a website.

### Start the isolated environment

Docker must be running. This creates two containers and a database with 50,000 delivered
orders (one day). It takes about 15 seconds, and longer the first time, because Docker loads the images:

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

**Correctness.** Every 10 seconds, and once at the end over all orders, the harness counts broken rules in the database: 16
of them, such as an order with two riders, a rider with too many orders, a payment that counted twice, a status that was
skipped, or an order that was offered in somebody else's demonstration. A test of our own breaks each rule on purpose, to prove that the
check would notice it.

Five other tests:

```bash
uv run python -m load_testing endpoints --env isolated   # each endpoint alone
uv run python -m load_testing races --env isolated       # riders who compete on purpose
uv run python -m load_testing outages --env isolated     # Redis, PostgreSQL and API go down
uv run python -m load_testing crashes --env isolated     # workers killed, messages lost, at exact points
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
| `--viewers` | People who look at the control center, each in a demo of their own, and one operator |
| `--label`, `--output` | Name of the result, and the JSON file |
| `--parallel-offers 3` | Ask three riders at once instead of one after another |
| `--api-processes`, `--workers` | Number of processes |
| `--setting NAME=VALUE` | Change an application setting for this test |
| `--code DIRECTORY` | Test another version of the application, see below |

For example, an average day with as many riders and streams as with real delivery times:

```bash
uv run python -m load_testing run expected --env isolated --riders 600 --streams 1050 --duration 60 --label "average day"
```

And half an hour of steady traffic, for a server that has nothing else to do:

```bash
uv run python -m load_testing run soak --env isolated --duration 1800 --label "soak 30 min"
```

### Compare two versions

Put the other version into a directory and prepare a database for it. Then run the two alternately, at least twice each, and in
the sequence A B B A: a laptop that slowly gets warm then harms both equally. This compares the working copy with the last commit:

```bash
mkdir /tmp/other && git archive HEAD | tar -x -C /tmp/other
uv run python -m load_testing up --code /tmp/other
uv run python -m load_testing run peak --env isolated --code /tmp/other --label "before"
uv run python -m load_testing run peak --env isolated --label "after"
```

### Look at the results

Every test prints its tables and saves everything under its label in `load_testing/.state/results.json`. A second run with the
same label replaces the first. The numbers of the reports are in `reports/final_benchmark_results.json`; only
`--output reports/final_benchmark_results.json` changes them. To list the labels:

```bash
uv run python -c 'import json; print(*json.load(open("load_testing/.state/results.json")), sep="\n")'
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
