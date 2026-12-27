# Final test report

**Date:** 27 December 2026. **Object:** the code of Tasks 1 to 16 as it is in the project folder, tested on a laptop.
Tasks 16.1 and 16.2 came later. **The latest numbers are [at the end](#after-task-162): 1,383 backend, 373 website and 42 browser tests passed.** The
project has been deployed since, see [deployment_readiness.md](deployment_readiness.md#the-public-server).

**Result:** everything passed, and nothing was skipped. On the way there, the tests found real mistakes. They were corrected, the tests were repeated, and all of them are listed [below](#problems-found-by-these-tests).

| Group | Passed | Failed | Skipped | What it proves |
|---|---|---|---|---|
| [Backend](#backend) | 1,271 | 0 | 0 | Every business rule, with a real PostgreSQL and a real Redis |
| [Website](#website) | 336 | 0 | 0 | Every page and every message, with a **simulated** backend |
| [Browser](#browser) | 41 | 0 | 0 | The website together with the **real** system |
| [Security](#security) | all | 0 | 0 | Part of the groups above, plus real attacks |
| [Failures](#failures-and-recovery) | all | 0 | 0 | What happens if a program or a server is killed |
| [Production containers](#production-containers) | all | 0 | 0 | The setup for the public server |

What was **not** tested is listed [at the end](#not-tested). Speed is a report of its own: [final_performance_report.md](final_performance_report.md).

The computer: MacBook with M2 processor and 8 GB of memory, macOS 26.5.2, on battery with low power mode. Tests never touch the development database:
each run creates a database of its own and removes it afterwards.

## Backend

```bash
uv run pytest
```

**1,271 passed, 0 failed, 0 skipped.** 430 of them need nothing but Python (`tests/unit`), and 841 use a real PostgreSQL and a real Redis (`tests/integration`). For the final run, they were
started in eight groups at the same time, and the slowest group took 94 seconds.

| What | Tests (examples) |
|---|---|
| Orders, payments, status, idempotency | `test_orders_api.py`, `test_order_idempotency.py`, `test_payment_webhook.py`, `test_order_status_api.py` |
| Dispatch: outbox, stream, worker, offers, races | `test_outbox_publisher.py`, `test_dispatch_consumer.py`, `test_dispatch_worker.py`, `test_offer_acceptance_races.py` |
| Riders: position, presence, search, capacity | `test_rider_location_api.py`, `test_rider_search.py` |
| Live connection | `test_tracking_api.py`, `test_tracking_reliability.py` |
| Demonstrations: isolation, limits, payment, cleanup | `test_demo_isolation.py`, `test_demo_limits.py`, `test_demo_payments.py`, `test_demo_cleanup.py` |
| Who may do what | `test_access_control.py`: a table with all 32 routes |
| Rules of the load tests | `test_load_test_rules.py`: each rule is broken once on purpose and must be noticed |
| Settings and files for production | `test_config.py`, `test_deployment.py` |

Other checks of the backend:

| Check | Command | Result |
|---|---|---|
| Style and common mistakes | `uvx ruff@0.17.8 check .` | No message |
| Formatting | `uvx ruff@0.17.8 format --check .` | All files formatted |
| Tables fit to the code | `uv run alembic check` | No difference |
| All migrations on an empty database | part of every test run | Passed |
| Migration of a database with old data | see [deployment_readiness.md](deployment_readiness.md#what-was-really-tested) | Passed, every old row unchanged |

Task 12 had counted 53 older findings of style. All of them are corrected. There is one exception on purpose: old migrations may have long lines. A migration
that was applied somewhere is history, and is not rewritten for the sake of its looks.

## Website

```bash
cd frontend
npm test && npm run typecheck && npm run lint && npx prettier --check . && npm run build
```

**336 passed, 0 failed, 0 skipped**, in 29 files. Types, style, formatting and the final build: no message.

These tests answer requests with a simulated backend. That is quick, and it can create situations that a real backend rarely has, such as a wrong answer. But
it proves nothing about the real one. For that, there are the browser tests.

## Browser

```bash
cd frontend
npm run test:e2e
```

This command starts a complete system of its own on other ports: PostgreSQL, Redis, API, publisher, dispatch worker and the built website. Then a real browser
clicks through it. **41 passed, 0 failed, 0 skipped**, in about 3 minutes. They cover a complete delivery through all portals, the isolation of
demonstrations, every page in four widths with checks for accessibility, for messages in the console and for texts that stick out of their box, the use without
a mouse, sessions, and four tests that stop programs. At the end, all business rules are checked over the orders of all tests. The seven scenarios:

| Scenario | Result | Checks | Time |
|---|---|---|---|
| Complete Delivery Journey | Passed | 22 | 31.4 s |
| Three Riders, One Order | Passed | 21 | 2.9 s |
| Offer Expiration and Retry | Passed | 22 | 38.0 s |
| Offline Rider Detection | Passed | 21 | 62.4 s |
| Rider Capacity Enforcement | Passed | 60 | 8.1 s |
| Duplicate Order Protection | Passed | 7 | 0.4 s |
| Nearby Rider Selection | Passed | 20 | 3.0 s |

The time belongs to the rules and not to the computer: an offer expires after 30 real seconds, and a rider is offline after 60. No clock was changed and no
limit was shortened.

Against the production containers, the 37 tests that stop no program passed in Chromium, in Firefox and in WebKit, the engine of Safari. Chromium needed a second run. During
the first one, other checks kept the same laptop so busy that PostgreSQL and Redis gave no answer for some seconds, and two scenarios stopped with an error message. That
is the right behaviour, but a failed test. Without the other checks, all 37 passed. Afterwards, the business rules were checked over the orders of all 152
demonstrations of these runs, including the disturbed one: no rule was broken.

### The quick demo from a fresh copy

The [quick demo](../README.md#quick-demo) must work for somebody who sees the project for the first time. So the project was copied into an empty folder, without our settings and
without installed packages, and the three commands of the README were run there. The installation took 14 s, with the packages already downloaded. The website
answered 16 s after the last command. Then two visitors followed the README at the same time, with exactly the names of buttons that are printed there: one
played the scenarios, and the other one ordered, cooked and delivered by hand in three windows. Ctrl+C ended everything within one second.

## Security

All attacks were made only against our own isolated copies.

| Attack or check | Before Task 16 | Now |
|---|---|---|
| Every route with a missing, a wrong and a foreign token | – | **Refused.** `test_access_control.py`: 32 tests, and a table with all 32 routes. A new route that is missing in the table fails the test |
| Reaching another demonstration with its real IDs | Refused | **Refused**, also inside the browser |
| 300 orders at once from one demonstration | All 300 were created | **Exactly 100** are created, the others get 429 |
| 200, now 80, live connections of one demonstration | All of them open | **12 open**, the others get 429 |
| A request of 100 MB | Read completely, the API grew from 80 to 422 MiB | **Refused** within 0.07 s, the API stays at 92 MiB |
| 500 positions of one rider as fast as possible | All of them accepted | **17 accepted**, the others get 429 |
| Guessing the access code with invented addresses in `X-Forwarded-For` | Unlimited | **Refused** as soon as the attempts of the real address are used up |
| An order in the moment in which its demonstration ends | 48 of 240 were created too late | **None** |
| Starting with weak or public secrets | Accepted | **Refused**, every wrong setting is named, and no value is printed |
| Known weaknesses in packages | – | `npm audit`: 0. `pip-audit`: none in 29 packages |
| Secrets in the website or in the images | – | **None found** in all files and all layers |

All weaknesses, their corrections and the remaining risks: [security_review.md](security_review.md).

## The dispatch chain, link by link

An order goes through this chain: database, outbox, publisher, Redis Stream, worker, offer, acceptance. Task 16 asks for a check of every link. Each line names
the promise, and the tests that would fail if the promise was broken.

| Link | Promise | Tests |
|---|---|---|
| Order and event | A change of an order and its event are saved together, or not at all | `test_failure_rolls_back_the_whole_change`, `test_simultaneous_ready_requests_create_one_event` |
| Publisher | If Redis is away, events wait. The waiting time grows with every failure, and nothing is lost | `test_redis_outage_delays_events_but_loses_none`, `test_stored_failures_increase_the_delay` |
| Reservation of an event | One publisher at a time works on an event. If it dies, another one takes over after the reservation ran out | `test_committed_claim_is_respected_until_it_expires`, `test_former_owner_cannot_change_the_event`, `test_killed_process_is_replaced` |
| Reading a message | It is confirmed only after its result is saved in PostgreSQL | `test_message_is_acknowledged_after_the_commit`, `test_rollback_leaves_the_message_pending` |
| The same message twice | One order never gets two jobs | `test_duplicates_change_nothing`, `test_concurrent_consumers_create_one_job_per_order` |
| Worker dies | Another worker takes over its messages and its jobs | `test_messages_of_a_crashed_worker_are_recovered`, `test_recovery_reaches_the_end_of_a_long_list`, `test_killed_consumer_is_replaced`, `test_killed_scheduler_is_replaced` |
| Message lost | The regular check finds a READY order without a job and repairs it exactly once | `test_order_survives_the_loss_of_the_stream`, `test_simultaneous_repairs_create_one_job_each`, `test_late_message_after_the_repair_changes_nothing` |
| Offers | They expire at their deadline, not earlier, and a restart does not extend them. A failed round leaves nothing behind | `test_offer_expires_only_after_its_deadline`, `test_restart_does_not_extend_an_offer`, `test_failed_round_leaves_no_offers` |
| Acceptance | One winner per order, even if the code has a mistake: the database itself refuses a second one | `test_one_of_several_riders_wins`, `test_many_riders_and_orders_keep_every_rule`, `test_unique_index_stops_a_second_winner`, `test_failure_undoes_every_change` |
| Capacity | At most three active orders per rider, also if acceptances arrive at the same moment | `test_one_rider_never_gets_too_many_orders`, `test_last_free_place_is_given_once`, `test_rider_never_exceeds_capacity` |
| Locks | Every program takes locks in the same sequence. If PostgreSQL still ends a transaction, it is tried again | `test_locks_are_taken_in_the_agreed_sequence`, `test_deadlock_victim_tries_again` |
| Orderly stop | A program that is told to stop finishes its current step and gives back the rest | `test_stopping_finishes_only_the_current_message`, `test_stopping_gives_back_the_other_jobs`, `test_worker_processes_share_the_work_and_stop_cleanly` |
| Tidying the stream | Only messages that are finished are removed. A long queue is never shortened | `test_only_finished_messages_are_removed`, `test_a_long_queue_is_never_shortened`, `test_the_newest_messages_stay` |
| Short interruption of PostgreSQL | The worker gives its reservation back at once, so the order does not wait for its end | `test_postgres_hiccup_costs_no_waiting_time` |

## Failures and recovery

Programs were killed with SIGKILL, which is like pulling the plug: they cannot save anything. Meanwhile, orders and position reports went on.

| Failure | Result | Measured |
|---|---|---|
| Redis killed for 6.5 s | **Passed** | Healthy 0.12 s after its return, no backlog after 7.1 s. Live connections stayed open. All 16 orders placed meanwhile were accepted |
| PostgreSQL killed for 6.4 s | **Passed** | Healthy after 0.52 s, no backlog after 8.0 s |
| API started again (1.4 s) | **Passed** | Healthy after 0.05 s, all live connections back after 0.58 s |
| All 27 connections for live messages cut | **Passed** | Changes arrived later for a moment (p95 492 instead of 114 ms), and none was lost |
| Publisher or worker killed in the worst moment, four places | **Passed** | Work goes on after 9.9 to 10.9 s with a reservation of 10 s, and after 29.8 to 31.4 s with the default of 30 s. Always exactly one delivery |
| PostgreSQL hesitates for 6 s, so that a query of the worker fails | **Passed** | The first offer comes 0.09 s after the hiccup. In the last release, it took 24.7 s |
| PostgreSQL gives no answer for 9 s, so that its health check is cut off | **Passed** | It simply goes on. Before the correction, this could restart the whole database, see [below](#problems-found-by-these-tests) |
| Message about a READY order lost | **Passed** | Found and repaired after 15.8 s, or 61 s with the default times |
| Both workers stopped while a rider waits (browser) | **Passed** | The website shows it, and the order goes on after the return |

191 of 191 orders of the first four tests were delivered. No rule was broken. The first four were repeated after the very last change
(`init: true`, see [below](#problems-found-by-these-tests)): 180 of 180 orders were delivered, everything was healthy again within one second, and no work was
waiting any more after at most 8.5 s.

**Races.** Requests that arrive at the same moment are the most dangerous case for an assignment:

| Race | Rounds | Successful | Refused (409) | Wrong |
|---|---|---|---|---|
| A rider with room for **one** order accepts up to three at once, and delivers another one in the same moment | 20 with 3 orders each | 60: every order once, one after the other | 13 | 0 |
| Three riders accept the same order at once, each request sent twice | 161 | 322: 161 winners and their 161 repeated requests, which get the same answer | 644 | 0 |
| Acceptance within 50 ms before or after the end of the offer | 6 with 5 orders each | 6 in time | 24 too late, offered again and delivered later | 0 |

## Production containers

The local copy of the production setup was started, attacked, updated, restored and stopped. The complete list with all measured times is in
[deployment_readiness.md](deployment_readiness.md#what-was-really-tested).

## The checks that Task 16 asks for

| Check | Status | Where |
|---|---|---|
| Complete delivery | Passed | Browser: *Complete Delivery Journey*, and one delivery by hand through four portals |
| All seven scenarios | Passed | [Browser](#browser) |
| Concurrent assignment | Passed | [Races](#failures-and-recovery), `test_offer_acceptance_races.py`, *Three Riders, One Order* |
| Maximum of three orders | Passed | `test_rider_never_exceeds_capacity`, *Rider Capacity Enforcement*, and a rule after every load test |
| Isolation of demonstrations | Passed | `test_demo_isolation.py`, `isolation.spec.ts`, `test_access_control.py` |
| Worker fails and recovers | Passed | `python -m load_testing crashes`, browser tests with stopped programs |
| Redis fails and recovers | Passed | `python -m load_testing outages` |
| PostgreSQL fails and recovers | Passed | the same |
| Live connection returns | Passed | the same, and `reconnect` in the browser tests |
| Cleanup of old demonstrations | Passed | `test_demo_cleanup.py`, and as a dry run in the containers |
| Production settings | Passed | `test_config.py`, `test_deployment.py`, `app.commands.check_settings` |
| Production Compose | Passed | [deployment_readiness.md](deployment_readiness.md) |
| Quick demo of the README | Passed | [From a fresh copy](#the-quick-demo-from-a-fresh-copy) |

## Problems found by these tests

Tests that never find anything are suspicious. During Task 16, they found:

| Found | What it was |
|---|---|
| Ten weaknesses in security | Corrected, see [security_review.md](security_review.md) |
| A short interruption of PostgreSQL delayed an order by 30 s | Corrected: the worker gives its reservation back |
| **The health check of PostgreSQL could restart PostgreSQL.** Found by the last browser tests, on a computer that was far too busy. The check took longer than allowed and was cut off. Its rest became an orphan, and orphans are adopted by process 1, which was PostgreSQL. The orphan ended with an error, PostgreSQL took that for a crash of its own, closed all connections and started again | Corrected in all three Compose files: a tiny helper is process 1 now (`init: true`). Proven by freezing PostgreSQL for nine seconds, and guarded by a test |
| Every report of a position checked the token twice | Corrected: 7 % less work for the most frequent request |
| The page *Performance* was wider than a small phone | Corrected |
| On wide screens, the list beside a scenario was squeezed into one word per line, and order numbers stuck out of the card. No test had looked for that. It was found by looking at pictures of all pages | Corrected: the layout follows the width of the list and not the width of the window. The browser tests now search every page for such texts |
| A page that was opened again could show a state that was up to 15 s old, for example an order as "picked up" that was already delivered | Corrected: every page asks for new data as soon as it is opened |
| The list of orders was drawn again several times for each answer, although nothing had changed | Corrected: it now follows only the values that it shows |
| The quick demo of the README left out a click, and did not say how long a ride takes | Corrected, and then followed word by word in a [fresh copy](#the-quick-demo-from-a-fresh-copy) |
| Right access codes counted as attempts, so a room full of judges behind one network address would have been locked out | Corrected: only wrong codes count |
| Nginx answered 502 after the API container was replaced | Corrected |
| Demonstrations of browser tests were left open and occupied all places | Corrected in the tests |
| A browser test failed now and then | The test was wrong, not the website. It now checks more than before |
| A failure test accepted an offer in the very moment of its end, and was refused correctly | The test was wrong. It now accepts the next offer |

## Not tested

| What | Why |
|---|---|
| The automated tests and load tests against the public server | They ran before the deployment. Only `deploy/check_server.py` was run against it, see [deployment_readiness.md](deployment_readiness.md#the-public-server) |
| Speed on a processor from Intel or AMD | This computer has an ARM processor. The images for the others were built and tried out, but emulated |
| 24 hours without a break | The longest test took ten minutes. That proves nothing about a whole day |
| Real phones | Riders are simulated in the browser. The pages were checked in the widths of phones (320 and 375 pixels) |
| Safari itself | Its engine was tested under Linux. The test tool has a defect with it on this version of macOS |
| Screen readers | Checked automatically with axe-core, but not by a person who uses one |
| A comparison with the original problem statement | It is not in the project, see [requirements_audit.md](requirements_audit.md) |

## After Task 16.1

The numbers above belong to Task 16. Time limits, refunds and several actors came later.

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

## After Task 16.2

The access code of the demonstration was removed. The rows above about guessing it describe the state before. The same counter now limits new demonstrations
for each network address (`test_new_sessions_are_limited_per_address`). Results: 1,383 backend tests, 373 website tests and 42 browser tests passed, none failed.
The four browser tests about failures and the production containers were not repeated.

**Checked again after the deployment, on the laptop:** pytest still finds 1,383 backend tests, and its 441 unit tests passed. All 373 website tests passed with
three workers (`npx vitest run --maxWorkers=3`). With the default number of workers on the same busy computer, two tests failed in one run and one in the next. The
failure that was examined was a test that ran longer than its limit of 5 seconds.
