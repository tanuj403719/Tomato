# Running Tomato Live on a public server

This is the step-by-step guide for one server, for example a virtual machine at Azure. The
[public demo](https://tomato-live-tanuj.indiasouthcentral.cloudapp.azure.com) runs this setup. What was tested locally, and
what was checked on the public server, is in [reports/deployment_readiness.md](../reports/deployment_readiness.md).

- [How it fits together](#how-it-fits-together)
- [What the server needs](#what-the-server-needs)
- [First start](#first-start)
- [HTTPS with a real certificate](#https-with-a-real-certificate)
- [Giving the demo to the judges](#giving-the-demo-to-the-judges)
- [Everyday commands](#everyday-commands)
- [Updating, and going back](#updating-and-going-back)
- [Backups](#backups)
- [Restoring a backup](#restoring-a-backup)
- [Deleting old demonstrations](#deleting-old-demonstrations)
- [Changing passwords](#changing-passwords)
- [Trying it on your own computer](#trying-it-on-your-own-computer)
- [What this setup cannot do](#what-this-setup-cannot-do)

## How it fits together

```text
              Internet
                 |  80 (only leads to HTTPS), 443
+----------------|--------------------- the server ---+
|              [web]  Nginx + finished website        |
|                 |  network "front"                  |
|               [api]  FastAPI                        |
|                 |                                   |
|  - - - - - - - - - - - network "back" - - - - - -   |
|       |            |             |           |      |
|  [postgres]     [redis]    [publisher]   [worker]   |
|       |            |                                |
|   (volume)     (volume)     no way out to the net   |
+-----------------------------------------------------+
```

Some words, in simple terms:

| Word | Meaning | Compare it with |
| --- | --- | --- |
| **Image** | A finished package with a program and everything it needs. It never changes | A recipe together with all ingredients |
| **Container** | A running copy of an image, separated from the rest of the computer. It can be thrown away at any time | The dish on the table |
| **Volume** | A folder that Docker keeps outside of the containers. PostgreSQL and Redis store their data there, so a new container finds the old data | The refrigerator: it stays when the dishes are washed |
| **Network** | Decides which containers can talk to each other. `postgres` and `redis` are only in `back`, so nobody outside can even knock at their door | The staff area of a restaurant |
| **Reverse proxy** | A program that takes all requests and passes them on. Here it is Nginx. It also does the encryption, and delivers the website | The reception desk |
| **Process supervision** | Somebody watches the programs and starts them again after a crash. Here it is Docker (`restart: unless-stopped`) | The shift manager |

Three programs share the same image (`Dockerfile`): `api`, `publisher` and `worker`. Two more start with
the system and end by themselves: `check` refuses unsafe settings before anything else starts, and
`migrate` brings the tables of the database up to date.

## What the server needs

- Linux with [Docker Engine](https://docs.docker.com/engine/install/) 25 or newer, including the Compose
  plugin. Tested with Docker 29.7 and Compose 5.5.
- Two processor cores and 4 GB of memory, and about 10 GB of free disk space. Where these numbers come
  from is explained in the [readiness report](../reports/deployment_readiness.md#what-the-server-needs).
- Azure machines of the `B` sizes save up processor time while they have little to do, and a new one has
  hardly any. So start the server **at least a day before** many people use it.
- A firewall (at Azure: *network security group*) that lets in **80 and 443 from everywhere, 22 only from
  your own address, and nothing else**. Do not rely on `ufw` alone: Docker opens the ports of its
  containers past it. PostgreSQL, Redis and the API have no open port at all here.
- For a real certificate: a name that leads to the server, such as `demo.example.com`.

All commands below are run in the project folder. This abbreviation saves typing. Put it into
`~/.bashrc` to keep it:

```bash
alias tomato='docker compose --env-file .env.production -f compose.production.yaml'
```

## First start

**1. Settings.** Copy the template, protect it, and replace every `change-me` with a random value:

```bash
cp .env.production.example .env.production
chmod 600 .env.production
python3 -c "import re, secrets, pathlib; f = pathlib.Path('.env.production'); f.write_text(re.sub('(?m)=change-me$', lambda _: '=' + secrets.token_hex(24), f.read_text()))"
```

Then open the file and read it once.

**2. A temporary certificate.** Nginx does not start without one. This one is made by yourself, so browsers
warn about it until the real one is installed:

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=localhost" \
  -keyout deploy/certificates/privkey.pem -out deploy/certificates/fullchain.pem
```

**3. Start.** The first time takes some minutes, because the images are built:

```bash
tomato up -d --build --wait
```

If a setting is wrong, nothing starts, and PostgreSQL has not stored a wrong password yet. The reasons are in
`tomato logs check`. Correct the file and repeat the command.

**4. Check**, from your own computer instead of the server:

```bash
python3 deploy/check_server.py https://ADDRESS --insecure
```

It looks at the server from outside: headers, redirects, limits, closed ports, and that nobody gets data without
a login. Leave out `--insecure` as soon as the real certificate is there.

## HTTPS with a real certificate

[Let's Encrypt](https://letsencrypt.org/) gives certificates for free. Its program *Certbot* proves that the name
belongs to you: it puts a file into `deploy/acme`, and Let's Encrypt fetches it through Nginx. The system must be
running, and the name must already lead to it.

```bash
sudo certbot certonly --webroot --webroot-path "$PWD/deploy/acme" --domain demo.example.com \
  --deploy-hook "$PWD/deploy/install_certificate.sh"
```

[install_certificate.sh](install_certificate.sh) copies the certificate and tells Nginx to use it. Nobody is
interrupted for longer than a live connection needs to connect again. Certificates are valid for a few months.
Certbot renews them by itself and then runs the script again. Test it once with `sudo certbot renew --dry-run`.

Certbot can only run the script if it is executable. Git stores this permission. If it was lost, for example because the files
were copied without Git: `chmod +x deploy/install_certificate.sh`.

After the first visit over HTTPS, browsers refuse to use the name without encryption for one year
(`Strict-Transport-Security`). So keep the renewal working: `check_server.py` complains if fewer than 14 days are left.

## Giving the demo to the judges

- Send them the address. They click **Start demo**, without a code or an account. Every page has a box **How to test**
  with the steps.
- Everybody who finds the address can start a demonstration of their own, and sees nothing of the others. At most
  20 run at the same time (`DEMO_MAX_ACTIVE_SESSIONS`), and each ends after two hours. Whoever closes the browser
  without clicking **End demo** keeps their place until then.
- A demonstration gives no other rights. Queues and workers of the whole system need `OPERATIONS_ACCESS_CODE`, which
  judges do not need. The evaluator API, which hands out tokens to everybody, cannot be switched on here.
- One network address can start 10 new demonstrations in 10 minutes (`DEMO_MAX_ATTEMPTS`,
  `DEMO_ATTEMPT_WINDOW_SECONDS`), and all visitors together 60 in an hour (`DEMO_MAX_NEW_SESSIONS_PER_HOUR`). Judges in
  one building may share one address, so raise the first number for an event with many of them.
- If strangers occupy all places, raise `DEMO_MAX_ACTIVE_SESSIONS` and run `tomato up -d`. In an emergency,
  `DEMO_MODE_ENABLED=false` closes the demo for everybody.

## Everyday commands

| Command | What it does |
| --- | --- |
| `tomato ps` | Shows all programs. Each one should be *healthy* |
| `tomato logs --since 10m api` | Shows the last ten minutes of a program: `web`, `api`, `publisher`, `worker`, `postgres` or `redis` |
| `tomato logs -f` | Shows everything live. End with Ctrl+C, the programs go on |
| `tomato restart worker` | Starts one program again |
| `tomato stop` / `tomato start` | Stops or starts everything. Current work is finished first |
| `tomato down` | Removes the containers. **The data stays**, because it is in the volumes |
| `tomato down --volumes` | **Deletes all data for good.** There is no question and no way back |
| `docker stats --no-stream` | Shows how much memory and processor time each program uses |

Docker starts all programs again after a crash and after a restart of the server. It does not restart a program that
runs but hangs: then `tomato ps` shows *unhealthy*, and `tomato restart NAME` helps. Our programs give up every
single step after a few seconds, so this should not happen.

Logs are limited to 50 MB for each program. They contain network addresses of visitors, but no tokens, codes or
passwords.

## Updating, and going back

```bash
sh deploy/backup.sh                                                   # 1. always first
docker tag tomato-live-backend tomato-live-backend:previous           # 2. keep the old images
docker tag tomato-live-web tomato-live-web:previous
git pull                                                              # 3. the new version
tomato up -d --build --wait                                           # 4. build, migrate, replace
python3 deploy/check_server.py https://demo.example.com               # 5. look at it from outside
```

Nobody can use the system for about ten seconds, while the containers are replaced. Open pages connect again by themselves.
While `migrate` runs, the old programs are still working. That is fine as long as a migration only adds something. The
next section says why.

**Security updates.** Linux: let it install them by itself (`unattended-upgrades` in Debian and Ubuntu). Python, Node.js and
Nginx are in the images. Their versions are written in the two `Dockerfile`s, those of the libraries in `uv.lock` and
`package-lock.json`. Once a month, `npm audit` in `frontend/` and `uvx pip-audit` say which of them have known problems. Then
raise the version, run the tests, and update as above.

**Going back to the old programs**, without changing the database:

```bash
docker tag tomato-live-backend:previous tomato-live-backend
docker tag tomato-live-web:previous tomato-live-web
tomato up -d --no-build --no-deps --wait api publisher worker web
```

This works if the old programs understand the new tables. All migrations so far only **add** tables, columns and
indexes that old programs ignore, and this was tested with the release before this one. Keep it that way: a release
that renames or removes a column needs two steps. The first release stops using it, and only the next one removes it.

**One exception:** migration `e8f1a6c2d947` (time limits and refunds) adds payment statuses that older programs cannot
read. After the first refund, do not go back to a release from before it. Restore the backup instead.

**Do not run `alembic downgrade` on a server.** It deletes columns together with their content. The newest one would
forget which orders belong to which demonstration. If a migration has damaged data, restore the backup from step 1.

## Backups

```bash
sh deploy/backup.sh
```

This writes one file into `backups/` and deletes files that are older than two weeks. It can run while the system
works. For every night at 3:15, add this line with `crontab -e`, with your own folder:

```text
15 3 * * * sh /home/me/tomato/deploy/backup.sh >> /home/me/backup.log 2>&1
```

> **A backup on the same server does not help if the server is lost.** Copy the files somewhere else, for example
> with `scp` to your own computer. They contain the names and addresses of customers, so treat them like passwords.

### What is lost if …

| Data | Where | If it is lost |
| --- | --- | --- |
| Orders, payments, status history, offers, assignments, dispatch jobs, waiting events, actors, demonstrations | PostgreSQL | **Gone.** Only a backup brings it back. That is why each change is on the disk before we answer "done" |
| Messages about READY orders | Redis | Repaired from PostgreSQL within about two minutes |
| Positions of riders | Redis | Sent again within 5 seconds by every rider who is online |
| Signs of life of the workers | Redis | Sent again within 5 seconds |
| Which browser belongs to which demonstration | Redis | Visitors have to click **Start demo** again and get a new demonstration. Their old orders stay in PostgreSQL |
| Operators who are signed in, and counters of failed attempts | Redis | Sign in again. The counters start at zero |

So Redis needs no backup. It still writes its changes to the disk every second (*append-only file*), so that a simple
restart loses at most the last second.

## Restoring a backup

**Never restore over the running database.** Restore into a new one beside it, look at it, and only then exchange the
two. Nothing is deleted this way, and a mistake can be undone. This is also how to test a backup, and a backup that was
never tested is only a hope.

```bash
FILE=backups/tomato_2026-12-27_03-15-00.dump

# 1. A new, empty database
tomato exec -T postgres createdb -U postgres --owner tomato tomato_restored
# 2. Fill it. Either everything works, or nothing is changed.
tomato exec -T postgres pg_restore -U tomato -d tomato_restored --no-owner --single-transaction --exit-on-error < $FILE
# 3. Compare the two
for name in tomato_live tomato_restored; do
  tomato exec -T postgres psql -U tomato -d $name -c \
    "SELECT current_database(), count(*) AS orders, max(created_at) AS newest, (SELECT version_num FROM alembic_version) FROM orders"
done
```

If it was only a test, remove it again: `tomato exec -T postgres dropdb -U postgres tomato_restored`.

**To use the restored database**, stop our programs, exchange the names, and start again:

```bash
tomato stop web api publisher worker
tomato exec -T postgres psql -U postgres -v ON_ERROR_STOP=1 \
  -c "ALTER DATABASE tomato_live RENAME TO tomato_damaged" \
  -c "ALTER DATABASE tomato_restored RENAME TO tomato_live"
tomato up -d --wait
```

`up` also runs the migrations, in case the backup comes from an older release. Redis may still contain messages about
orders that the backup does not know. The worker puts them aside and goes on. Keep `tomato_damaged` until you are sure
that you do not need it any more.

## Deleting old demonstrations

A demonstration that is over does nothing any more, but its orders stay in PostgreSQL. This shows what could be
deleted, and changes nothing:

```bash
tomato run --rm --no-deps api python -m app.commands.clean_demos
```

With `--apply` at the end, it really deletes: only demonstrations that ended more than `DEMO_RETENTION_DAYS` (7) days
ago, at most 200 in one run, and never an ordinary order. It can run while the system works. For every night, after
the backup:

```text
30 3 * * * cd /home/me/tomato && docker compose --env-file .env.production -f compose.production.yaml run --rm --no-deps api python -m app.commands.clean_demos --apply >> /home/me/cleanup.log 2>&1
```

## Changing passwords

- **`OPERATIONS_ACCESS_CODE`, `REDIS_PASSWORD`:** change the file, then `tomato up -d --wait`.
- **`JWT_SECRET`:** the same. All tokens become invalid. The website fetches new ones for running demonstrations.
- **`PAYMENT_WEBHOOK_SECRET`:** the same, and at the same time at the payment sender.
- **`POSTGRES_PASSWORD`:** PostgreSQL remembers the old one, so tell it first. Then change the file and run
  `tomato up -d --wait`. The command asks for the new password and shows nothing:

  ```bash
  tomato exec postgres psql -U postgres -c '\password tomato'
  ```

## Trying it on your own computer

Follow *First start*, but remove the `#` in front of `HTTP_PORT` and `HTTPS_PORT` in `.env.production` first. Then the
system is at <https://127.0.0.1:8443>, and only your own computer can reach it. It has its own database and does not
touch the one that you use for development. Use the number `127.0.0.1` and not the name `localhost`: a browser that has
learned to use only HTTPS for `localhost` would no longer open your development website.

`tomato down --volumes` removes everything again. The complete browser tests can run against it:

```bash
cd frontend
E2E_BASE_URL=https://127.0.0.1:8443 E2E_OWN_CERTIFICATE=1 npm run test:e2e
```

The tests start about 45 demonstrations within a few minutes, so raise `DEMO_MAX_NEW_SESSIONS_PER_HOUR` and
`DEMO_MAX_ATTEMPTS` to 1000 for this trial.

## What this setup cannot do

- **One server.** If it fails, everything fails, until it is back or a backup is restored on another one.
- **Nobody is called at night.** There is no monitoring that sends messages. A free service that opens
  `https://ADDRESS/health` every few minutes would be a good addition.
- **The API runs as one process.** That is enough for the traffic of this project, see the
  [performance report](../reports/final_performance_report.md). A second one is possible (`WEB_CONCURRENCY=2` in
  `.env.production`), but then the limits for each demonstration are counted per process, so they are twice as high.
- **Another proxy in front**, such as a content delivery network, would make all visitors look alike to Nginx. Its
  addresses would have to be added to [frontend/nginx.conf](../frontend/nginx.conf) (`set_real_ip_from`).
