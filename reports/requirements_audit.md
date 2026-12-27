# Requirement audit

**Date:** 27 December 2026

**The original problem statement of the hackathon is not in this project.** The requirements below come from the descriptions of the individual tasks,
which quote parts of it. So this audit proves that the system does what those descriptions say. Whether they repeat the original correctly and
completely, **nobody can check without the original**. What depends on it is listed under
[Cannot be verified without the original](#cannot-be-verified-without-the-original).

All tests named here ran on 27 December 2026 and passed. They use real PostgreSQL and real Redis. Tests in `frontend/e2e/` use a real browser, the
built website, and the whole system behind it. Exact results are in [final_test_report.md](final_test_report.md), details of every endpoint in the
[reference](../docs/reference.md). A number in brackets says how many test functions a file has. Many of them run several times with different
inputs, so pytest reports more tests.

## Traceability

| Requirement | Implementation | Endpoint | Automated tests | Result | Remaining limitation |
|---|---|---|---|---|---|
| **Order creation** | `OrderService.create_order`. Order and first history entry in one transaction | `POST /api/orders` | `test_orders_api.py`: `test_customer_creates_order`, `test_invalid_orders_are_rejected`, `test_failure_rolls_back_the_order` | Verified | The customer sends the total. There is no menu from which it could be calculated |
| **Idempotency-Key** | Unique for each customer in PostgreSQL, together with a fingerprint of the content | `POST /api/orders` with the header `Idempotency-Key` | `test_order_idempotency.py` (7), e.g. `test_simultaneous_identical_requests_create_one_order`, `test_same_key_with_other_content_is_a_conflict` | Verified, also with simultaneous requests | Keys are kept as long as the order |
| **Payment handling** | Signature, age, amount and event ID are checked before the order counts as paid. Payment comes before acceptance | `POST /api/payments/webhook`; in demonstrations `POST /api/demo/orders/{id}/payment` | `test_payment_webhook.py` (21), `test_demo_payments.py` (11), `test_unpaid_order_cannot_be_accepted` | Verified | No real payment provider, and only `payment.succeeded`. No refunds |
| **Order status transitions** | PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED. Each step belongs to one actor and happens under a lock | `POST /api/orders/{id}/status` | `test_order_status_api.py` (18), e.g. `test_impossible_steps_are_refused`, `test_only_the_responsible_actor_may_change_the_status` | Verified | CANCELLED exists, but nobody can reach it: who may cancel was never decided |
| **Rider location ingestion** | Redis GEO and time of the last report, written together | `POST /api/riders/{id}/location` | `test_rider_location_api.py` (17); load tests with 400 reports per second | Verified | Only the last position is kept, no history |
| **Rider presence** | Offline after 60 s without a report. Checked again when an offer is accepted | `GET /api/riders/{id}` | `test_rider_goes_offline_and_returns`, `test_silent_rider_is_offline`, `test_old_presence_is_checked_again`; browser: *Offline Rider Detection* waits 60 real seconds | Verified | The clock of the server counts, not the one of the phone |
| **Nearby rider selection** | Redis `GEOSEARCH` within 3 km of the restaurant, nearest first; then capacity and scope from PostgreSQL | no endpoint of its own; offers show the result | `test_rider_search.py` (15), `test_nearest_rider_gets_one_offer`; browser: *Nearby Rider Selection* | Verified | Straight line, not streets |
| **30-second rider offers** | `expires_at` is set by PostgreSQL. Expired offers stay as history, and the search goes on | `GET /api/riders/{id}/offers` | `test_offer_expires_only_after_its_deadline`, `test_waiting_does_not_extend_an_offer`, `test_expiry_and_acceptance_never_both_happen`; browser: *Offer Expiration and Retry* waits 30 real seconds | Verified | One rider at a time by default, three at once in demonstrations (`DISPATCH_OFFER_BATCH_SIZE`) |
| **Concurrent assignment safety** | Locks in a fixed sequence, everything checked again under the lock, and a unique index as the last barrier | `POST /api/riders/{id}/offers/{offer}/accept` | `test_offer_acceptance_races.py` (19), `test_parallel_offers_have_one_winner`, `python -m load_testing races`; browser: *Three Riders, One Order* | Verified: always exactly one winner | — |
| **Maximum rider capacity** | At most 3 active orders, counted while the rider is locked | the same | `test_rider_never_exceeds_capacity`, `test_last_free_place_is_given_once`; browser: *Rider Capacity Enforcement* | Verified | — |
| **Customer order retrieval** | One order, or a list with filter and pages | `GET /api/orders`, `GET /api/orders/{id}` | `test_order_list.py` (10), `test_order_is_visible_only_to_those_involved` | Verified | — |
| **SSE live tracking** | One gateway per API process. Snapshot first, then every change, then `completed` | `GET /api/orders/{id}/track` | `test_tracking_api.py` (12), `test_tracking_reliability.py` (20), `test_customer_watches_a_complete_delivery` | Verified, also through Nginx and after interruptions | At most 2,000 connections per API process |
| **Background dispatch** | Outbox → publisher → Redis Stream → dispatch worker → offers. Works without the API | programs of their own | `test_dispatch_worker.py` (8), `test_outbox_publisher.py` (23), `test_dispatch_consumer.py` (23), `python -m load_testing crashes` | Verified, also with killed processes | READY arrives in the queue at least once, not exactly once. Repeated messages are recognised |
| **Evaluator API** | Creates up to 10,000 actors of each kind with tokens, all or nothing | `POST /api/eval/actors` | `test_eval_api.py` (6), `test_eval.py` | Verified | **Cannot be switched on in production mode**, see below |
| **Swagger documentation** | Every endpoint with its answers and errors | `GET /docs`, `GET /openapi.json` | `test_docs.py` (3), six tests `…_is_documented`; browser: `docs.spec.ts` sends a request from the page | Verified | Needs internet: the program of the page comes from a public server, checked with a checksum |
| **Complete frontend demonstration** | Four portals, live map, seven scenarios | the whole website | 41 browser tests, e.g. *an order travels through all portals, and everybody sees it live* | Verified in Chromium, Firefox and WebKit | Riders are simulated in the browser tab |

Requirements about the amount of work:

| Requirement | Result | Limitation |
|---|---|---|
| About 50,000 orders per day (0.6 per second on average) | Verified for minutes, also with ten times the average, see [final_performance_report.md](final_performance_report.md) | A complete day was not tested. One computer played all roles, without a real network |
| Riders report their position every 5 seconds | Verified with up to 2,000 riders (400 reports per second) | — |

## Cannot be verified without the original

These decisions were made by us, because the task descriptions said nothing about them. **Please compare them with the original problem statement:**

| Question | Our decision |
|---|---|
| Must the **evaluator API be reachable on the public server**, for example for an automatic evaluation? | No. Production mode refuses it, because it gives tokens to everybody, and the public server answers 404. An automatic evaluation needs the local setup |
| Exact names of fields and status codes, for example 201 for a new and 200 for a repeated order, 403 for foreign orders, 409 for impossible steps | See the [reference](../docs/reference.md). The request of the evaluator API and the payment webhook follow the examples in the task descriptions |
| Must riders be asked **one after another**, or may several be asked at once? | One after another by default, three at once in demonstrations |
| How often is a rider asked again, and does a search ever end? | Again after 30 seconds. It ends only with a rider, or with the demonstration |
| Who may cancel an order, and until when? | Not decided, so nobody can |
| May restaurants or riders follow the live connection? | Only the customer of the order |
| Do riders see the customer's address before they accept? | No, only the restaurant |
| Search radius | 3 km around the restaurant |
| Is there anything that no task description mentions at all? | Nobody can know without the original |
