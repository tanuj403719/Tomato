# Performance report

Tomato Live, Task 10. Measured on 2026-12-26 on one laptop. All numbers come from
[benchmark_results.json](benchmark_results.json) and were measured, unless the text says *calculated*.

## Summary

| Question | Answer |
|---|---|
| Does it handle 50,000 orders per day (0.6 per second)? | **Yes, with a reserve, in tests of one to two minutes.** The API used 16 % of one processor core. With 600 riders and 1,064 open streams, as many as with real delivery times, it used 38 % |
| 5 times the average (3 orders/s, 500 riders)? | **Yes.** No failed request, p95 below 27 ms for all ordinary requests |
| 10 times (6 orders/s, 2000 riders, about 663 streams)? | **Yes**, on mains power with one API process (62 % of a core on average, 70 % at most). With two processes there is a comfortable reserve |
| Where is the limit? | Between 12 and 15 orders/s for **one** API process |
| What gives way first? | The processor time of the API process: Python uses one core per process. PostgreSQL and Redis were never the limit |
| Did anything go wrong under load? | **No.** 8,835 orders were created in all tests of this file, and no rule was broken: one rider per order, never too many orders per rider, one payment, one job |
| Does it recover from failures? | **Yes**, from every one that was tested, without losing an order |

**The most important limits of these results:** everything ran on the same laptop, deliveries took 15 to
35 seconds instead of half an hour, and the longest test was 5 minutes. See
[Limitations](#limitations).

## Environment

| | |
|---|---|
| Computer | Apple M2, 8 cores (4 fast, 4 efficient), 8 GB memory, macOS 26.5.2 |
| Docker | 29.7.2; 8 processors and 3.8 GB memory for all containers |
| Software | Python 3.12.12, PostgreSQL 16.16, Redis 8.12.2 (append-only file, written every second), Uvicorn with uvloop |
| Programs | 1 API process, 1 publisher, 1 dispatch worker, unless stated |
| Database pool | At most 20 connections per process, so 60 of PostgreSQL's 100 with three processes |
| Data | 50,000 delivered orders of the past, and new test users |
| Beside the tests | Other programs of the user kept running. macOS reported elevated memory pressure (level 2 of 4) during all tests |

The load generator, the API, PostgreSQL and Redis share the processor. The generator needed
6.1 % of a core in the test `heavy`, and 99 % of the requests
left at most 1.2 ms late, so it did not distort the results.

**Power:** the first half of the tests ran on battery with macOS low power mode, in which the processor is
about a third slower. When the charger was connected, the complete comparison was repeated. The older results
are kept with the prefix `battery:`. They show what a weaker computer does.

## Workload

- **Average:** 50,000 orders per day / 86,400 s = 0.58 orders/s.
- **Peaks of 5 and 10 times** are *proposed load assumptions, not confirmed assignment requirements*.
- **Riders** send a location every 5 seconds. If they have room, they also ask for offers after each location.
  This is our assumption about the app. It doubles the number of rider requests.
- **Customers** follow their order through a stream. In addition, there are deliveries that are on their way
  during the whole test, so that enough streams are open.
- **Arrivals** are random with a fixed average (a Poisson process), and do not wait for earlier requests.
- **Shortened times:** cooking 3 to 6 s, thinking 0.5 to 3 s, pick-up 4 to 8 s, ride 8 to 15 s. An offer lasts
  10 s instead of 30.
- **Disturbances:** 10 % ignored offers, 5 % repeated requests, lost streams, 5 % strangers.

## Results by profile

One stage per row. "Failed" are technical errors and timeouts. The expected rejections 403 and 409 are not
failures; they are listed with the requests below. "Dropped" is load that the generator did not send, because
the previous request of the same rider, or 500 requests of all, were still waiting for an answer.

| Test | Orders/s planned | created | delivered | Locations/s planned | stored | Open streams | Requests/s | Failed | Share | Dropped |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| smoke | 0.6 | 0.35 | 0.00 | 6.0 | 6.0 | 18 | 15 | 0 | 0.00% | 0 |
| expected | 0.6 | 0.59 | 0.53 | 20 | 20 | 67 | 45 | 0 | 0.00% | 0 |
| average day with 1,050 streams | 0.6 | 0.55 | 0.43 | 120 | 120 | 1,064 | 247 | 0 | 0.00% | 0 |
| peak | 3.0 | 2.87 | 1.88 | 100 | 100 | 171 | 225 | 0 | 0.00% | 0 |
| heavy | 6.0 | 5.98 | 4.48 | 400 | 400 | 663 | 854 | 0 | 0.00% | 0 |
| heavy, second run | 6.0 | 5.95 | 4.18 | 400 | 400 | 658 | 854 | 0 | 0.00% | 0 |
| heavy, 2 API processes | 6.0 | 6.37 | 4.33 | 400 | 400 | 665 | 856 | 0 | 0.00% | 0 |
| peak, 3 offers at once | 3.0 | 2.80 | 2.05 | 100 | 100 | 167 | 227 | 0 | 0.00% | 0 |
| spike: before | 0.6 | 0.50 | 0.00 | 100 | 100 | 109 | 204 | 0 | 0.00% | 0 |
| spike: spike | 12 | 12.60 | 0.50 | 100 | 100 | 229 | 282 | 0 | 0.00% | 0 |
| spike: after | 0.6 | 0.37 | 6.40 | 100 | 100 | 233 | 219 | 0 | 0.00% | 0 |
| stress: step 1 | 3.0 | 3.00 | 0.07 | 100 | 100 | 178 | 220 | 0 | 0.00% | 0 |
| stress: step 2 | 6.0 | 4.71 | 1.96 | 200 | 200 | 348 | 438 | 0 | 0.00% | 0 |
| stress: step 3 | 9.0 | 8.98 | 3.28 | 300 | 300 | 539 | 664 | 0 | 0.00% | 0 |
| stress: step 4 | 12 | 13.45 | 5.49 | 400 | 400 | 775 | 905 | 0 | 0.00% | 0 |
| stress: step 5 | 15 | 14.21 | 7.86 | 500 | 475 | 975 | 1,058 | 10 | 0.06% | 379 |
| stress, second run: step 1 | 3.0 | 2.00 | 0.07 | 100 | 100 | 171 | 212 | 0 | 0.00% | 0 |
| stress, second run: step 2 | 6.0 | 6.09 | 2.03 | 200 | 200 | 343 | 446 | 0 | 0.00% | 0 |
| stress, second run: step 3 | 9.0 | 8.12 | 2.69 | 300 | 300 | 518 | 661 | 0 | 0.00% | 0 |
| stress, second run: step 4 | 12 | 11.53 | 6.09 | 400 | 400 | 754 | 891 | 0 | 0.00% | 0 |
| stress, second run: step 5 | 15 | 14.08 | 7.33 | 500 | 477 | 950 | 1,064 | 5 | 0.03% | 336 |
| soak: third 1 | 3.0 | 3.25 | 2.65 | 100 | 100 | 289 | 228 | 0 | 0.00% | 0 |
| soak: third 2 | 3.0 | 3.26 | 3.24 | 100 | 100 | 296 | 230 | 0 | 0.00% | 0 |
| soak: third 3 | 3.0 | 2.90 | 3.05 | 100 | 100 | 287 | 227 | 0 | 0.00% | 0 |

Orders are "delivered" later than they are created, so the rate of a short stage is lower. What counts is
the final balance:

| Test | Planned | Dropped | Given up | Created | Paid | READY | Assigned | Delivered | Unfinished | Checks | Violations |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| smoke | 11 | 0 | 0 | 11 | 11 | 11 | 11 | 11 | 0 | 8 | 0 |
| expected | 65 | 0 | 0 | 65 | 65 | 65 | 65 | 65 | 0 | 15 | 0 |
| average day with 1,050 streams | 36 | 0 | 0 | 36 | 36 | 36 | 36 | 36 | 0 | 13 | 0 |
| peak | 195 | 0 | 0 | 195 | 195 | 195 | 195 | 195 | 0 | 12 | 0 |
| heavy | 435 | 0 | 0 | 435 | 435 | 435 | 435 | 435 | 0 | 13 | 0 |
| heavy, second run | 426 | 0 | 0 | 426 | 426 | 426 | 426 | 426 | 0 | 13 | 0 |
| heavy, 2 API processes | 451 | 0 | 0 | 451 | 451 | 451 | 451 | 451 | 0 | 13 | 0 |
| peak, 3 offers at once | 192 | 0 | 0 | 192 | 192 | 192 | 192 | 192 | 0 | 11 | 0 |
| spike | 281 | 0 | 0 | 281 | 281 | 281 | 281 | 281 | 0 | 15 | 0 |
| stress | 731 | 9 | 0 | 722 | 722 | 722 | 722 | 722 | 0 | 16 | 0 |
| stress, second run | 700 | 12 | 0 | 688 | 688 | 688 | 688 | 688 | 0 | 15 | 0 |
| soak | 975 | 0 | 0 | 975 | 975 | 975 | 975 | 975 | 0 | 37 | 0 |

The guarantees were checked in the database every 10 seconds during the test (column "Checks") and once at
the end over all orders.

**Unfinished orders.** The table shows the new code on mains power: nothing stayed open. Three other cases did leave open orders, 60 seconds
after the end of the traffic, when the test stops waiting:

- *Old code, second stress run:* 1 of 682. It had a rider but was not delivered. In the overloaded step, one status request of a rider
  timed out. That is probably the reason, but it was not proven.
- *`heavy` on battery with low power mode:* 127 and 86 with the old code, 70 and 29 with the new code. The API was overloaded.
- *One extra `smoke` run (its result was replaced by a later one):* 1 of 14. Only one rider was near, and that rider was full. The search
  continued, and the order got its rider after the test.

## Latency by request

Milliseconds, measured by the client. The columns p50, p95 and p99 mean: 50, 95 and 99 of 100 requests were at
least this fast.

### `expected`: average load

| Request | Sent | OK | 403/409 | Failed | Timeouts | Per s | Mean | p50 | p95 | p99 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `GET /api/orders/{id}` | 64 | 59 | 5 | 0 | 0 | 0.6 | 5.5 | 4.8 | 9.8 | 16 | 16 |
| `GET /api/orders/{id}/track (until the snapshot)` | 79 | 74 | 5 | 0 | 0 | 0.8 | 57 | 48 | 123 | 128 | 128 |
| `GET /api/riders/{id}/offers` | 1,940 | 1,940 | 0 | 0 | 0 | 19 | 5.5 | 5.2 | 8.5 | 11 | 95 |
| `POST /api/orders` | 62 | 62 | 0 | 0 | 0 | 0.6 | 17 | 15 | 27 | 49 | 49 |
| `POST /api/orders/{id}/status` | 234 | 234 | 0 | 0 | 0 | 2.3 | 15 | 14 | 24 | 31 | 96 |
| `POST /api/payments/webhook` | 61 | 61 | 0 | 0 | 0 | 0.6 | 15 | 14 | 22 | 56 | 56 |
| `POST /api/riders/{id}/location` | 2,000 | 2,000 | 0 | 0 | 0 | 20 | 3.5 | 3.3 | 5.5 | 7.2 | 50 |
| `POST /api/riders/{id}/offers/{id}/accept` | 71 | 66 | 5 | 0 | 0 | 0.7 | 29 | 28 | 47 | 60 | 60 |

### Average load with 600 riders and 1,064 open streams

| Request | Sent | OK | 403/409 | Failed | Timeouts | Per s | Mean | p50 | p95 | p99 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `GET /api/orders/{id}` | 36 | 33 | 3 | 0 | 0 | 0.6 | 3.8 | 2.9 | 11 | 14 | 14 |
| `GET /api/orders/{id}/track (until the snapshot)` | 239 | 236 | 3 | 0 | 0 | 4.0 | 79 | 73 | 147 | 194 | 196 |
| `GET /api/riders/{id}/offers` | 7,129 | 7,129 | 0 | 0 | 0 | 119 | 3.4 | 2.9 | 6.3 | 13 | 214 |
| `POST /api/orders` | 36 | 36 | 0 | 0 | 0 | 0.6 | 12 | 11 | 31 | 33 | 33 |
| `POST /api/orders/{id}/status` | 119 | 119 | 0 | 0 | 0 | 2.0 | 11 | 9.2 | 17 | 30 | 93 |
| `POST /api/payments/webhook` | 34 | 34 | 0 | 0 | 0 | 0.6 | 18 | 10 | 37 | 218 | 220 |
| `POST /api/riders/{id}/location` | 7,201 | 7,201 | 0 | 0 | 0 | 120 | 2.4 | 1.5 | 3.6 | 26 | 182 |
| `POST /api/riders/{id}/offers/{id}/accept` | 32 | 31 | 1 | 0 | 0 | 0.5 | 22 | 22 | 39 | 47 | 47 |

### `peak`: 5 times

| Request | Sent | OK | 403/409 | Failed | Timeouts | Per s | Mean | p50 | p95 | p99 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `GET /api/orders/{id}` | 182 | 173 | 9 | 0 | 0 | 3.0 | 3.4 | 3.0 | 5.3 | 11 | 19 |
| `GET /api/orders/{id}/track (until the snapshot)` | 206 | 197 | 9 | 0 | 0 | 3.4 | 59 | 59 | 107 | 111 | 112 |
| `GET /api/riders/{id}/offers` | 5,978 | 5,978 | 0 | 0 | 0 | 100 | 3.1 | 2.8 | 5.0 | 11 | 85 |
| `POST /api/orders` | 186 | 186 | 0 | 0 | 0 | 3.1 | 9.1 | 8.2 | 17 | 28 | 38 |
| `POST /api/orders/{id}/status` | 605 | 605 | 0 | 0 | 0 | 10 | 8.8 | 7.8 | 15 | 22 | 108 |
| `POST /api/payments/webhook` | 181 | 181 | 0 | 0 | 0 | 3.0 | 11 | 8.2 | 22 | 64 | 102 |
| `POST /api/riders/{id}/location` | 6,001 | 6,001 | 0 | 0 | 0 | 100 | 1.6 | 1.4 | 2.6 | 4.9 | 56 |
| `POST /api/riders/{id}/offers/{id}/accept` | 181 | 172 | 9 | 0 | 0 | 3.0 | 17 | 17 | 26 | 46 | 58 |

### `heavy`: 10 times, one API process

| Request | Sent | OK | 403/409 | Failed | Timeouts | Per s | Mean | p50 | p95 | p99 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `GET /api/orders/{id}` | 377 | 359 | 18 | 0 | 0 | 6.3 | 5.2 | 3.3 | 13 | 46 | 156 |
| `GET /api/orders/{id}/track (until the snapshot)` | 493 | 475 | 18 | 0 | 0 | 8.2 | 66 | 65 | 121 | 186 | 260 |
| `GET /api/riders/{id}/offers` | 23,870 | 23,870 | 0 | 0 | 0 | 398 | 3.6 | 2.2 | 11 | 27 | 142 |
| `POST /api/orders` | 378 | 378 | 0 | 0 | 0 | 6.3 | 10 | 7.4 | 22 | 86 | 95 |
| `POST /api/orders/{id}/status` | 1,325 | 1,325 | 0 | 0 | 0 | 22 | 11 | 6.8 | 30 | 107 | 177 |
| `POST /api/payments/webhook` | 375 | 375 | 0 | 0 | 0 | 6.2 | 12 | 7.4 | 35 | 107 | 165 |
| `POST /api/riders/{id}/location` | 24,001 | 24,001 | 0 | 0 | 0 | 400 | 2.1 | 0.8 | 4.5 | 41 | 206 |
| `POST /api/riders/{id}/offers/{id}/accept` | 417 | 379 | 38 | 0 | 0 | 6.9 | 23 | 16 | 60 | 210 | 293 |

### `heavy`, two API processes

| Request | Sent | OK | 403/409 | Failed | Timeouts | Per s | Mean | p50 | p95 | p99 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `GET /api/orders/{id}` | 400 | 382 | 18 | 0 | 0 | 6.7 | 3.9 | 2.9 | 8.2 | 14 | 39 |
| `GET /api/orders/{id}/track (until the snapshot)` | 512 | 494 | 18 | 0 | 0 | 8.5 | 66 | 65 | 116 | 190 | 240 |
| `GET /api/riders/{id}/offers` | 23,865 | 23,865 | 0 | 0 | 0 | 398 | 3.5 | 2.2 | 9.0 | 26 | 146 |
| `POST /api/orders` | 401 | 401 | 0 | 0 | 0 | 6.7 | 11 | 7.2 | 33 | 59 | 88 |
| `POST /api/orders/{id}/status` | 1,361 | 1,361 | 0 | 0 | 0 | 23 | 9.9 | 6.7 | 25 | 71 | 173 |
| `POST /api/payments/webhook` | 397 | 397 | 0 | 0 | 0 | 6.6 | 11 | 7.7 | 23 | 81 | 139 |
| `POST /api/riders/{id}/location` | 24,000 | 24,000 | 0 | 0 | 0 | 400 | 1.6 | 0.8 | 3.1 | 12 | 121 |
| `POST /api/riders/{id}/offers/{id}/accept` | 413 | 387 | 26 | 0 | 0 | 6.9 | 21 | 16 | 56 | 105 | 289 |

### Each endpoint alone

How fast is one endpoint if nothing else happens? Each client waits for its answer before it sends again (a
closed loop). So this shows the largest throughput, not a realistic day.

| Clients | Request | Per second, before (2 runs) | Per second, after (2 runs) | p50 ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|---:|---:|
| 1 at a time | `POST /api/orders` | 242 / 225 | 251 / 247 | 3.6 | 5.4 | 6.7 |
| 1 at a time | `POST /api/payments/webhook` | 264 / 240 | 241 / 260 | 3.6 | 5.3 | 6.4 |
| 1 at a time | `POST /api/orders/{id}/status` | 284 / 282 | 279 / 276 | 3.3 | 5.2 | 8.3 |
| 1 at a time | `POST /api/riders/{id}/location` | 1,468 / 1,508 | 1,511 / 1,499 | 0.7 | 0.8 | 1.0 |
| 1 at a time | `GET /api/riders/{id}/offers` | 382 / 360 | 357 / 357 | 2.8 | 3.5 | 5.7 |
| 1 at a time | `GET /api/orders/{id}` | 420 / 487 | 397 / 470 | 2.0 | 2.9 | 3.4 |
| 1 at a time | `POST /api/riders/{id}/offers/{id}/accept` | 114 / 102 | 96 / 100 | 8.7 | 15 | 21 |
| 8 at a time | `POST /api/orders` | 673 / 661 | 680 / 677 | 11 | 16 | 27 |
| 8 at a time | `POST /api/payments/webhook` | 669 / 654 | 699 / 662 | 12 | 15 | 19 |
| 8 at a time | `POST /api/orders/{id}/status` | 726 / 728 | 752 / 709 | 11 | 15 | 24 |
| 8 at a time | `POST /api/riders/{id}/location` | 2,507 / 2,413 | 2,732 / 2,593 | 2.8 | 4.3 | 8.3 |
| 8 at a time | `GET /api/riders/{id}/offers` | 1,035 / 1,013 | 1,113 / 1,264 | 6.1 | 8.2 | 11 |
| 8 at a time | `GET /api/orders/{id}` | 1,231 / 1,289 | 769 / 1,321 | 5.9 | 7.7 | 9.4 |
| 8 at a time | `POST /api/riders/{id}/offers/{id}/accept` | 303 / 305 | 264 / 313 | 25 | 30 | 42 |
| 20 at a time | `GET /api/orders/{id}/track (until the snapshot)` | 154 / 148 | 174 / 177 | 111 | 133 | 133 |

p50, p95 and p99 belong to the last run of the new code. The columns with two values are repetitions, which show how much the results
vary. In one run of the new code, `GET /api/orders/{id}` reached only 769 per second. Its code did not change, and the repetition did not
confirm it.

## Dispatch

Technical times, without the time in which riders think. Milliseconds.

| Test | READY to published in Redis, mean / p95 | published to job saved, mean / p95 | job saved to first offer, mean / p95 | READY to first offer, mean / p95 | READY to assignment incl. thinking, mean | Search p50 | Search p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| smoke | 126 / 217 | 2.1 / 8.5 | 38 / 50 | 166 / 262 | 7,274 | 6.2 | 16 |
| expected | 118 / 217 | 1.2 / 4.0 | 37 / 51 | 156 / 250 | 5,749 | 5.4 | 11 |
| average day with 1,050 streams | 135 / 213 | 1.4 / 5.3 | 25 / 32 | 162 / 234 | 5,394 | 4.2 | 7.2 |
| peak | 114 / 206 | 1.3 / 5.6 | 26 / 41 | 140 / 234 | 5,548 | 3.3 | 5.8 |
| heavy | 121 / 210 | 3.6 / 12 | 34 / 68 | 158 / 245 | 5,903 | 3.4 | 6.2 |
| heavy, second run | 123 / 211 | 3.5 / 12 | 35 / 62 | 162 / 249 | 5,782 | 3.6 | 7.0 |
| heavy, 2 API processes | 126 / 221 | 4.1 / 15 | 40 / 83 | 171 / 269 | 5,924 | 3.7 | 9.8 |
| peak, 3 offers at once | 119 / 209 | 2.0 / 7.7 | 28 / 52 | 148 / 236 | 3,094 | 3.5 | 5.8 |
| spike | 124 / 215 | 5.1 / 14 | 38 / 71 | 167 / 249 | 6,745 | 3.2 | 6.4 |
| stress | 129 / 232 | 6.7 / 23 | 50 / 114 | 186 / 298 | 8,069 | 3.9 | 6.8 |
| stress, second run | 130 / 228 | 6.1 / 21 | 53 / 117 | 189 / 305 | 7,672 | 3.8 | 6.8 |
| soak | 115 / 210 | 2.0 / 8.0 | 27 / 47 | 144 / 235 | 5,942 | 3.2 | 5.2 |

"Search" is the search for nearby riders, including the check of free places in PostgreSQL. The acceptance is the
request `.../accept` in the tables above.

### Sequential or parallel offers

The same load (`peak`), once with one rider at a time and once with three.

| | One after another | 3 at once |
|---|---:|---:|
| READY to first offer, mean ms | 140 | 148 |
| READY to assignment, mean ms (includes thinking) | 5,548 | 3,094 |
| READY to assignment, p95 ms | 14,230 | 5,748 |
| Offers per delivered order | 1.1 | 3.0 |
| Offers that ended without success | 21 | 384 |
| Violated rules | 0 | 0 |

Parallel offers find a rider sooner, because an ignored offer costs no waiting time. The price: most riders who
answer get "already taken". The default stays **sequential**. If the original assignment demands sequential
dispatch, the parallel mode does not fulfil it, however fast it is.

## Live tracking (SSE)

Milliseconds. "Replaced" are positions that a newer one replaced before the customer got them. This is intended.

| Test | Open streams, max | Snapshot p50 / p95 | Location until customer p50 / p95 / p99 | Delivery until customer p50 / p95 | Locations seen | Replaced | Reconnected | Failed attempts | Delivery reported | not in time | Unexpected ends |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| smoke | 21 | 38 / 113 | 14 / 64 / 75 | – / – | 43 | 0 | 0 | 0 | 0 | 0 | 0 |
| expected | 76 | 48 / 123 | 63 / 116 / 123 | 33 / 107 | 1,151 | 0 | 15 | 0 | 52 | 0 | 0 |
| average day with 1,050 streams | 1,072 | 73 / 147 | 67 / 121 / 179 | 64 / 114 | 12,698 | 0 | 203 | 0 | 26 | 0 | 0 |
| peak | 188 | 59 / 107 | 61 / 109 / 116 | 58 / 105 | 1,540 | 0 | 25 | 0 | 113 | 0 | 0 |
| heavy | 689 | 65 / 121 | 73 / 147 / 186 | 61 / 116 | 6,885 | 0 | 116 | 0 | 269 | 0 | 0 |
| heavy, second run | 687 | 67 / 136 | 69 / 144 / 186 | 58 / 109 | 6,808 | 0 | 118 | 0 | 251 | 0 | 0 |
| heavy, 2 API processes | 697 | 65 / 116 | 67 / 118 / 251 | 59 / 107 | 6,833 | 0 | 112 | 0 | 260 | 0 | 0 |
| peak, 3 offers at once | 183 | 56 / 109 | 61 / 109 / 116 | 51 / 105 | 1,547 | 0 | 22 | 0 | 122 | 0 | 0 |
| spike: before | 113 | 27 / 111 | 63 / 111 / 116 | – / – | 401 | 0 | 7 | 0 | 0 | 0 | 0 |
| spike: spike | 338 | 55 / 109 | 60 / 107 / 116 | 18 / 108 | 475 | 0 | 8 | 0 | 10 | 0 | 0 |
| spike: after | 356 | 51 / 105 | 59 / 109 / 116 | 56 / 105 | 1,480 | 0 | 13 | 0 | 256 | 0 | 0 |
| stress: step 1 | 196 | 48 / 114 | 59 / 109 / 118 | 9.0 / 9.0 | 436 | 0 | 7 | 0 | 1 | 0 | 0 |
| stress: step 2 | 365 | 64 / 114 | 59 / 107 / 116 | 47 / 107 | 935 | 0 | 7 | 0 | 30 | 0 | 0 |
| stress: step 3 | 571 | 64 / 114 | 65 / 123 / 169 | 59 / 105 | 1,412 | 0 | 18 | 0 | 49 | 0 | 0 |
| stress: step 4 | 822 | 114 / 277 | 78 / 176 / 241 | 63 / 166 | 1,931 | 0 | 25 | 0 | 85 | 0 | 0 |
| stress: step 5 | 1,014 | 1,298 / 4,519 | 760 / 1,679 / 2,398 | 760 / 2,216 | 1,852 | 0 | 23 | 4 | 108 | 0 | 0 |
| stress, second run: step 1 | 180 | 68 / 109 | 60 / 109 / 118 | 62 / 62 | 425 | 0 | 8 | 0 | 1 | 0 | 0 |
| stress, second run: step 2 | 364 | 80 / 133 | 60 / 109 / 123 | 71 / 103 | 919 | 0 | 11 | 0 | 31 | 0 | 0 |
| stress, second run: step 3 | 576 | 61 / 114 | 59 / 107 / 114 | 47 / 95 | 1,407 | 0 | 16 | 0 | 41 | 0 | 0 |
| stress, second run: step 4 | 787 | 107 / 306 | 73 / 166 / 214 | 71 / 153 | 1,900 | 0 | 32 | 0 | 93 | 0 | 0 |
| stress, second run: step 5 | 986 | 1,023 / 3,635 | 760 / 1,747 / 2,495 | 675 / 2,495 | 1,853 | 0 | 18 | 0 | 101 | 0 | 0 |
| soak: third 1 | 307 | 60 / 109 | 61 / 109 / 118 | 65 / 107 | 4,770 | 0 | 81 | 0 | 264 | 0 | 0 |
| soak: third 2 | 305 | 60 / 109 | 63 / 111 / 324 | 59 / 105 | 4,944 | 0 | 60 | 0 | 325 | 0 | 0 |
| soak: third 3 | 298 | 61 / 109 | 63 / 111 / 118 | 58 / 103 | 4,860 | 0 | 69 | 0 | 305 | 0 | 0 |

"Failed attempts" are refused or broken attempts to open a stream. "Unexpected ends" are streams that ended
without a delivery and without the customer's wish.

## Resources

Mean / largest value. 100 % is one processor core.

| Mean / largest value | expected | average day with 1,050 streams | peak | heavy | heavy, 2 API processes |
|---|---:|---:|---:|---:|---:|
| CPU % api | 16 / 20 | 38 / 41 | 33 / 36 | 62 / 70 | 75 / 89 |
| CPU % PostgreSQL | 5.8 / 11 | 7.9 / 14 | 9.0 / 16 | 20 / 35 | 31 / 51 |
| CPU % Redis | 2.3 / 4.3 | 1.4 / 3.0 | 2.4 / 3.8 | 4.1 / 6.8 | 4.9 / 9.2 |
| CPU % publisher | 2.0 / 3.0 | 1.3 / 2.0 | 1.8 / 2.5 | 1.7 / 2.5 | 2.1 / 3.0 |
| CPU % worker-1 | 2.2 / 4.9 | 1.2 / 2.5 | 3.9 / 5.4 | 7.1 / 9.9 | 8.6 / 13 |
| CPU % load generator | 1.8 / 3.4 | 4.4 / 4.9 | 3.4 / 4.8 | 6.1 / 7.4 | 7.0 / 8.7 |
| memory MiB api | 69 / 73 | 110 / 122 | 71 / 74 | 105 / 110 | 185 / 194 |
| memory MiB PostgreSQL | 220 / 224 | 256 / 266 | 240 / 247 | 250 / 259 | 316 / 330 |
| memory MiB Redis | 13 / 20 | 12 / 12 | 13 / 13 | 13 / 15 | 13 / 20 |
| memory MiB worker-1 | 48 / 76 | 45 / 49 | 46 / 70 | 50 / 75 | 49 / 76 |
| PostgreSQL connections | 19 / 19 | 24 / 24 | 24 / 24 | 24 / 24 | 44 / 44 |
| PostgreSQL connections, working | 0.0 / 0.0 | 0.1 / 1.0 | 0.0 / 1.0 | 0.1 / 1.0 | 0.4 / 2.0 |
| PostgreSQL connections, waiting for a lock | 0.0 / 0.0 | 0.0 / 0.0 | 0.0 / 0.0 | 0.0 / 1.0 | 0.0 / 0.0 |
| Redis clients | 7.0 / 7.0 | 12 / 14 | 12 / 12 | 29 / 29 | 80 / 80 |
| Redis commands per second | 160 / 194 | 778 / 830 | 700 / 752 | 2,576 / 2,617 | 2,620 / 2,673 |
| open files api | 158 / 164 | 1,176 / 1,198 | 281 / 296 | 824 / 842 | 47 / 47 |
| backlog: outbox_events | 0.1 / 1.0 | 0.0 / 1.0 | 0.2 / 1.0 | 1.0 / 4.0 | 0.9 / 3.0 |
| backlog: oldest_outbox_event_seconds | 0.0 / 0.1 | 0.0 / 0.1 | 0.0 / 0.1 | 0.0 / 0.2 | 0.0 / 0.2 |
| backlog: stream_lag | 0.0 / 0.0 | 0.0 / 0.0 | 0.0 / 1.0 | 0.0 / 1.0 | 0.0 / 1.0 |
| backlog: unconfirmed_messages | 0.0 / 0.0 | 0.0 / 0.0 | 0.0 / 0.0 | 0.1 / 1.0 | 0.1 / 1.0 |
| backlog: due_jobs | 0.0 / 1.0 | 0.0 / 0.0 | 0.1 / 1.0 | 0.2 / 3.0 | 0.1 / 1.0 |

With two API processes, "open files" counts only their parent process.

- **Processor:** the API is the only program that gets near 100 %.
- **Database:** on average less than one connection was working at any moment, and practically no transaction
  waited for a lock. PostgreSQL still had a reserve in every test on mains power.
- **Connection pool:** at some moment, the API had opened all of its 20 connections (24 together with publisher, worker and the
  harness). On average it needed less than one.
- **Queues:** outbox, Stream and jobs were empty again and again. Nothing piled up.
- **Network:** everything on one computer, so the network was **not tested**.

## Finding the limit: `stress`

Every step lasts 15 seconds. The test stops after the first step in which p95 exceeds 1 second or more than 1 % of the
requests fail or are dropped.

| Step | Orders/s | Riders | Streams | Requests/s | API CPU mean / max | PostgreSQL CPU | Location p95 | Offers p95 | Create p95 | Accept p95 | READY to first offer, mean |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| before: stress, step 1 | 3.0 | 500 | 191 | 217 | 37 / 40 | 7.1 | 2.8 | 5.7 | 17 | 44 | 592 |
| before: stress, step 2 | 6.0 | 1000 | 362 | 440 | 42 / 47 | 13 | 3.9 | 4.6 | 9.9 | 27 | 557 |
| before: stress, step 3 | 9.0 | 1500 | 570 | 664 | 58 / 68 | 18 | 6.6 | 13 | 41 | 54 | 572 |
| before: stress, step 4 | 12 | 2000 | 793 | 895 | 82 / 90 | 39 | 80 | 169 | 388 | 624 | 593 |
| before: stress, step 5 | 15 | 2500 | 961 | 842 | 93 / 96 | 38 | 823 | 4,344 | 5,509 | 5,191 | 613 |
| stress, step 1 | 3.0 | 500 | 196 | 220 | 33 / 38 | 10 | 2.9 | 4.8 | 14 | 28 | 135 |
| stress, step 2 | 6.0 | 1000 | 365 | 438 | 38 / 41 | 15 | 3.5 | 3.9 | 10 | 20 | 158 |
| stress, step 3 | 9.0 | 1500 | 571 | 664 | 52 / 56 | 16 | 4.9 | 7.8 | 16 | 41 | 156 |
| stress, step 4 | 12 | 2000 | 822 | 905 | 75 / 85 | 35 | 35 | 48 | 68 | 183 | 182 |
| stress, step 5 | 15 | 2500 | 1,014 | 1,058 | 95 / 97 | 46 | 166 | 2,755 | 2,701 | 4,519 | 207 |
| before: stress, second run, step 1 | 3.0 | 500 | 200 | 221 | 38 / 42 | 10 | 2.6 | 5.4 | 15 | 33 | 606 |
| before: stress, second run, step 2 | 6.0 | 1000 | 380 | 443 | 42 / 44 | 13 | 3.4 | 4.0 | 28 | 19 | 588 |
| before: stress, second run, step 3 | 9.0 | 1500 | 580 | 663 | 56 / 62 | 16 | 6.2 | 13 | 44 | 141 | 588 |
| before: stress, second run, step 4 | 12 | 2000 | 813 | 900 | 82 / 95 | 37 | 64 | 123 | 266 | 412 | 592 |
| before: stress, second run, step 5 | 15 | 2500 | 929 | 926 | 95 / 96 | 38 | 746 | 3,782 | 5,846 | 5,090 | 599 |
| stress, second run, step 1 | 3.0 | 500 | 180 | 212 | 38 / 43 | 6.0 | 3.0 | 5.3 | 18 | 50 | 144 |
| stress, second run, step 2 | 6.0 | 1000 | 364 | 446 | 39 / 43 | 11 | 3.5 | 3.9 | 12 | 56 | 142 |
| stress, second run, step 3 | 9.0 | 1500 | 576 | 661 | 49 / 56 | 18 | 3.7 | 4.7 | 14 | 33 | 161 |
| stress, second run, step 4 | 12 | 2000 | 787 | 891 | 71 / 82 | 29 | 16 | 22 | 50 | 123 | 179 |
| stress, second run, step 5 | 15 | 2500 | 986 | 1,064 | 95 / 96 | 49 | 232 | 2,810 | 3,494 | 4,344 | 190 |

In the last step, the API needs a complete core. Requests then arrive faster than they are answered and queue up. That is
why latency does not grow a little but suddenly by a factor of 40 to 100. With the new code, all created orders were still delivered afterwards
without a violated rule.

## Steady load: `soak`

3 orders/s for 5 minutes.

| Value | third 1 | third 2 | third 3 |
|---|---:|---:|---:|
| memory MiB api (last) | 87 | 78 | 81 |
| memory MiB worker-1 (last) | 49 | 43 | 43 |
| memory MiB publisher (last) | 44 | 38 | 38 |
| memory MiB Redis (last) | 12 | 13 | 12 |
| PostgreSQL connections (mean) | 24 | 24 | 24 |
| open files api (mean) | 392 | 422 | 418 |
| backlog: outbox_events (mean) | 0.3 | 0.3 | 0.4 |
| backlog: due_jobs (mean) | 0.1 | 0.1 | 0.0 |
| CPU % api (mean) | 33 | 34 | 36 |
| location, p50 ms | 1.4 | 1.4 | 1.4 |
| location, p95 ms | 2.6 | 3.0 | 2.7 |
| offers, p50 ms | 2.7 | 2.8 | 3.0 |
| offers, p95 ms | 4.8 | 5.6 | 5.4 |
| create order, p50 ms | 7.7 | 7.8 | 8.2 |
| create order, p95 ms | 14 | 16 | 14 |
| accept offer, p50 ms | 15 | 15 | 16 |
| accept offer, p95 ms | 28 | 32 | 27 |
| READY to first offer, mean ms | 143 | 144 | 146 |

Nothing grows and nothing gets slower. **Five minutes do not prove 24 hours.** For a real server:

```bash
uv run python -m load_testing run soak --env isolated --duration 14400 --label "soak 4 h"
```

## Correctness under load

Eleven rules are checked with SQL, for example: at most one accepted offer per order, the assigned rider is the one who
accepted, never more orders than a rider's capacity, one payment and one job per order, no acceptance after the end of an
offer. The simulated people check more: the same key gives the same order, strangers get 403, streams show only the own order.

**Result: 0 violations in all tests.** The file contains one report, in `battery: before: heavy` (old code): "a repeated
acceptance got another answer". The log shows that it was a false alarm of the harness. The second copy of the request got
only 503, because the API was overloaded, and no contradicting decision. The check is precise now.

### Races on purpose

Beside normal traffic (3 orders/s), riders compete on purpose:

| Race | rounds | 200 | 409 | other answers | deliveries at the same moment | place was free in time | delivered by a later round |
|---|---:|---:|---:|---:|---:|---:|---:|
| 3 riders, 1 order, each request sent twice | 244 | 488 | 976 | 0 | – | – | – |
| 1 rider with 1 place, 3 orders | 30 | 90 | 41 | – | 90 | 45 | – |
| accepting at the deadline, +/- 50 ms | 6 | 14 | 16 | – | – | – | 16 |

- Three riders, one order: exactly one winner in every round. Both copies of the winner's request get 200.
- One rider with one place: never two active orders, also when a delivery ends at the same moment.
- Accepting in the last 50 ms: either it counts, or a later round finds another rider.

A 409 is the correct answer for whoever comes second. 0 requests failed for a technical reason.

## Failures and recovery

2 orders/s, 200 riders and 40 streams, while something breaks:

| Failure | Duration s | API healthy again after s | No backlog after s | Streams back after s | Requests that kept working | Violations |
|---|---:|---:|---:|---:|---:|---:|
| Redis killed | 6.5 | 0.23 | 7.49 | 0.0 | `GET /api/orders/{id}`, `GET /api/orders/{id}/track (until the snapshot)`, `GET /api/riders/{id}/offers`, `POST /api/orders`, `POST /api/orders/{id}/status`, `POST /api/payments/webhook` | 0 |
| PostgreSQL killed | 6.4 | 0.41 | 7.08 | 0.0 | `POST /api/riders/{id}/location` | 0 |
| API restarted with open streams | 1.0 | 0.02 | 0.01 | 0.7 | – | 0 |

162 orders were created during this test, and 162 were delivered. The apps repeat failed requests, as real ones do.

- **Availability:** without Redis, orders and payments continue, but no locations and no acceptances. Without PostgreSQL, only
  locations continue. Everything else gets 503.
- **Durability:** both servers were killed (`docker kill`), not stopped. No confirmed order was lost.
- **Recovery:** without help. The backlog needs a few seconds longer than the API, because publisher and worker wait
  longer after each failed attempt.

**Lost Pub/Sub notifications:** for 12 seconds, the subscription was cut 26 times. Positions reached the
customers after 223 ms (p50) instead of 69 ms, because every new subscription reads the state again.

**Crashes at exact points** (`kill -9`), with leases of 10 seconds instead of 30:

| Failure | Recovered after s | Copies of the message | Dispatch jobs | Delivered | Violations |
|---|---:|---:|---:|---:|---:|
| Publisher killed before XADD | 9.81 | 1 | 1 | yes | 0 |
| Publisher killed after XADD | 10.21 | 2 | 1 | yes | 0 |
| Worker killed before XACK | 10.57 | 1 | 1 | yes | 0 |
| Worker killed during a search | 9.75 | 1 | 1 | yes | 0 |
| Redis lost the message | 15.52 | 0 | 1 | yes | 0 |

The recovery takes about as long as the lease: only then may another program take over. "2 copies" shows the known case in which a
message is sent twice. There is still only one job. The last row is the new
**reconciliation**: the message was deleted from Redis, and the order was found through PostgreSQL after the grace
period (12 seconds here, 60 by default). Before Task 10, this order would have waited forever.

## Bottlenecks and optimizations

What the measurements showed, in the order of their importance:

1. **Fixed waits in the dispatch.** Publisher and scheduler each looked for work only every 0.5 seconds. Together they caused about
   400 of the 550 ms between `READY` and the first offer, although nobody was busy.
2. **Long pauses of the garbage collector.** Python regularly stops the program and examines all objects. 117,000 of them exist since the
   start and are never garbage. Under load, single pauses lasted 200 to 600 ms, and all requests waited.
3. **Connections that are thrown away.** The pool kept 10 connections and opened up to 10 more in a rush, which it closed after
   each use. Opening one costs about 2.5 ms of processor time. So exactly in a rush, every request became twice as expensive.
4. **The query for offers** is the most frequent one, and SQLAlchemy built it anew for each request.
5. **The search for lost messages** (new) would have read the complete table of events.
6. **On this computer: memory.** While macOS moved memory to the disk, all programs sometimes stood still for seconds. This is no property of
   the application, but it is the reason for some of the largest values.

| Change | Measured effect, everything else equal |
|---|---|
| The consumer wakes the scheduler at once; the publisher looks every 0.2 s | `READY` to first offer, average load: 551 → **156 ms** (mean) |
| `gc.freeze()` after the start | Four alternating runs on battery: full pauses together 2,350 and 1,209 → 484 and 168 ms per run, longest 279 and 220 → 105 and 30 ms |
| Pool of 20 fixed connections instead of 10 + 10 (same maximum) | 20 rushes of 40 requests, three runs each: 1.27 → **0.67 ms** processor time per request, p50 about 37 → 22 ms, 200 → 0 new connections |
| Offers query built once, only the rider's ID changes | Processor time per call −37 % (median of two runs) |
| Tracking reads at once after a quiet time, instead of waiting 0.1 s first | Stream until snapshot, average load, p50: 111 → **48 ms** |
| Index `ix_outbox_events_order_id` | Search for lost messages: 8.7 → **0.13 ms**, 1,669 → 179 blocks |
| 503 with one log line instead of 500 with a traceback, if no connection becomes free | Clients can tell overload from a bug, and the log stays readable. In the overloaded runs on battery: 1,760 tracebacks → 0 |

### Everything together

Old and new code ran alternately, with the same load, on the same computer. Milliseconds unless stated.

| Test | Value | Before | After | Change |
|---|---:|---:|---:|---:|
| expected | READY to first offer, mean ms | 551 | 156 | -72% |
| expected | location, p95 ms | 6.1 | 5.5 | -9% |
| expected | offers, p95 ms | 11 | 8.5 | -20% |
| expected | create order, p95 ms | 22 | 27 | +20% |
| expected | accept offer, p95 ms | 54 | 47 | -13% |
| expected | stream until snapshot, p95 ms | 121 | 123 | +2% |
| expected | API CPU, % of one core | 16 | 16 | -3% |
| peak | READY to first offer, mean ms | 531 | 140 | -74% |
| peak | location, p95 ms | 2.5 | 2.6 | +4% |
| peak | offers, p95 ms | 5.3 | 5.0 | -6% |
| peak | create order, p95 ms | 15 | 17 | +10% |
| peak | accept offer, p95 ms | 30 | 26 | -11% |
| peak | stream until snapshot, p95 ms | 111 | 107 | -4% |
| peak | API CPU, % of one core | 36 | 33 | -9% |
| heavy | READY to first offer, mean ms | 602 | 158 | -74% |
| heavy | location, p95 ms | 35 | 4.5 | -87% |
| heavy | offers, p95 ms | 111 | 11 | -90% |
| heavy | create order, p95 ms | 241 | 22 | -91% |
| heavy | accept offer, p95 ms | 351 | 60 | -83% |
| heavy | stream until snapshot, p95 ms | 294 | 121 | -59% |
| heavy | API CPU, % of one core | 74 | 62 | -16% |
| heavy, second run | READY to first offer, mean ms | 580 | 162 | -72% |
| heavy, second run | location, p95 ms | 23 | 5.9 | -75% |
| heavy, second run | offers, p95 ms | 84 | 15 | -82% |
| heavy, second run | create order, p95 ms | 198 | 46 | -77% |
| heavy, second run | accept offer, p95 ms | 344 | 71 | -79% |
| heavy, second run | stream until snapshot, p95 ms | 251 | 136 | -46% |
| heavy, second run | API CPU, % of one core | 74 | 63 | -15% |

What this shows:

- **The first offer comes much sooner at every load.** That is the gain a customer notices.
- **At 10 times the load, the slow requests became fast**, and the API needs less processor time. Both pairs show it. There, pauses and
  rushes had added up until many requests waited for each other.
- **At average load and at 5 times, the other requests are about as fast as before.** Nothing was waiting there, so nothing could be saved.
  Differences of a few milliseconds are chance: in `expected`, an order is created only about 65 times.
- **Each endpoint alone** is about equally fast in both versions, within the variation between two runs.

### Examined and not changed

| Idea | Why not |
|---|---|
| Another index for offers | PostgreSQL takes the index of all open offers instead of the one per rider. With few open offers this costs 0.04 ms. Nothing to gain |
| More connections | On average less than one is working |
| Less logging | Without `INFO` lines, a single client gets 1,535 instead of 1,511 locations per second. The logs are worth it. `LOG_LEVEL=WARNING` is possible any time |
| Several API processes by default | Not needed for the average. It is a start option: `--workers 2`. Each process may use 20 connections |
| Larger batches for publisher and worker | Their queues are empty |
| Shortening the Stream (`MAXLEN`) | Unsafe: it could delete messages that nobody has read yet |
| Weaker locks for faster acceptance | Correctness first. Nothing waited for them for long |

## Queries

`EXPLAIN (ANALYZE, BUFFERS)` of the real repository calls in a database with 52,260 orders, of which 2,260 are active.
Median of 20 runs. A block has 8 KB.

| Query | Time ms | Blocks | Access |
|---|---:|---:|---|
| free places of 64 riders | 0.34 | 288 | Seq Scan riders; Index Scan orders ix_orders_rider_id_active |
| lock one order | 0.01 | 5 | Index Scan orders pk_orders |
| offers of one rider | 0.04 | 23 | Index Scan rider_offers ix_rider_offers_expires_at_pending; Index Scan orders pk_orders; Index Scan orders pk_orders; Index Scan restaurants pk_restaurants |
| riders asked before | 0.01 | 3 | Index Scan rider_offers ix_rider_offers_order_id |
| claim due jobs, statement 1 | 0.01 | 12 | Index Scan dispatch_jobs ix_dispatch_jobs_available_at_unfinished |
| claim due jobs, statement 2 | 0.12 | 192 | Bitmap Heap Scan dispatch_jobs; Bitmap Index Scan pk_dispatch_jobs |
| claim waiting events, statement 1 | 0.04 | 23 | Index Scan outbox_events ix_outbox_events_available_at_pending |
| claim waiting events, statement 2 | 0.25 | 275 | Bitmap Heap Scan outbox_events; Bitmap Index Scan pk_outbox_events |
| one order (tracking snapshot) | 0.01 | 3 | Index Scan orders pk_orders |
| 500 orders (tracking refresh) | 0.41 | 1020 | Bitmap Heap Scan orders; Bitmap Index Scan pk_orders |
| find lost messages | 0.13 | 179 | Bitmap Heap Scan orders; Bitmap Index Scan ix_orders_rider_id_created_at; Bitmap Index Scan ix_orders_current_status_created_at; Index Scan outbox_events ix_outbox_events_order_id; Index Only Scan dispatch_jobs uq_dispatch_jobs_order_id |
| find orders without event | 0.13 | 219 | Bitmap Heap Scan orders; Bitmap Index Scan ix_orders_rider_id_created_at; Bitmap Index Scan ix_orders_current_status_created_at; Index Only Scan dispatch_jobs uq_dispatch_jobs_order_id; Index Scan outbox_events ix_outbox_events_order_id |
| find lost messages, without ix_outbox_events_order_id | 8.66 | 1669 | Seq Scan outbox_events; Bitmap Heap Scan orders; Bitmap Index Scan ix_orders_rider_id_created_at; Bitmap Index Scan ix_orders_current_status_created_at; Index Only Scan dispatch_jobs uq_dispatch_jobs_order_id |
| find orders without event, without ix_outbox_events_order_id | 8.23 | 1709 | Seq Scan outbox_events; Bitmap Heap Scan orders; Bitmap Index Scan ix_orders_rider_id_created_at; Bitmap Index Scan ix_orders_current_status_created_at; Index Only Scan dispatch_jobs uq_dispatch_jobs_order_id |

A `Seq Scan` reads a complete table. For the riders it is right: 3,000 short rows are
faster to read than to look up 64 times.

## Does it meet the target?

According to the task descriptions, the assignment asks for 50,000 orders per day and a location from each rider every 5 seconds.

| | Status |
|---|---|
| 0.6 orders/s with 100 riders | **Measured**, for 100 seconds, with a large reserve |
| 0.6 orders/s with 600 riders and 1,064 open streams | **Measured**, for one minute, with a reserve |
| 3 and 6 orders/s, up to 2000 riders, 400 locations/s | **Measured**, for one minute (3 orders/s: five minutes) |
| 12 orders/s, 2000 riders | **Measured**, for 15 seconds per run |
| 3 orders/s = 259,200 per day; 6 = 518,400; 12 = 1,036,800 | **Calculated.** Such a rate for one minute does not prove a whole day |
| A complete day; months of data; several computers; a real network | **Not tested** |

**Real delivery times change one thing.** The number of requests per order stays the same, but many more orders are on their way
at once (Little's law: orders per second × seconds per delivery). *Calculated* for 30 minutes per delivery:

| Orders/s | Active orders | Riders needed (3 places each) | Streams, if every customer watches | Tested streams |
|---:|---:|---:|---:|---:|
| 0.58 | 1,042 | 350 | 1,042 | 1,064 |
| 3 | 5,400 | 1,800 | 5,400 | not tested |
| 6 | 10,800 | 3,600 | 10,800 | not tested |

So the average day was tested with the number of streams that real delivery times would cause (`average day with 1,050 streams`), but only
for one minute, and most of these streams followed standing deliveries instead of new orders. For peaks with real delivery times,
several API processes are needed because of the streams (at most 2,000 per process by default). This has to be tested again on the
target server.

## Limitations

- **One computer for everything**, a laptop with 8 GB and other programs running. macOS was swapping memory. Results of the same test vary; the
  report contains repetitions so that this is visible.
- **Short tests.** Slow problems, such as a leak of a few MB per hour, a full disk or tables with millions of rows, cannot be seen.
- **Shortened deliveries**, see above. The standing deliveries replace only a part of the missing streams.
- **Simulated people** are more regular than real ones. All orders are spread evenly over 100 restaurants. Real cities have crowded places, where
  the same riders are nearest for many orders.
- **No network:** no TLS, no proxy, no mobile connections.
- **`races`, `outages` and `crashes`** use test values for leases and offers, listed in the JSON file.
- The assignment itself is not in the workspace. Whether sequential dispatch is mandatory, and which peaks count, is still to be confirmed.

## Reproduce

```bash
uv run python -m load_testing up
uv run python -m load_testing run expected --env isolated
uv run python -m load_testing run expected --env isolated --riders 600 --streams 1050 --duration 60 --label "average day with 1,050 streams"
uv run python -m load_testing run heavy --env isolated --api-processes 2
uv run python -m load_testing races --env isolated
uv run python -m load_testing down
```

All commands and options are in the [reference](../docs/reference.md#load-testing).
