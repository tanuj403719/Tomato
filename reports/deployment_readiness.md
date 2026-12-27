# Deployment readiness

**Date:** 27 December 2026. **Question:** can this project be put on a public server in Task 17?

**Answer: yes, READY FOR TASK 17.** No critical problem is known. But one question needs your answer before anything is deployed:
[the evaluator API](#blockers-and-open-decisions).

Nothing has been deployed. There is no public address yet. Everything below was tried out on a local copy of the production setup: the same images, the
same Compose file, the same Nginx, real HTTPS with a certificate made by ourselves.

- [Production architecture](#production-architecture)
- [What the server needs](#what-the-server-needs)
- [What was really tested](#what-was-really-tested)
- [Not tested](#not-tested)
- [Before Task 17 can start](#before-task-17-can-start)
- [Configuration checklist](#configuration-checklist)
- [Backup and restore](#backup-and-restore)
- [Blockers and open decisions](#blockers-and-open-decisions)

## Production architecture

```mermaid
flowchart LR
    Visitor((Visitor)) -->|"443, and 80<br/>which leads to 443"| Web

    subgraph server["One server with Docker Compose"]
        Web["<b>web</b><br/>Nginx + finished website"]
        API["<b>api</b><br/>FastAPI, one process"]
        subgraph back["Network without a way to the internet"]
            Publisher["<b>publisher</b>"]
            Worker["<b>worker</b>"]
            Postgres[("<b>postgres</b><br/>volume")]
            Redis[("<b>redis</b><br/>volume")]
        end
    end

    Web --> API
    API --> Postgres
    API --> Redis
    Publisher --> Postgres
    Publisher --> Redis
    Worker --> Postgres
    Worker --> Redis
```

| Container | Job | Memory limit | If it is killed: running again after | Healthy after |
|---|---|---|---|---|
| `web` | HTTPS, website, limits per address, live connections | 128 MiB | 0.6 s | 1.6 s |
| `api` | All requests, one live gateway | 512 MiB | 2.3 s | 4.8 s |
| `publisher` | Brings events from PostgreSQL into the Redis Stream | 512 MiB | 1.1 s | 2.1 s |
| `worker` | Searches riders, creates offers, repairs lost work | 512 MiB | 0.6 s | 2.7 s |
| `postgres` | The truth about orders, offers, riders, payments | 1 GiB | 0.5 s | 1.6 s |
| `redis` | Positions, presence, stream, sessions of the demonstrations | 512 MiB | 0.6 s | 1.7 s |

Two more containers run only at the start: `check` refuses wrong or forgotten settings before anything is stored, and `migrate` updates the tables.

**Why one server and not Kubernetes or several managed services?** The whole traffic of 50,000 orders per day needs a fraction of one processor. More
machines would mean more parts that can break, more costs and more work, and no judge would notice a difference. All programs find each other through
settings (`DATABASE_URL`, `REDIS_URL`), so PostgreSQL or Redis can move to another machine later without a change in the code.

## What the server needs

**Recommendation: Linux with 2 virtual processors, 4 GiB of memory and at least 10 GB of free disk.** At Azure, this is for example the size `Standard_B2als_v2`.

| Need | Measured on this computer | Conclusion |
|---|---|---|
| Processor | 20 demonstrations at once: all containers together need 51 % of one core on average, and 82 % at most | One virtual processor of a small server does less, we *estimate* a third to a half. Then a full house keeps 1 to 1.5 of the 2 virtual processors busy |
| Memory | All containers together: at most 466 MiB. Building the website: up to 527 MiB more | Linux and Docker need some as well. 2 GiB would be tight |
| Disk | Images 1.3 GB, 50,000 orders with their history about 140 MB | The intermediate results of building and two weeks of backups come on top |

The `B` sizes save up power while they have little to do. A new server has only enough of it for one to two hours of a full house, so **start it at least a day before the judges
come.** How this was calculated: [final_performance_report.md](final_performance_report.md#what-this-means-for-a-server).

## What was really tested

All of this ran on 27 December 2026 against the containers of `compose.production.yaml`, on a MacBook (M2, Docker Desktop, images for ARM processors).

| Check | Result | Evidence |
|---|---|---|
| Build both images | **Passed** | 343 MB (Python) and 102 MB (Nginx with website), about 20 s each |
| First start with empty volumes | **Passed** | Settings checked, tables created, and all six programs healthy after 12.0 s |
| Start with an untouched template | **Passed: refused** | After 2 s. Every forgotten setting is named, no value is printed, and PostgreSQL has not stored anything yet |
| Look from outside: `deploy/check_server.py` | **Passed** | HTTPS, protection headers, direct links, limits, health, no evaluator API, and nothing without a login. The check for open ports only makes sense from another computer |
| Only `web` can be reached | **Passed** | PostgreSQL, Redis and the API have no open port. Publisher, worker and PostgreSQL have no way to the internet |
| Rights inside the containers | **Passed** | Ordinary user (uid 10001), no special rights, file system cannot be changed |
| No secrets in the images | **Passed** | Searched for every value of the settings files, in all layers |
| Complete browser tests against the containers | **Passed** | Chromium, Firefox and WebKit: 37 of 37 each. A first run of Chromium failed in two scenarios, because other checks overloaded the same laptop, see [final_test_report.md](final_test_report.md#browser). The four tests that stop programs run only against the development setup |
| Live connection through Nginx | **Passed** | Changes arrive after 34 to 56 ms. A sign of life every 15 s, so the limit of 60 s in Nginx is never reached |
| 20 demonstrations at the same time | **Passed** | 7,975 requests in 88 s, none failed or refused, 117 of 117 orders delivered. 95 of 100 changes reached the page of the customer within 138 ms |
| Every program killed once with SIGKILL | **Passed** | Times in the table above. All 138 confirmed orders were found again, 24 were refused with an error during the failure |
| Orderly stop | **Passed** | Every program ended by itself within 0.3 to 1.8 s and left no reservation behind |
| PostgreSQL gives no answer for 14 s | **Passed** | The health check reports it. Afterwards, PostgreSQL simply goes on, and no connection is lost |
| Images for Intel and AMD processors, emulated | **Passed** | Built in 44 s, healthy after 16 s, outside check and three deliveries fine. This proves that the programs run, but nothing about their speed |
| Update to new images | **Passed** | 9.2 s, without service for 9.6 s. Open pages connect again by themselves |
| Going back to the previous images | **Passed** | 5.6 s, without service for 6.5 s |
| Update of the database from the last release | **Passed** | Migration 0.7 s, every old row unchanged. The old programs also work with the new tables |
| Backup and restore | **Passed** | See [below](#backup-and-restore) |
| New certificate while somebody watches an order | **Passed** | 0.5 s. A key that does not fit is refused, and the old certificate stays |
| New `JWT_SECRET`, new password for Redis, new password for PostgreSQL | **Passed** | 8.6 s, 8.1 s, 10.3 s. An open order page connected again by itself |
| Stop and start of everything (`down`, `up`) | **Passed** | 15.7 s. Data, demonstration and open page were still there |

How to repeat it: [deploy/README.md](../deploy/README.md#trying-it-on-your-own-computer).

## Not tested

| What | Why it matters | When it can be checked |
|---|---|---|
| A real certificate from Let's Encrypt | It needs a public name. The script that installs it was tested with files arranged in the same way | Task 17 |
| Restart of the whole server | Docker starts the containers again (`restart: unless-stopped`), but only if Docker itself starts with Linux | Task 17: `sudo reboot`, then `check_server.py` |
| Speed on a rented server | Its processor is another one and probably slower, and there is a real network in between | Task 17: `docker stats` during the first demonstrations |
| A complete day | The longest test took ten minutes | After the deployment |
| An attack from many computers | Not possible here, and forbidden against others | Never by ourselves |

## Before Task 17 can start

1. **Your permission** to create things that may cost money, and to commit and push the code. The runbook gets the code with `git`, and right now nothing
   of Tasks 11 to 16 is committed.
2. **A virtual machine** as described [above](#what-the-server-needs), with Linux, Docker Engine and the Compose plugin.
3. **A name** that leads to it. Your own domain, or the free name of the machine (`NAME.REGION.cloudapp.azure.com`), which is enough for a certificate.
4. **Firewall:** 80 and 443 for everybody, 22 only for your own address, nothing else.
5. **An answer to the question about the evaluator API**, see [Blockers](#blockers-and-open-decisions).
6. **A place outside of the server** for the backups.

## Configuration checklist

The first start is described in [deploy/README.md](../deploy/README.md#first-start). To tick off:

- [ ] `.env.production` was created from `.env.production.example`, and every `change-me` was replaced by a random value of its own
- [ ] `chmod 600 .env.production`, and the file is not in Git (`git status` does not show it)
- [ ] The limits for new demonstrations fit to the number of judges (`DEMO_MAX_ACTIVE_SESSIONS`, `DEMO_MAX_NEW_SESSIONS_PER_HOUR`, `DEMO_MAX_ATTEMPTS`). No code is needed any more
- [ ] `OPERATIONS_MODE_ENABLED=false`, unless you need the queues of the whole system yourself
- [ ] `DISPATCH_OFFER_BATCH_SIZE=3`, so that all three riders of a demonstration are asked at once
- [ ] The two lines `HTTP_PORT` and `HTTPS_PORT` still have a `#` in front, so that everybody can reach the ports 80 and 443
- [ ] `tomato ps` shows six programs, all of them *healthy*
- [ ] `python3 deploy/check_server.py https://ADDRESS` from another computer reports no problem, without `--insecure`
- [ ] `sudo certbot renew --dry-run` works
- [ ] The backup runs every night, and one backup was restored as a test
- [ ] The cleanup of old demonstrations runs every night
- [ ] All twelve scenarios were played once on the public address

These settings are made by `compose.production.yaml` and cannot be forgotten: production mode, no debug output, no evaluator API, addresses of the databases,
and that only Nginx may report the address of a visitor. The program checks the secrets itself and does not start with a weak or public one.

## Backup and restore

| Question | Answer |
|---|---|
| What is saved? | PostgreSQL, completely, with `pg_dump`. It is the only place with data that cannot be created again. [What is lost if …](../deploy/README.md#what-is-lost-if-) |
| How? | `sh deploy/backup.sh`, while everything runs. Every night with `cron`. Files older than two weeks are deleted |
| How much can be lost? | Everything since the last backup, so up to 24 hours. For a demonstration this is enough. Before an important day: one more backup by hand |
| How long does it take? | Measured with 84 orders: 0.6 s for the backup, and 9.3 s to exchange the database and start again. More data takes longer |
| How is it restored? | Into a **new** database beside the running one. Then compare, and only then exchange the names. Nothing is overwritten |
| Was it tested? | **Yes.** The restored copy had the same number of rows in every table, all 16 rules held, the migration was up to date, and new orders were delivered |
| What is missing? | The files stay on the same server until you copy them somewhere else. They are not encrypted |

Redis needs no backup: positions are sent again within seconds, and missing messages are created again from PostgreSQL. After the loss of the complete
stream, the first offer came after 62 seconds.

## Blockers and open decisions

**After Task 16.1:** the production containers were not started again with migration `e8f1a6c2d947`. Do that once before the deployment, as described in
[deploy/README.md](../deploy/README.md#trying-it-on-your-own-computer).

**Known critical errors in security or correctness: none.** See [security_review.md](security_review.md) and [final_test_report.md](final_test_report.md).

One question can only be answered by you, and it must be answered before the deployment:

> **Does the hackathon call `POST /api/eval/actors` on the public server automatically?** This request gives tokens for up to 10,000 actors to everybody
> who asks, without a login. That is fine for a test on one's own computer. On a public server, anybody could fill the database. So production mode
> refuses to start with it. If the hackathon needs it there, it needs a protection first, for example a secret header that only the organisers know.
> That would be a small change, but it changes the agreed interface, so we did not decide it alone.

Smaller decisions with a default that works:

| Decision | Default |
|---|---|
| Map images | OpenStreetMap: free, and meant only for little traffic. Another provider can be set |
| How long old demonstrations are kept | 7 days |
| How many demonstrations at the same time | 20 |
| Somebody is told if the server is down | Nobody. A free service that opens `/health` every few minutes would help |

Accepted limits of this setup: one server, about ten seconds without service during an update, and no protection against a large attack that a paid
service would stop.
