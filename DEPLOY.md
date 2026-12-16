# Installing and operating miot-sensor-collector

For the people who install and run the backend: installation, checks,
maintenance, updates, backups and recovery. How the system is built is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); the API and the packet format
are in [README.md](README.md).

Contents: [How it is set up](#how-it-is-set-up) ·
[Requirements](#requirements) · [Network](#network) ·
[Installation with Docker](#installation-with-docker) ·
[Installation without Docker](#installation-without-docker) ·
[Checking that it works](#checking-that-it-works) ·
[Configuration](#configuration) · [Maintenance](#maintenance) ·
[Updating](#updating) · [Backup and recovery](#backup-and-recovery) ·
[Removing all data](#removing-all-data) · [Troubleshooting](#troubleshooting)

## How it is set up

One Python web application and one PostgreSQL database:

```
testbed nodes G29 (APU hosts, 172.21.0.0/16) --HTTP POST :8000--> app ---> PostgreSQL
university API (G82) <------------ GET every 30 s ---------------- app
Unity <----------------- REST + WebSocket :8000 ------------------ app
```

- **app**: FastAPI served by uvicorn, Python 3.12. It receives the packets of
  the G29 nodes, fetches the data of G82 from the university's API, stores
  everything, and serves it to Unity over REST and a WebSocket. It keeps no
  files of its own: all data is in the database.
- **PostgreSQL** holds everything. Only the app talks to it; it does not need
  to be reachable from the network.
- **One port, 8000**, plain HTTP. The nodes post to it and Unity reads from it.
- **The schema is created by the app.** Every start runs `alembic upgrade head`,
  which creates the tables on an empty database and applies new migrations
  after an update. Nothing has to be done in the database by hand except
  creating it (only without Docker).
- **One process.** The WebSocket stream is handed out inside the process, so
  run exactly one app process (uvicorn's default). With several workers a
  Unity client would only see the packets that reach its own worker.

There are two ways to install it. **Docker Compose is recommended**: it is
the way it was developed and tested, and the host needs neither Python nor
PostgreSQL.

## Requirements

| | With Docker (recommended) | Without Docker |
|---|---|---|
| Software | Docker Engine with the Compose v2 plugin (`docker compose version` works) | Python 3.12 or newer with `venv` and `pip`; PostgreSQL 14 or newer |
| Tested with | Docker 29, Compose 5 | Python 3.12, PostgreSQL 16 and 17 |
| Internet during installation | Docker Hub, ghcr.io and PyPI (base images and Python packages) | PyPI |
| Inside | `python:3.12-slim` and `postgres:16-alpine` images | the packages in `requirements.txt` |

Note for the Python version: Debian 12 ships Python 3.11, which is too old
(Ubuntu 24.04 ships 3.12). On Debian 12 use Docker.

Resources: one CPU core and 1 GB of RAM are plenty. Disk: a few GB for the
images, plus the database, which grows by about 30 MB per G29 node and day
(measured: one packet every 10 s with six values, raw packet and readings).
That is roughly 1 GB per node and month, 3 GB a month for three nodes. The
answers of the G82 API add their own size every 30 s, unknown until a sample
exists. Plan the same space again for the backups.

## Network

- **Inbound TCP 8000** from the testbed network `172.21.0.0/16` (the APU
  hosts of the nodes post from there) and from the machines that run Unity.
- **Not from the internet.** This is a prototype: the endpoint the nodes post
  to has no authentication and CORS is open, so anyone who reaches the port
  can read the data and send packets.
- **Outbound** to the university's API with the data of G82 (`G82_API_URL`):
  the backend fetches it every 30 s. Nothing has to reach the VM for G82.
- PostgreSQL stays local. With Docker it is published on `127.0.0.1:5433`
  only, for `psql` on the VM.

## Installation with Docker

1. Unpack the package, for example to `/opt`:
   ```sh
   sudo tar -xzf miot-sensor-collector-*.tar.gz -C /opt
   cd /opt/miot-sensor-collector
   ```
2. Create `.env` with a database password. The password is stored when the
   database is created at the first start; changing it in `.env` later does
   not change it in the database (see "Troubleshooting").
   ```sh
   printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" | sudo tee .env > /dev/null
   sudo chmod 600 .env
   ```
3. Add the API of G82 to `.env`, if it is known (without it G82 is not
   fetched; it can be added later, see "Configuration"):
   ```sh
   G82_API_URL=https://<host>/<path>
   G82_API_HEADERS={"Authorization": "Bearer <token>"}
   ```
   Everything else has a working default. All settings are listed in
   `.env.example` and in the README.
4. Build and start:
   ```sh
   sudo docker compose up -d --build
   ```
   The first build downloads the images and packages and takes a few
   minutes. Both containers restart by themselves after a crash and after a
   reboot, as long as the Docker service is enabled
   (`systemctl is-enabled docker`).
5. Check it, see "Checking that it works".
6. Set up the daily backup, see "Backup and recovery".

The data is in the Docker volume `miot-sensor-collector_pgdata` and survives
restarts, rebuilds and updates. Keep a copy of `.env` in a safe place: it
holds the database password, and a reinstallation needs the same one to read
a backup into a fresh database.

## Installation without Docker

1. Create the database user and the database:
   ```sh
   sudo -u postgres createuser --pwprompt miot
   sudo -u postgres createdb --owner miot miot
   ```
2. Unpack the package and create a user for the service:
   ```sh
   sudo tar -xzf miot-sensor-collector-*.tar.gz -C /opt
   sudo useradd --system --home-dir /opt/miot-sensor-collector miot
   cd /opt/miot-sensor-collector
   ```
3. Install the app into a virtual environment. `requirements.txt` pins the
   exact versions the project is tested with, with hashes.
   ```sh
   sudo python3.12 -m venv .venv
   sudo .venv/bin/pip install -r requirements.txt
   sudo .venv/bin/pip install --no-deps .
   ```
4. Create `.env`; it is read from the working directory. A password with
   characters such as `@ : / %` has to be URL-encoded in `DATABASE_URL`.
   ```sh
   sudo sh -c 'cat > .env' <<'EOF'
   DATABASE_URL=postgresql+asyncpg://miot:<password>@localhost:5432/miot
   G82_API_URL=https://<host>/<path>
   G82_API_HEADERS={"Authorization": "Bearer <token>"}
   EOF
   sudo chown miot: .env && sudo chmod 600 .env
   ```
5. Create the schema, then try a start in the foreground (Ctrl+C stops it):
   ```sh
   sudo -u miot .venv/bin/alembic upgrade head
   sudo -u miot .venv/bin/uvicorn miot_collector.main:app --host 0.0.0.0 --port 8000
   ```
6. Run it as a service, `/etc/systemd/system/miot-collector.service`:
   ```ini
   [Unit]
   Description=MIoT sensor collector
   After=network-online.target postgresql.service
   Wants=network-online.target

   [Service]
   User=miot
   # .env and config/node_rooms.json are read relative to this directory.
   WorkingDirectory=/opt/miot-sensor-collector
   ExecStartPre=/opt/miot-sensor-collector/.venv/bin/alembic upgrade head
   ExecStart=/opt/miot-sensor-collector/.venv/bin/uvicorn miot_collector.main:app --host 0.0.0.0 --port 8000
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```
   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now miot-collector
   ```
7. Set up the daily backup, see "Backup and recovery".

## Checking that it works

On the VM:

```sh
curl http://localhost:8000/api/v1/health
```

```json
{"status": "ok", "version": "0.2.0", "db": true,
 "polls": {"g82": {"url": "https://<host>/<path>", "last_ok": "2026-12-16T10:00:30Z",
                   "last_error": null, "last_error_at": null}}}
```

- `"db": true`: the database works. Without it the answer is `503`.
- `polls.g82`: the state of the G82 API. `last_ok` is the last answer that was
  stored; `last_error` says why the last request failed and is `null` again
  once it works. `"polls": {}` means `G82_API_URL` is not set.

From another machine on campus, to check the firewall:

```sh
curl http://dt-core-01.ovgu.de:8000/api/v1/health
```

A test with simulated nodes: three fake G29 nodes (IDs 18, 19, 20) send three
packets each, then the nodes are listed:

```sh
sudo docker compose exec app python tools/simulate_nodes.py --interval 1 --rounds 3   # with Docker
.venv/bin/python tools/simulate_nodes.py --interval 1 --rounds 3                      # without Docker
curl http://localhost:8000/api/v1/nodes
```

Every simulated packet must be answered with `201`. The interactive API
documentation is at `http://<host>:8000/docs`.

The simulated packets stay in the database. To start the real operation with
an empty database, see "Removing all data".

## Configuration

The settings are environment variables in `.env` (the full list is in
`.env.example` and in the README). After a change:

```sh
sudo docker compose up -d                  # with Docker: recreates the app with the new values
sudo systemctl restart miot-collector      # without Docker
```

With Docker, a `$` in a value of `.env` has to be written as `$$`.

`config/node_rooms.json` assigns rooms to nodes. Its three entries are
placeholders for the simulator; the real table follows when the real nodes
are connected. A node that is not in the file still works: it appears in
`/api/v1/nodes` with its first values, without a room. After editing the
file, run `sudo docker compose up -d --build` (the file is built into the
image) or restart the service.

## Maintenance

### Regular checks

| What | How often | How |
|---|---|---|
| The service answers | continuously (monitoring) or daily | `curl -fsS http://localhost:8000/api/v1/health`: exit code 0 when the database works |
| G82 is fetched | daily | `polls.g82.last_ok` in the health answer is recent, `last_error` is `null` |
| Errors in the log | weekly | `sudo docker compose logs --since 168h app \| grep -E "WARNING\|ERROR"` |
| Disk space | weekly | `df -h /var/lib/docker /var/backups`, and the database size (below) |
| Backups exist and can be read | monthly | "Testing a backup" below |

Database size, by table:

```sh
sudo docker compose exec db psql -U miot -d miot -c "
  SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class
  WHERE relname IN ('raw_messages', 'readings', 'latest_readings', 'nodes')"
```

### Everyday tasks

| Task | With Docker | Without Docker |
|---|---|---|
| Logs | `sudo docker compose logs -f app` | `journalctl -u miot-collector -f` |
| State | `sudo docker compose ps` | `systemctl status miot-collector` |
| Restart | `sudo docker compose restart app` | `sudo systemctl restart miot-collector` |
| Stop / start | `sudo docker compose stop` / `sudo docker compose up -d` | `sudo systemctl stop` / `start miot-collector` |
| Database shell | `sudo docker compose exec db psql -U miot -d miot` | `sudo -u postgres psql miot` |

Run the Docker commands in `/opt/miot-sensor-collector`.

### Logs

The app logs every request (one line per received packet), the start, and
every failure. With Docker each container keeps at most 5 log files of 10 MB
(set in `docker-compose.yml`), so the logs do not fill the disk. Without
Docker the logs go to the journal, which systemd rotates.

## Updating

A new version comes as a new package. The update keeps the database: the
Docker volume has a fixed name, and the app migrates the schema at the start.
The old directory stays as it is, for a rollback.

1. **Back up** the database (see "Backup and recovery"):
   ```sh
   cd /opt/miot-sensor-collector
   sudo mkdir -p /var/backups/miot
   sudo docker compose exec -T db pg_dump -U miot -Fc miot | sudo tee /var/backups/miot/before-update.dump > /dev/null
   ```
2. **Put the new version next to the old one** and take over `.env`:
   ```sh
   cd /opt
   sudo mv miot-sensor-collector miot-sensor-collector.old
   sudo tar -xzf miot-sensor-collector-<new version>.tar.gz -C /opt
   sudo cp -p miot-sensor-collector.old/.env miot-sensor-collector/
   ```
   If `config/node_rooms.json` was edited, copy it over as well.
3. **Start the new version:**
   ```sh
   cd /opt/miot-sensor-collector
   sudo docker compose up -d --build
   ```
   Without Docker: steps 3 of the installation (a new `.venv` in the new
   directory), then `sudo systemctl restart miot-collector`.
4. **Check** that the health answer shows the new `version`, `"db": true`, and
   that new values arrive (`/api/v1/nodes`, `last_seen`).

### Rolling back an update

The new version may have changed the database schema, so a rollback goes back
to the old directory **and** to the backup of step 1:

```sh
cd /opt/miot-sensor-collector && sudo docker compose down     # keeps the volume
cd /opt && sudo mv miot-sensor-collector miot-sensor-collector.failed
sudo mv miot-sensor-collector.old miot-sensor-collector
cd miot-sensor-collector
sudo docker compose build app     # both versions build the same image name
sudo docker compose up -d db
```

Then restore `/var/backups/miot/before-update.dump` as described in
"Restoring a backup". Without Docker: stop the service, move the directories
back the same way, restore the backup, start the service. Values that arrived
between the update and the rollback are lost.

## Backup and recovery

### Daily backup

`pg_dump` in its custom format (`-Fc`) writes a consistent copy while the app
keeps running. A daily job at 03:00 that keeps 14 days, as
`/etc/cron.d/miot-backup` (with Docker):

```cron
0 3 * * * root mkdir -p /var/backups/miot && cd /opt/miot-sensor-collector && docker compose exec -T db pg_dump -U miot -Fc miot > /var/backups/miot/miot-$(date +\%F).dump && find /var/backups/miot -name 'miot-*.dump' -mtime +14 -delete
```

Without Docker the same job runs
`sudo -u postgres pg_dump -Fc miot > /var/backups/miot/miot-$(date +\%F).dump`.

A backup on the VM does not help when the VM is lost: copy
`/var/backups/miot` to another machine regularly (the university's backup
system, or `rsync` to a storage server).

### Testing a backup

Read the newest backup into a temporary database and count the values:

```sh
cd /opt/miot-sensor-collector
latest=$(ls -t /var/backups/miot/*.dump | head -1)
sudo docker compose exec -T db createdb -U miot miot_restore_test
sudo docker compose exec -T db pg_restore -U miot -d miot_restore_test --no-owner < "$latest"
sudo docker compose exec -T db psql -U miot -d miot_restore_test -c "SELECT count(*) FROM readings"
sudo docker compose exec -T db dropdb -U miot miot_restore_test
```

### Restoring a backup

This replaces the whole database with the backup. Values that arrived after
the backup are lost.

With Docker:

```sh
cd /opt/miot-sensor-collector
sudo docker compose stop app
sudo docker compose exec -T db dropdb -U miot miot
sudo docker compose exec -T db createdb -U miot miot
sudo docker compose exec -T db pg_restore -U miot -d miot --no-owner < /var/backups/miot/<file>.dump
sudo docker compose up -d
curl http://localhost:8000/api/v1/health
```

Without Docker:

```sh
sudo systemctl stop miot-collector
sudo -u postgres dropdb miot
sudo -u postgres createdb --owner miot miot
sudo -u postgres pg_restore -d miot --no-owner --role=miot < /var/backups/miot/<file>.dump
sudo systemctl start miot-collector
```

If the backup comes from an older version, the app migrates it at the start.
A backup from a newer version than the installed one does not start (the
log says `Can't locate revision`): install that version first.

### What to do when

| Situation | What to do |
|---|---|
| The app crashed | It restarts by itself (Docker `restart: unless-stopped`, systemd `Restart=on-failure`). If it keeps restarting, the log says why (see "Troubleshooting"). |
| The VM was rebooted | Nothing: Docker and the service start with the system. Check the health answer. |
| The disk is full | The database stops accepting data (`503` to the nodes, `"db": false`). Free space: old backups, unused Docker images (`sudo docker image prune`). Never delete the volume `miot-sensor-collector_pgdata`. Then `sudo docker compose up -d`. |
| The database is damaged or lost | Restore the newest backup ("Restoring a backup"). |
| The VM is lost | Install on a new VM as described above, with the saved `.env`; then restore the newest backup from the copy outside the VM; then point the firewall and the testbed experiment at the new address. |
| An update went wrong | "Rolling back an update". |
| G82 values do not arrive | `polls.g82.last_error` in the health answer says why; see "Troubleshooting". |
| A source sent values that were stored wrongly | Every value points to its raw message (`readings.raw_id`), and the raw messages are kept. Ask the developers: the values can be deleted and the raw messages parsed again. |

## Removing all data

With Docker, `sudo docker compose down -v` deletes the containers and the
database volume; `sudo docker compose up -d` then starts with an empty
database. Without Docker:

```sh
sudo systemctl stop miot-collector
sudo -u postgres dropdb miot && sudo -u postgres createdb --owner miot miot
sudo systemctl start miot-collector
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `docker: 'compose' is not a docker command` | The Compose v2 plugin is missing (package `docker-compose-plugin`). The old `docker-compose` v1 is not supported. |
| The build fails while downloading images or packages | The VM has no internet access, or needs a proxy. Configure the proxy for the Docker daemon, or ask us for a prebuilt image file (`docker load -i ...`). |
| `health` answers `503` with `"db": false` | The app does not reach the database. Docker: `sudo docker compose ps` and `sudo docker compose logs db`. Without Docker: check `DATABASE_URL` in `.env` and that PostgreSQL accepts password logins from `localhost` (`pg_hba.conf`). |
| `password authentication failed` after changing `POSTGRES_PASSWORD` | The password is set only when the volume is created. Set the new one in the database too: `sudo docker compose exec db psql -U miot -d miot -c "ALTER USER miot PASSWORD '<new>'"`, then `sudo docker compose up -d`. |
| The app container keeps restarting | Usually the migration at the start fails; `sudo docker compose logs app` shows why. |
| `curl` works on the VM, but not from another machine | The firewall blocks port 8000 (see "Network"). |
| `port is already allocated` | Port 8000 or 5433 is taken on the VM. Set `APP_PORT` or `DB_PORT` in `.env` to another port and tell us the new API port. |
| The G29 nodes do not show up | Data only arrives while our testbed experiment runs. The app log shows every received packet; nothing in it means the packets do not reach the VM (firewall). |
| `"polls": {}` in the health answer | `G82_API_URL` is not set, G82 is not fetched. |
| `polls.g82.last_error` is `HTTP 401` or `HTTP 403` | The API rejects the credentials: check `G82_API_URL` and `G82_API_HEADERS`. |
| `polls.g82.last_error` names a connection error or a timeout | The VM does not reach the API: test with `curl -v '<G82_API_URL>'` on the VM; a firewall or a proxy is in the way. |
| `polls.g82.last_error` is `answer is larger than 1048576 bytes` | The API sends more than 1 MB per answer; tell us, the limit is in `proc/poll.py`. |
| Unity receives REST data but no WebSocket messages through a reverse proxy | The proxy has to pass on WebSocket upgrades (nginx: `proxy_http_version 1.1` and the `Upgrade` / `Connection` headers). |
| `python3.12: command not found` | The distribution has an older Python (Debian 12: 3.11). Use Docker. |
