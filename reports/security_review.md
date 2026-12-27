# Security review

**Date:** 27 December 2026. **Object:** the complete project: API, both workers, website, and the containers for a public server.

**Result:** ten weaknesses were found and corrected, each with a test that would notice it again. No open weakness is known that would forbid a
public demonstration. The [remaining risks](#remaining-risks) are those of one small server without paid protection.

This was an inspection of our own code with real attacks against an isolated copy on our own computer. It was done by the authors of the
project. An independent penetration test did not take place.

- [How it was checked](#how-it-was-checked)
- [What was found and corrected](#what-was-found-and-corrected)
- [Who may do what: all routes](#who-may-do-what-all-routes)
- [What was checked without a finding](#what-was-checked-without-a-finding)
- [The public demonstration](#the-public-demonstration)
- [Remaining risks](#remaining-risks)
- [Rules for a public server](#rules-for-a-public-server)
- [Repeating the checks](#repeating-the-checks)

## How it was checked

| Step | What was done | Result |
|---|---|---|
| Reading | Every route, every access check, every query, every place in the website that creates HTML | [Table of all routes](#who-may-do-what-all-routes) |
| Attacks before the changes | Direct HTTP requests past the website, against an isolated copy | Weaknesses 1 to 7 |
| The same attacks afterwards | The same programs, the same computer | All of them refused, and no business rule broken |
| Automated tests | 1,271 tests of the backend, and 41 of the whole system in a real browser, see [final_test_report.md](final_test_report.md) | Passed |
| Damaged on purpose | Eight access checks were removed from a copy, one at a time, to see whether the tests notice | Seven were noticed. The eighth had no effect, because a second check behind it still refused |
| Known vulnerabilities | `npm audit`, `pip-audit` | None in 29 Python packages and all packages of the website (27 December 2026) |
| Production containers | Looked at from outside and from inside | [deployment_readiness.md](deployment_readiness.md) |

## What was found and corrected

**Severity** says how bad it would be on a public server: *high* means that a single visitor could disturb everybody or get around a protection.
*Medium* needs a mistake of the operator, or does less damage. *Low* is an additional layer.

| # | Weakness | Severity | Measured before | After the correction |
|---|---|---|---|---|
| 1 | One demonstration could place any number of orders | High | 300 of 300 orders were created in 5.4 s | Exactly 100 are created, also if all requests arrive at once. The others get 429 |
| 2 | One demonstration could open any number of live connections | High | 200 of 200 stayed open. 2,000 would have locked everybody out | 12, then 429 |
| 3 | Requests could have any size, also without a login | High | 100 MB to the payment webhook: memory of the API from 80 to 422 MiB | 413 after 0.07 s or less, memory from 90 to 92 MiB |
| 4 | An invented `X-Forwarded-For` gave a visitor a new "address" and so new attempts to guess the access code (which existed then) | High | After the limit was reached, 12 more guesses with invented addresses were checked | All 40 got 429. The header counts only if it comes from our own proxy |
| 5 | A demonstration could send any number of requests per second | Medium | 500 position reports of one rider in 5.5 s were all processed | 17 were processed, 483 got 429. The same for acceptances and for the control center |
| 6 | An order could still be created in the moment in which its demonstration ended | Medium | 48 of 240 orders, up to 25 ms too late | 0 of 240 |
| 7 | Production mode accepted dangerous settings: the public test secret for payments, a signing secret of one repeated letter, databases without a password, payment messages of any age | Medium | The API started | The API does not start and names every problem, but no value |
| 8 | Swagger UI loaded its program from another server without checking it | Medium | Whoever controls that server could have read tokens that are typed into the page | Fixed version with a checksum (*Subresource Integrity*) and a *Content Security Policy*. `/redoc`, which cannot be protected in this way, does not exist in production |
| 9 | With IPv6, one household has more addresses than anybody can count, and each one had attempts of its own | Low | (found by reading) | The network (`/64`) is counted instead of the single address |
| 10 | No test made sure that a *new* route has an access rule | Low | (found by reading) | A table with all 32 routes. An unlisted route fails the test |

<details>
<summary>Where the corrections and their tests are</summary>

| # | Correction | Tests (in brackets: number of test functions) |
|---|---|---|
| 1 | `app/services/orders.py` (`_check_demo`): counted in the transaction of the order, while the customer is locked | `test_demo_limits.py`: `test_simultaneous_orders_cannot_exceed_the_quota`, `test_repeated_requests_do_not_count`, `test_the_quota_belongs_to_a_single_demo` |
| 2 | `app/services/tracking_gateway.py` | `test_a_demo_cannot_use_up_the_live_connections` |
| 3 | `app/main.py` (`max_body_size`), `frontend/nginx.conf` | `test_body_limit.py` (4 tests), `deploy/check_server.py` |
| 4 | `app/main.py` (`ProxyHeadersMiddleware` only with `TRUSTED_PROXIES`), `app/dependencies/client.py`, `frontend/nginx.conf` | `test_client_address.py` (4), `test_deployment.py`: `test_only_nginx_may_report_addresses` |
| 5 | `app/core/rate_limit.py`, `app/services/demo_limits.py`, `app/dependencies/limits.py` | `test_rate_limit.py` (6), `test_demo_limits.py`: four tests `test_a_flood_of_…` |
| 6 | `app/services/orders.py`: the session is locked until the order is saved | `test_no_order_is_created_after_the_end_of_the_demo` |
| 7 | `app/core/config.py` (`check_production_secrets`), `app/commands/check_settings.py` | `test_config.py`, `test_deployment.py`: `test_untouched_template_is_refused`, `test_every_forgotten_value_is_noticed` |
| 8 | `app/routes/docs.py` | `test_docs.py` (3), browser test `docs.spec.ts` |
| 9 | `app/dependencies/client.py` | `test_client_address.py`: `test_addresses_are_written_uniformly` |
| 10 | — | `tests/integration/test_access_control.py` (32) |

</details>

## Who may do what: all routes

Two questions are always answered separately. **Authentication:** who are you? (401 if we do not know.) **Authorization:** may you do this?
(403 or 404 if not.) Tokens are signed, so nobody can change the role or the ID in them.

| Route | Proof | And then |
|---|---|---|
| `GET /`, `/health`, `/health/live`, `/docs`, `/openapi.json` | none | Contains nothing private |
| `POST /api/orders` | Customer token | The customer comes from the token, never from the body. In a demonstration: only its own restaurant |
| `GET /api/orders` | Any token | Only the caller's own orders |
| `GET /api/orders/{id}` | Any token | Only its customer, its restaurant, and its assigned rider |
| `POST /api/orders/{id}/status` | Any token | Each step belongs to one of them, see [Orders](../docs/reference.md#change-the-status-post-apiordersorder_idstatus) |
| `POST /api/orders/{id}/reject` | Token of a restaurant | Only its own order, only paid, only before accepting and before the deadline |
| `GET /api/orders/{id}/track` | Customer token | Only the customer of this order |
| `GET /api/riders/{id}`, `POST …/location`, `GET …/offers` | Rider token | Only this rider |
| `POST /api/riders/{id}/offers/{offer}/accept` | Rider token | Only this rider, and only an offer to them |
| `POST /api/payments/webhook` | Signature over time and body | The amount must be the one of the order |
| `POST`, `GET`, `DELETE /api/demo/session` | Nothing to start, only within the limits; then the cookie | Only the own session |
| `GET /api/demo/restaurants`, `/api/demo/operations/…` (8 routes) | Cookie of a demonstration | Only the data of this demonstration. The server puts its ID into every query |
| `POST /api/demo/orders/{id}/payment` | Cookie **and** customer token of the same demonstration | Only an order of this customer. The amount comes from the server |
| `POST`, `DELETE /api/operations/session` | Operator code to sign in | Exists only if it is switched on |
| `GET /api/operations/system` | Cookie of an operator | Queues of the whole system, without names, addresses or order IDs |
| `POST /api/eval/actors` | **none** | Hands out tokens. Exists only if it is switched on, and production mode refuses to start then |

`tests/integration/test_access_control.py` sends to every protected route: no token, nonsense, an expired token, a token signed by somebody else, an
unsigned token and a changed one (always 401), and tokens of the wrong roles (always 403). Then strangers with *valid* tokens of the right role, from
another demonstration and from ordinary traffic, try to read or change an order, a rider and an offer whose IDs they know. Nothing is shown and nothing
changes.

## What was checked without a finding

| Danger | In simple words | Why it does not work here |
|---|---|---|
| Broken object-level authorization | Changing the ID in an address shows data of somebody else | Every object is checked against the caller, see above |
| Invalid, old and ended tokens | A copied token is used later | Expired and changed tokens get 401. Tokens of a demonstration are checked against PostgreSQL with every request, so they stop working in the moment the demonstration ends |
| Replayed payments | Somebody sends a recorded payment message again | The signature contains the time and is valid for 5 minutes. Within that time, the event ID is unique in PostgreSQL. The same ID with other content is refused |
| Wrong amounts | A payment of 1 rupee for an order of 500 | The amount must be equal, calculated with exact decimal numbers |
| Repeated orders | A double click creates two orders | `Idempotency-Key` is unique for each customer in PostgreSQL |
| SQL injection | Text of a user becomes part of a command for the database | All queries are built by SQLAlchemy with separate values. SQL written by hand contains only constants |
| Cross-site scripting (XSS) | Text of a user runs as a program in the browser of somebody else | React writes text as text. HTML is built by hand only for map markers, from constants and a number. In addition, the Content Security Policy forbids foreign programs |
| Cross-site request forgery (CSRF) | Another website sends requests with your cookie | Orders and riders use tokens in a header, which other websites do not have. Requests with a cookie need the header `X-Demo-Request`, and the cookie is `SameSite=Strict` |
| Secrets in the browser | Operator code or token in `localStorage`, in an address or in the published files | Tokens are only in memory, the secret of the session is in an `HttpOnly` cookie. A browser test looks for tokens in the storage, in all requests and in all files |
| Private data in logs and errors | Tokens, codes or addresses in the log | Tests look for them. Errors show no details of the program, `/health` says only "up" or "down" |
| Invalid input | Impossible coordinates, negative amounts, huge numbers, unknown fields | Refused with 422 before anything happens |

## The public demonstration

**No access code.** Everybody who opens the website can start a demonstration. Until 27 December 2026, a shared code was needed. It was removed so
that judges can begin with one click. These protections remain or took its place:

- **Isolation:** a demonstration opens nothing but itself: no other demonstration, no ordinary orders, and not the queues of the whole system.
- **Limit per network address:** ten new demonstrations in ten minutes (`DEMO_MAX_ATTEMPTS`). Before, this counter counted wrong codes. Continuing a
  running demonstration does not count.
- **Limits for all together:** 20 demonstrations at the same time and 60 new ones per hour in the template for the server.
- **Limits inside:** orders, requests, positions and live connections of each demonstration, as before.

**The operator code** protects the queues of the whole system. It must have at least 16 characters, has limits of its own (5 attempts in 10 minutes), and its cookie is valid for
30 minutes. This cookie is signed and not stored anywhere. So a single operator cannot be signed out from outside, but changing the code or
`JWT_SECRET` signs out everybody. **Judges do not need it.** If nobody needs the queues, leave the mode off, as in the template.

**The evaluator API** (`POST /api/eval/actors`) gives tokens to everybody and exists for automated tests. In production mode the program does not start
while it is on, and `compose.production.yaml` sets it to `false`, whatever the settings file says.

**Hidden buttons protect nothing.** All rules are checked by the server. The tests above and the browser test `isolation.spec.ts` therefore send their
requests directly, past the website.

**Nothing public can break the system.** There is no address that stops a server, kills a worker or runs a command. The page with the failure tests shows
results of the past.

All limits, their values, and what happens if a limiter itself fails, are in the [reference](../docs/reference.md#limits).

## Remaining risks

| Risk | What could happen | What to do |
|---|---|---|
| Attack from many computers at once (*distributed denial of service*) | The limits count per address, so thousands of addresses together can still overload a small server | Azure protects its network against simple floods. More would cost money. Accepted for a demonstration |
| Strangers occupy all places | There are 20 places, and no code is needed. One address can take at most 10 in ten minutes, so it needs a little more than ten minutes for all. Several addresses are faster. Judges would then read "All demo places are in use" for up to two hours | Raise `DEMO_MAX_ACTIVE_SESSIONS` until the old demonstrations have ended, or lower `DEMO_MAX_ATTEMPTS`. Accepted, so that judges can begin with one click |
| Tokens of ordinary actors cannot be taken back | A stolen one works until it expires (one day). On a public server there are none, because the evaluator API is off | Change `JWT_SECRET` |
| A failed refund needs a person | After ten attempts the money stays with the shop until somebody runs `retry_refunds` | The control center shows the number. Simulated money only |
| Backups are not encrypted | Whoever can read the files can read names and addresses. In the demonstration, these are invented | Only the owner may read them (`chmod 600`). Encrypt them before storing them elsewhere |
| Connections between the containers are not encrypted | Only somebody with administrator rights on the server could listen | Accepted. It is the same computer |
| Map images come from another server | It sees the network address of the visitor and the visible area | Described on the website's side in the [reference](../docs/reference.md#map). Another provider can be set |
| Foreign orders answer 403 and not 404 | Somebody who guesses an order ID learns that it exists. IDs are random numbers with 122 bits | Accepted, because the evaluator API's contract uses 403 |
| New vulnerabilities in libraries | Found tomorrow, not today | [Security updates](../deploy/README.md#updating-and-going-back) once a month |

## Rules for a public server

The program checks the first seven itself and does not start otherwise.

1. `APP_ENV=production`, `APP_DEBUG=false`, `EVAL_API_ENABLED=false`.
2. `JWT_SECRET` and `PAYMENT_WEBHOOK_SECRET`: random, different, and never the public test value.
3. Passwords for PostgreSQL and Redis.
4. `OPERATIONS_ACCESS_CODE`: random, at least 16 characters, if the operator mode is on.
5. Cookies only over HTTPS (`DEMO_COOKIE_SECURE`, `OPERATIONS_COOKIE_SECURE`).
6. An age limit for payment messages (`PAYMENT_WEBHOOK_TOLERANCE_SECONDS`).
7. `TRUSTED_PROXIES` never contains "everybody".
8. A real certificate. `python3 deploy/check_server.py https://ADDRESS` looks at it from outside.
9. A firewall that opens only 80 and 443, and 22 only for yourself.
10. The settings file is readable only for its owner, and is not in Git.

`compose.production.yaml` takes care of 1, 5, 6 and 7, and `.env.production.example` names everything that must be filled in.

## Repeating the checks

```bash
uv run pytest tests/integration/test_access_control.py tests/integration/test_demo_isolation.py \
  tests/integration/test_demo_limits.py tests/integration/test_payment_webhook.py \
  tests/unit/test_security.py tests/unit/test_config.py tests/unit/test_client_address.py \
  tests/unit/test_rate_limit.py tests/unit/test_body_limit.py tests/unit/test_docs.py \
  tests/unit/test_deployment.py
(cd frontend && npm audit && npx playwright test isolation session docs --project=chromium)
uv export --no-hashes --no-dev --no-emit-project > /tmp/requirements.txt && uvx pip-audit -r /tmp/requirements.txt
python3 deploy/check_server.py https://ADDRESS        # a running server, from outside
```
