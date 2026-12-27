# Final performance report

**Date:** 27 December 2026. **Object:** the code of Tasks 1 to 16, compared with the last released version (commit `6f0ebe5`, the state after Task 10).

All numbers come from [final_benchmark_results.json](final_benchmark_results.json) and were measured, unless the text says *calculated*. The results of Task 10 stay as they
were in [performance_report.md](performance_report.md) and [benchmark_results.json](benchmark_results.json).

- [Summary](#summary)
- [Computer](#computer)
- [Workload](#workload)
- [How it was measured](#how-it-was-measured)
- [Traffic: offered and achieved](#traffic-offered-and-achieved)
- [Response times](#response-times)
- [From READY to a rider](#from-ready-to-a-rider)
- [Live connections](#live-connections)
- [People who watch the control center](#people-who-watch-the-control-center)
- [Where is the limit?](#where-is-the-limit)
- [Ten minutes without a break](#ten-minutes-without-a-break)
- [Processor, memory and connections](#processor-memory-and-connections)
- [Correctness](#correctness)
- [Comparison with earlier results](#comparison-with-earlier-results)
- [What was optimised, and what was not](#what-was-optimised-and-what-was-not)
- [What this means for a server](#what-this-means-for-a-server)
- [Limitations](#limitations)
- [Repeating the measurements](#repeating-the-measurements)

## Summary

| Question | Answer |
|---|---|
| Is it fast enough for 50,000 orders a day? | **By the rate, yes.** That is 0.58 orders per second on average. At 3 per second, our assumed peak, the API needs 39 % of one processor core, and 95 of 100 orders are placed within 19 ms |
| And with ten times the average? | 6 per second and 1,000 riders: 23 ms, 57 % of one core, and no request failed |
| How soon is a rider asked? | 95 of 100 times within 0.27 seconds after READY |
| How soon does the customer see a movement? | 95 of 100 times within 0.13 seconds, even with 1,024 live connections. One connection costs about 54 KiB of memory |
| Where is the limit? | Between 6 and 12 orders per second for one API process, 10 to 20 times the average. Then its processor core is full. A second process helps |
| Does it get slower with time? | Not within ten minutes: 1,750 of 1,750 orders delivered, and the last third was as fast as the first |
| Was anything wrong? | No. 298 checks over 5,944 orders found no broken rule. Requests failed only in the stress test, beyond the limit |
| What do the protections of Task 16 cost? | Nothing measurable under traffic. A single position report needs 0.03 ms more processing |
| What was improved? | After a hiccup of PostgreSQL, an order waits 0.1 instead of 25 seconds. A position report needs 7 % less processing than before the optimisation |
| What is **not** proven? | A complete day, a real network, and the processor of the public server |

## Computer

| | |
|---|---|
| Computer | MacBook with Apple M2, 8 cores (4 fast, 4 efficient), 8 GB of memory, macOS 26.5.2 |
| **Power** | **Battery, with low power mode.** The processor is about a third slower than on mains power. So these results are careful ones |
| Docker | 29.7.2; 8 processors and 3.8 GB of memory for all containers |
| Software | Python 3.12.12, PostgreSQL 16.16, Redis 8.12.2, Uvicorn with uvloop |
| Our programs | 1 API process, 1 publisher, 1 dispatch worker, unless stated |
| Data | 50,000 delivered orders of the past, and new test users |
| Beside the tests | Other programs of the user kept running: editor, browser, the development servers. macOS reported elevated memory pressure (level 2 of 4) all the time, and 5 of 6 GB of the swap file were in use |

The load generator, the API, PostgreSQL and Redis share this one computer.

## Workload

- **Average:** 50,000 orders per day / 86,400 seconds = **0.58 orders per second**.
- **But nobody orders at 4 in the morning.** We assume that the busiest hour has five times the average (3 per second). The test with 6 per second is a reserve above that.
  Both are *our assumptions, not confirmed requirements*.
- **Riders** report their position every 5 seconds. If they have room, they also ask for offers after each report.
- **Customers** follow their order through a live connection.
- **Arrivals** are random with a fixed average (a *Poisson process*), as in real life: sometimes three orders in one second, sometimes none.
- **Shortened times**, so that a test does not take hours: cooking 3 to 6 s, thinking 0.5 to 3 s, pick-up 4 to 8 s, ride 8 to 15 s. An offer lasts 10 s instead of 30. These
  settings belong to the load test only. In the scenarios of the website, nothing is shortened.
- **Disturbances:** 10 % ignored offers, 5 % repeated requests, lost live connections, 5 % strangers who try to read a foreign order.

## How it was measured

- **Offered and achieved.** The generator sends every request at its planned moment, whether or not the previous one was answered (*fixed arrival rate*). A program that waits for
  each answer would slow down together with a slow server and hide the problem. "Offered" is the plan, "achieved" is what the server really did.
- **p50, p95, p99** mean: 50, 95 and 99 of 100 requests were at least this fast. An average would hide the slow ones.
- **Old and new in turn:** old, new, new, old. If the computer gets slower in the course of time, for example because it is warm, both versions suffer in the same way.
- **Each version has a database of its own**, prepared with its own migrations and the same 50,000 old orders, and it starts again from this state for every test.
- **After each test**, 16 rules are checked over all orders in the database, and every ten seconds during the test.
- **Nothing else heavy** ran at the same time. The development system of the user was not touched: other databases, other ports.
- Tests stop by themselves if the computer or the server cannot keep up (*overload*), except in the stress test, where that moment is the result.

## Traffic: offered and achieved

| Test | Orders/s offered / achieved | Riders | Positions/s offered / achieved | Live connections | Requests/s | Requests | Failed | Not sent |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 order/s | 1.0 / 0.80 | 100 | 20 / 20 | 72 | 47 | 4,679 | 0 | 0 |
| 3 orders/s | 3.0 / 3.1 | 500 | 100 / 100 | 179 | 227 | 13,643 | 0 | 0 |
| 3 orders/s, again | 3.0 / 3.0 | 500 | 100 / 100 | 177 | 226 | 13,573 | 0 | 0 |
| 3 orders/s, 3 riders asked at once | 3.0 / 2.9 | 500 | 100 / 100 | 170 | 229 | 13,723 | 0 | 0 |
| 6 orders/s | 6.0 / 5.9 | 1,000 | 200 / 200 | 451 | 451 | 27,047 | 0 | 0 |
| 6 orders/s, again | 6.0 / 6.1 | 1,000 | 200 / 200 | 455 | 451 | 27,089 | 0 | 0 |
| 6 orders/s, 2 API processes | 6.0 / 5.7 | 1,000 | 200 / 200 | 453 | 450 | 26,977 | 0 | 0 |

"Achieved" orders differ a little from "offered", because arrivals are random: 60 seconds with 3 per second on average are sometimes 175 orders and sometimes 195. What counts is the
balance at the end. **Every planned order was created, paid, assigned and delivered:**

| Test | Planned | Created | Paid | READY | Assigned | Delivered | Unfinished |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 order/s | 92 | 92 | 92 | 92 | 92 | 92 | 0 |
| 3 orders/s | 215 | 215 | 215 | 215 | 215 | 215 | 0 |
| 3 orders/s, again | 210 | 210 | 210 | 210 | 210 | 210 | 0 |
| 3 orders/s, 3 riders asked at once | 204 | 204 | 204 | 204 | 204 | 204 | 0 |
| 6 orders/s | 414 | 414 | 414 | 414 | 414 | 414 | 0 |
| 6 orders/s, again | 429 | 429 | 429 | 429 | 429 | 429 | 0 |
| 6 orders/s, 2 API processes | 413 | 413 | 413 | 413 | 413 | 413 | 0 |

These numbers include the orders of the first ten seconds, which do not count for the speed. "Not sent" would be load that the generator had to leave out because 500 requests were still
waiting. Refusals that must happen, such as 403 for a stranger or 409 for the second rider, are not failures.

## Response times

Milliseconds, measured by the client: p50 / p95 / p99.

| Request | 1 order/s | 3 orders/s | 6 orders/s |
|---|---:|---:|---:|
| Place an order | 17 / 25 / 40 | 11 / 19 / 27 | 10 / 23 / 78 |
| Payment message | 15 / 22 / 31 | 11 / 17 / 22 | 9.9 / 24 / 88 |
| Change of status | 14 / 25 / 33 | 9.8 / 18 / 37 | 9.4 / 19 / 68 |
| Position of a rider | 3.3 / 5.4 / 6.6 | 1.6 / 2.9 / 5.4 | 1.2 / 2.8 / 18 |
| Offers of a rider | 5.1 / 7.8 / 11 | 3.4 / 5.9 / 10 | 3.0 / 7.2 / 22 |
| Accept an offer | 30 / 50 / 71 | 22 / 39 / 67 | 22 / 45 / 147 |
| Read an order | 4.9 / 9.8 / 12 | 4.1 / 7.7 / 9.8 | 4.6 / 9.6 / 30 |
| Live connection until the snapshot | 65 / 123 / 128 | 64 / 116 / 123 | 63 / 121 / 153 |

- **Accepting an offer takes the longest**, because it does the most: it locks the order, the search, all offers and the rider, checks everything again and writes six records.
  Correctness is worth these milliseconds.
- **Reporting a position** is the most frequent request by far. It needs only Redis, so it is the fastest.
- **With little traffic, a single request takes a little longer** (25 instead of 19 ms for an order). Most likely the reason is the processor: in low power mode it runs slower when it
  has little to do.
- **The live connection** needs longer until its first message, because the server gathers new connections for up to a tenth of a second and then reads all of them with one query.

## From READY to a rider

Measured in the database, in milliseconds: p50 / p95 / p99.

| Step | 1 order/s | 3 orders/s | 6 orders/s |
|---|---:|---:|---:|
| Until the event is in Redis | 130 / 204 / 221 | 120 / 215 / 221 | 130 / 217 / 233 |
| Until the search is noted | 0.80 / 8.7 / 12 | 0.50 / 11 / 18 | 0.60 / 16 / 23 |
| Until the first rider is asked | 36 / 60 / 70 | 33 / 79 / 93 | 42 / 82 / 112 |
| **Together: READY to the first offer** | 177 / 244 / 273 | 168 / 254 / 273 | 178 / 266 / 298 |
| READY to the assignment, with simulated riders who think | 5,395 / 14,959 / 17,966 | 4,790 / 14,335 / 22,983 | 4,761 / 15,411 / 25,340 |

Most of the time until the first offer is a pause: the publisher looks for new events four times per second. A shorter pause would mean more queries for nothing, and a quarter of a second
does not matter for food that has just been cooked.

The time until the assignment is the time of the **people**: a simulated rider thinks for up to three seconds, and ten percent never answer. Asking three riders at once instead of one
after another shortens it from 14 to 5.5 seconds (p95).

## Live connections

600 riders who report 120 positions per second, 1 order per second, and more and more customers who watch:

| Open connections | API, share of one core | Memory of the API | Open files | Until the snapshot, ms | Until a movement is seen, ms | Failed |
|---|---:|---:|---:|---:|---:|---:|
| 125 | 43 % | 75 MiB | 232 | 67 / 114 / 116 | 68 / 116 / 130 | 0 |
| 323 | 44 % | 86 MiB | 435 | 68 / 121 / 138 | 67 / 116 / 123 | 0 |
| 635 | 43 % | 104 MiB | 746 | 60 / 130 / 133 | 65 / 114 / 121 | 0 |
| 1,024 | 43 % | 123 MiB | 1,146 | 90 / 176 / 232 | 71 / 128 / 198 | 0 |

One more connection costs about 54 KiB of memory (*calculated* from the first and the last row). The API allows 2,000 connections per process, and 12 for each demonstration.

## People who watch the control center

Ten people have the overview of the Dispatch Control Center open, each with a demonstration of their own. The page asks four questions every five seconds and one every ten. One operator
looks at the queues of the whole system. Meanwhile, the usual 3 orders per second arrive. p95 in milliseconds:

|  | Nobody watches | Nobody, again | Ten watch | Ten, again |
|---|---:|---:|---:|---:|
| Place an order | 19 | 17 | 22 | 23 |
| Payment message | 17 | 23 | 23 | 22 |
| Change of status | 18 | 17 | 21 | 18 |
| Position of a rider | 2.9 | 2.9 | 3.6 | 3.5 |
| Offers of a rider | 5.9 | 6.1 | 8.2 | 8.0 |
| Accept an offer | 39 | 37 | 42 | 41 |
| Read an order | 7.7 | 8.5 | 9.6 | 9.4 |
| READY to the first offer | 254 | 249 | 248 | 255 |
| API, share of one core | 39 % | 39 % | 40 % | 40 % |
| PostgreSQL, share of one core | 15 % | 12 % | 16 % | 15 % |

The questions themselves:

| Question | Sent | Failed | p50 / p95 / p99, ms |
|---|---:|---:|---:|
| `GET /api/demo/operations/activity` | 120 | 0 | 27 / 64 / 136 |
| `GET /api/demo/operations/orders` | 120 | 0 | 23 / 54 / 128 |
| `GET /api/demo/operations/overview` | 120 | 0 | 31 / 68 / 156 |
| `GET /api/demo/operations/riders` | 120 | 0 | 27 / 61 / 144 |
| `GET /api/demo/operations/workers` | 60 | 0 | 6.2 / 8.5 / 9.9 |
| `GET /api/operations/system` | 6 | 0 | 13 / 16 / 16 |

## Where is the limit?

Every step has more traffic than the last one, until something is too slow. One API process:

| Step | Orders/s offered / achieved | Riders | Positions/s offered / achieved | Requests/s | Failed | Not sent | Order, p95 ms | Position, p95 ms | API, mean / most |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 3.0 / 2.8 | 500 | 100 / 100 | 218 | 0 (0.00 %) | 0 | 24 | 3.1 | 39 / 42 % |
| 2 | 6.0 / 5.8 | 1,000 | 200 / 200 | 444 | 0 (0.00 %) | 0 | 19 | 6.3 | 56 / 61 % |
| 3 | 9.0 / 9.5 | 1,500 | 300 / 299 | 669 | 0 (0.00 %) | 0 | 612 | 57 | 83 / 98 % |

How far do the other runs get? Each step lasts only 15 seconds, so chance plays a large part. That is why the comparison was repeated in the opposite order:

| Version | Power | API processes | Last step that was fine | Place an order, p95 | Too much | API at the end, of one core | PostgreSQL at the end |
|---|---|---:|---:|---:|---:|---:|---:|
| Final, first run | Battery | 1 | 6.0 orders/s, 1,000 riders | 19 ms | 9.0 orders/s | 98 % | 42 % |
| Last release, first run | Battery | 1 | 9.0 orders/s, 1,500 riders | 69 ms | 12 orders/s | 98 % | 46 % |
| Last release, second run | Battery | 1 | 3.0 orders/s, 500 riders | 35 ms | 6.0 orders/s | 92 % | 130 % |
| Final, second run | Battery | 1 | 9.0 orders/s, 1,500 riders | 138 ms | 12 orders/s | 98 % | 58 % |
| Final | Battery | 2 | 9.0 orders/s, 1,500 riders | 49 ms | 12 orders/s | 194 % | 107 % |
| Last release (Task 10) | Mains | 1 | 12 orders/s, 2,000 riders | 68 ms | 15 orders/s | 97 % | 48 % |

- **What gives way first is the API.** It is one Python process, and one process can use only one processor core. At the end, that core is full, while the queues are empty and practically
  nobody waits for a lock in PostgreSQL. The dispatch worker and the publisher have plenty of room.
- **Two runs of the same version differ more than the two versions.** So there is no winner, and the honest answer is a range: one API process gives way between **6 and 12 orders per
  second**. In the longer tests above, 6 per second were no problem in any of five runs of a minute each.
- The second run of the last release was disturbed: PostgreSQL suddenly needed 130 % of a core for the same work. It was the first test after the computer had been idle for hours. The result
  stays in the table, but it says more about the computer than about the program.
- **A second API process** (`WEB_CONCURRENCY=2`) helps: at 9 orders per second, 95 of 100 orders are still placed within 49 ms. At 12, this computer as a whole was busy: it also has
  to play thousands of customers and riders.
- **Too much traffic makes the system slow, but not wrong.** All 16 rules held in every one of these tests. After the worst run of the final version, the open searches went down from 114 to 0
  by themselves within about 45 seconds. When the test stopped waiting, all 455 orders had a rider, and 17 of them were still on their way.

## Ten minutes without a break

10 minutes with 3 orders per second, 500 riders and about 283 live connections: 135,521 requests and 1,750 orders. The test is divided into three equal parts. If something
grew or got slower, the last part would show it. Milliseconds: p50 / p95 / p99.

|  | First third | Second third | Last third |
|---|---:|---:|---:|
| Place an order | 11 / 18 / 32 | 11 / 18 / 38 | 11 / 19 / 30 |
| Payment message | 11 / 18 / 33 | 11 / 19 / 30 | 11 / 18 / 49 |
| Change of status | 9.8 / 16 / 26 | 9.9 / 17 / 36 | 9.8 / 17 / 41 |
| Position of a rider | 1.6 / 3.0 / 5.1 | 1.6 / 3.0 / 5.4 | 1.6 / 3.0 / 5.7 |
| Offers of a rider | 3.4 / 5.8 / 9.9 | 3.8 / 6.3 / 11 | 3.8 / 6.4 / 12 |
| Accept an offer | 22 / 34 / 50 | 22 / 36 / 67 | 21 / 35 / 69 |
| Read an order | 4.1 / 7.2 / 11 | 4.1 / 7.5 / 11 | 4.2 / 7.8 / 14 |
| Live connection until the snapshot | 68 / 116 / 125 | 69 / 118 / 128 | 64 / 116 / 121 |
| READY to the first offer | 158 / 250 / 269 | 163 / 252 / 273 | 161 / 252 / 283 |
| API, share of one core | 41 % | 41 % | 41 % |
| Memory of the API | 88 MiB | 91 MiB | 88 MiB |
| Memory of the publisher | 44 MiB | 45 MiB | 40 MiB |
| Memory of the dispatch worker | 50 MiB | 49 MiB | 46 MiB |
| Memory of PostgreSQL | 395 MiB | 413 MiB | 423 MiB |
| Memory of Redis | 13 MiB | 13 MiB | 14 MiB |
| PostgreSQL connections | 24 | 24 | 25 |
| Open files of the API | 409 | 396 | 408 |
| Failed requests | 0 | 0 | 0 |

1,750 of 1,750 orders were delivered. Speed, processor and the memory of our own programs stay the same. PostgreSQL grew from 395 to 423 MiB. That is
expected: it keeps what it has read in memory, up to a fixed size. Ten minutes are too short to see where this ends.

## Processor, memory and connections

Processor, in percent of **one** core: mean / most.

|  | 1 order/s | 3 orders/s | 6 orders/s |
|---|---:|---:|---:|
| API | 18 / 23 % | 39 / 42 % | 57 / 64 % |
| Dispatch worker | 2.8 / 6.9 % | 6.0 / 9.9 % | 10 / 17 % |
| Publisher | 2.2 / 2.9 % | 2.2 / 3.0 % | 2.3 / 3.5 % |
| PostgreSQL | 7.9 / 18 % | 15 / 22 % | 23 / 33 % |
| Redis | 2.3 / 3.8 % | 3.3 / 5.6 % | 3.2 / 5.5 % |
| Load generator (not part of the system) | 1.9 / 2.5 % | 3.7 / 4.4 % | 5.1 / 5.9 % |

Memory in MiB: mean / most.

|  | 1 order/s | 3 orders/s | 6 orders/s |
|---|---:|---:|---:|
| API | 73 / 76 | 79 / 84 | 96 / 101 |
| Dispatch worker | 51 / 76 | 50 / 76 | 52 / 76 |
| Publisher | 44 / 46 | 44 / 47 | 45 / 46 |
| PostgreSQL | 379 / 390 | 384 / 399 | 390 / 398 |
| Redis | 13 / 19 | 13 / 13 | 13 / 13 |

Connections and queues, the largest value of each test:

|  | 1 order/s | 3 orders/s | 6 orders/s |
|---|---:|---:|---:|
| PostgreSQL connections, of 100 allowed | 24 | 24 | 24 |
| … of them waiting for a lock | 0 | 1 | 0 |
| Redis connections | 9 | 12 | 18 |
| Events that wait for the publisher | 2 | 3 | 3 |
| Messages that wait for the worker | 0 | 0 | 0 |
| Searches that are due | 1 | 1 | 1 |
| Age of the oldest waiting event, in seconds | 0.1 | 0.2 | 0.2 |

The queues stay practically empty, so the background work keeps up with the orders.

## Correctness

A system can be fast and wrong. So 16 rules are checked over all orders in the database, every ten seconds and at the end: **298 checks over 5,944 orders, 0 broken rules.**

| The task asks for | Rules that prove it |
|---|---|
| No duplicate assignments | One accepted offer per order, and the assigned rider is the one who accepted |
| No rider over capacity | Never more active orders than allowed |
| No invalid status changes | Every change follows PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED, none twice, the history ends with the current status, and nothing is accepted before it is paid |
| No duplicate orders | One order per customer and `Idempotency-Key`, although 5 % of the requests were sent twice |
| Nothing leaks between demonstrations | No order with people of another demonstration, and none offered there |
| No lost work | One READY event and one search per order, and no order is left without a rider |
| Payments | Counted once, and no order is paid without a payment message |
| Offers | None accepted after its end, and none open after the search has ended |

A checker that never complains would prove nothing. `tests/integration/test_load_test_rules.py` therefore breaks each rule once on purpose, and each time exactly the right rule complains.

## Comparison with earlier results

### Under traffic: last release and final version, on the same day

Between the two lie demonstrations with isolation, limits, the control center, signs of life of the workers, and all protections of Task 16. Do they cost speed? p95 in milliseconds, two runs each:

|  | 3 orders/s: last release | 3 orders/s: final | 6 orders/s: last release | 6 orders/s: final |
|---|---:|---:|---:|---:|
| Place an order | 18 · 18 | 19 · 17 | 40 · 19 | 23 · 22 |
| Payment message | 18 · 20 | 17 · 23 | 33 · 18 | 24 · 25 |
| Change of status | 17 · 16 | 18 · 17 | 27 · 17 | 19 · 18 |
| Position of a rider | 2.9 · 2.8 | 2.9 · 2.9 | 3.5 · 2.5 | 2.8 · 2.9 |
| Offers of a rider | 5.8 · 5.7 | 5.9 · 6.1 | 9.8 · 6.6 | 7.2 · 7.1 |
| Accept an offer | 39 · 38 | 39 · 37 | 60 · 34 | 45 · 43 |
| Read an order | 7.4 · 8.0 | 7.7 · 8.5 | 12 · 8.2 | 9.6 · 10 |
| Live connection until the snapshot | 111 · 111 | 116 · 116 | 121 · 116 | 121 · 121 |
| READY to the first offer | 260 · 252 | 254 · 249 | 275 · 254 | 266 · 258 |
| API, share of one core | 39 · 39 % | 39 · 39 % | 57 · 55 % | 57 · 58 % |

**No difference that is larger than the difference between two runs of the same version.**

### Every request alone, as fast as possible

Here nobody waits for a planned moment: 8 clients send one request after the other. This shows small differences that real traffic hides. Requests per second, two runs each:

| Request | Last release | Before the optimisation | Final | Final compared with the last release |
|---|---:|---:|---:|---:|
| Place an order | 469 · 406 | 438 · 420 | 439 · 397 | −4 % |
| Payment message | 438 · 462 | 448 · 455 | 464 · 457 | +2 % |
| Change of status | 484 · 513 | 471 · 499 | 478 · 500 | −2 % |
| Position of a rider | 1,816 · 1,777 | 1,549 · 1,536 | 1,676 · 1,589 | −9 % |
| Offers of a rider | 790 · 928 | 787 · 906 | 760 · 874 | −5 % |
| Accept an offer | 210 · 184 | 205 · 147 | 210 · 183 | 0 % |
| Read an order | 911 · 884 | 890 · 849 | 872 · 886 | −2 % |

- Differences of up to about 5 % are chance: two runs of the same version often differ by more.
- **One difference is real, because all runs agree: position reports.** They were 14 % slower before the optimisation, and are 9 % slower now. That is still about 1,600 per second, and 1,000
  riders send 200. Where this time goes, and what was done about it: [see below](#position-reports-the-same-question-asked-twice).
- The tests under traffic were made before this optimisation. So their results are, if anything, slightly too careful.

### Earlier reports

3 orders per second, p95 in milliseconds:

|  | Task 10, mains power | Task 10, battery | Last release, today | Final, today |
|---|---:|---:|---:|---:|
| Place an order | 17 | 198 | 18 | 19 |
| Payment message | 22 | 318 | 18 | 17 |
| Position of a rider | 2.6 | 41 | 2.9 | 2.9 |
| Offers of a rider | 5.0 | 141 | 5.8 | 5.9 |
| Accept an offer | 26 | 554 | 39 | 39 |
| Live connection until the snapshot | 107 | 388 | 111 | 116 |
| READY to the first offer | 234 | 679 | 260 | 254 |
| API, share of one core | 33 % | 47 % | 39 % | 39 % |

- Today's values on **battery** are close to those of Task 10 on **mains power**, and the API needs a few percent more of the slower processor.
- The battery values of Task 10 were bad for another reason: the computer was already busy with something else before the test started (load 6 to 9, today less than 4). That is why old values
  must never be compared directly with new ones, and why the last release was measured again today.
- Task 14 measured the control center in the same way (40 seconds, ten viewers) and found no effect on the orders either. See [above](#people-who-watch-the-control-center).

## What was optimised, and what was not

### At the expected load: no bottleneck

Nothing was too slow at 3 or 6 orders per second. So no query, no index and no pool was changed: a change without a measured need only adds risk. This is what was examined:

| Examined | Measured | Decision |
|---|---|---|
| Query plans (`EXPLAIN ANALYZE` with 52,260 orders) | Every frequent query finds the orders through an index and takes 0.01 to 0.65 ms | Nothing to do |
| Existing indexes | Without `ix_outbox_events_order_id`, the search for lost messages, which runs every 30 seconds, would read every event of the past: 13 instead of 0.18 ms | All indexes stay |
| New indexes for the cleanup of old demonstrations | Four more would speed it up from 83 to 25 ms for each demonstration. But then every new order would have to maintain them | Not added. The cleanup runs once a night |
| One query for each row (the *N+1 problem*) | The control center needs the same number of queries for 1 order and for 6, which an automated test checks. Lists of orders and offers need one query | Nothing to do |
| Connections to PostgreSQL | At most 24 in use. Our programs may open 60, and PostgreSQL allows 100. Nobody waited for one | Unchanged |
| Connections to Redis | 9 to 18 | Unchanged |
| Pauses of the workers | The publisher looks for events four times per second. That pause is 125 of the 167 ms until the first offer | Unchanged. A quarter of a second does not matter here |
| Questions of the control center | 95 of 100 are answered within 68 ms or less. Ten viewers need about 1 % of a processor core | Unchanged |
| Memory of the live connections | See [above](#live-connections) | Unchanged |
| Checks of every request | See [the next section](#position-reports-the-same-question-asked-twice) | One of them improved |

### Position reports: the same question asked twice

This is the most frequent request by far, and it had become slower than in the last release. Its processing time was measured inside a single process, without any server in between, and then single checks
were switched off to see what each one costs:

| Processing time of one position report, in microseconds | |
|---|---:|
| Last release | 269 |
| Before the optimisation | 323 |
| **Final** | **299** |

Most of the difference came from a tiny check: "does this rider report too often?" The check itself is only a comparison. But FastAPI walks through the complete chain "is there a token, is it valid, who is it?"
every time it meets a check that builds on it, even if it knows the answer already. And our new check hung *beside* the role check, so the chain was walked twice, like a visitor who has to show their passport
again at every door of the same building. Now the new check stands *behind* the role check, in the same chain. Nobody is let in who was refused before, and all tests of access and limits still pass.

The rest, about 30 microseconds, pays for the size limit of requests and for the separation of the demonstrations. That stays: protection is not traded for speed.

### After a hiccup of PostgreSQL: 25 seconds became 0.1

A browser test failed now and then while the computer was busy. The log showed the reason: a query of the dispatch worker took longer than its time limit of 5 seconds. The worker had
*reserved* the search for 30 seconds, so that no second worker does the same work. After the error it forgot about it, and the order had to wait until the reservation ended.

Now the worker gives the reservation back, like somebody who cancels a table at a restaurant instead of just not coming. The publisher does the same with its events. The test locks a table for
6 seconds, so that a query must fail, and measures how long the order still waits **after that**:

| | Last release | Final |
|---|---:|---:|
| From the end of the hiccup to the first offer | 24.7 s | 0.1 s |
| Orders delivered, broken rules | 1 of 1, 0 | 1 of 1, 0 |

This is safe: every reservation has a secret number, and only its owner can give it back. If the failed query was saved after all, the number is already gone, and nothing happens. To repeat it:
`uv run python -m load_testing crashes --env isolated`.

## What this means for a server

### A trial with the production containers

The tests above run our programs directly on the computer. So the real production setup was tried as well: Nginx with HTTPS, API, publisher, worker, PostgreSQL and Redis in containers, and all of them
together limited to **two processor cores**. 20 demonstrations ran at once, as many as the server allows, with one customer, one restaurant, three riders and an open control center each:

| | |
|---|---:|
| Requests | 7,975 in 88 seconds, none failed or refused |
| Orders | 117 of 117 delivered |
| Place an order, p50 / p95 | 15 / 202 ms |
| Accept an offer, p50 / p95 | 21 / 61 ms |
| From a change until the page of the customer has it, p50 / p95 | 68 / 138 ms |

| Container | Processor, of one core: mean / most | Memory in MiB: mean / most |
|---|---:|---:|
| Nginx | 4.0 / 15 % | 48 / 50 |
| API | 33 / 56 % | 88 / 100 |
| Publisher | 2.1 / 4.9 % | 57 / 58 |
| Dispatch worker | 3.2 / 13 % | 68 / 69 |
| PostgreSQL | 8.4 / 18 % | 157 / 176 |
| Redis | 1.0 / 3.8 % | 17 / 17 |
| **Together** | **51 / 82 %** | **436 / 466** |

### Recommendation: 2 virtual processors and 4 GiB of memory

At Azure, this is for example the size `Standard_B2als_v2`.

- **Memory:** the containers need at most 466 MiB. Building the website needs up to 527 MiB more, and Linux and Docker want their share. 2 GiB would be tight, 4 GiB
  leave room.
- **Processor:** a full house needs about half of one core of this computer on average. We *estimate* that one virtual processor of a small server does a third to a half of what such a core does. Then a
  full house keeps 1 to 1.5 of the 2 virtual processors busy.
- **Saved power:** the `B` sizes are cheap because they may use only a part of their processors all the time, here 30 %. While they have little to do, they save *credits*, and spend them when there is more
  to do. According to [Microsoft](https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/general-purpose/basv2-series), this size saves 36 credits per hour, and at most 864. *Calculated* from that, full
  savings last for more than 15 hours of a full house. **But a new server starts with only 60 credits**, enough for one to two hours. So start it at least a day before the judges come.
- **Disk:** the four images take 1.3 GB, plus the intermediate results of building them: keep 10 GB free. 50,000 orders with their complete history need about 140 MB.
- **More power, if it is ever needed:** set `WEB_CONCURRENCY=2` for a second API process, then take a larger server. The database is far from its limit.

All of this has to be checked on the real server: `docker stats` shows the same numbers there.

## Limitations

- **One computer plays all roles**: customers, riders, server and databases. There is no real network in between, which makes the results better, and all of them share one
  processor, which makes them worse.
- **Low power mode and a full memory.** Another day, another result: the numbers of Task 10 show how much the state of this computer changes them. That is why the old version was measured
  again today.
- **The longest test took ten minutes.** It says nothing about a whole day: about slow growth of tables over weeks, log files, or certificates that expire.
- **Shortened deliveries** need fewer live connections than real ones. The tests with up to 1,000 connections make up for that.
- **Simulated people** are more regular than real ones.
- **The public server has another processor.** What it can do has to be measured there.

## Repeating the measurements

```bash
uv run python -m load_testing up                      # once: PostgreSQL 5444 and Redis 6390, with 50,000 old orders
uv run python -m load_testing run peak --env isolated --output reports/final_benchmark_results.json
uv run python -m load_testing down                    # removes everything again
```

All commands, options, and how to compare two versions: [reference](../docs/reference.md#load-testing). Without `--output`, the results go to a file that Git ignores, so a quick
try never overwrites the published numbers.
