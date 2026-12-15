# Deploying miot-sensor-collector

How to install and run the backend on a server. The rest of the project
(API, packet format, development) is described in [README.md](README.md).

## How it is set up

One Python web application and one PostgreSQL database:

```
testbed nodes (APU hosts, 172.21.0.0/16) --HTTP POST :8000--> app ---> PostgreSQL
Unity <---------------- REST + WebSocket :8000 ---------------- app
```

- **app**: FastAPI served by uvicorn, Python 3.12. It receives the packets of
  the nodes, stores them, and serves them to Unity over REST and a WebSocket.
  It keeps no files of its own: all data is in the database.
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
images, plus the database, which grows by about 30 MB per node and day
(measured: one packet every 10 s with six values, raw packet and readings).
That is roughly 1 GB per node and month, 3 GB a month for three nodes.

## Network

- **Inbound TCP 8000** from the testbed network `172.21.0.0/16` (the APU
  hosts of the nodes post from there) and from the machines that run Unity.
- **Not from the internet.** This is a prototype: the endpoint the nodes post
  to has no authentication and CORS is open, so anyone who reaches the port
  can read the data and send packets.
- PostgreSQL stays local. With Docker it is published on `127.0.0.1:5433`
  only, for `psql` on the VM.
- Later, the G82 data from Siemens will arrive from the internet at
  `/api/v1/ingest/g82` (with a token). That will need HTTPS through a reverse
  proxy; it is not needed now.

## Installation with Docker

1. Unpack the package, for example to `/opt`:
   ```sh
   sudo tar -xzf miot-sensor-collector-*.tar.gz -C /opt
   cd /opt/miot-sensor-collector
   ```
2. Set a database password. It is stored when the database is created at the
   first start; changing it in `.env` later does not change it in the
   database (see "Troubleshooting").
   ```sh
   printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" > .env
   chmod 600 .env
   ```
   Everything else has a working default. All settings are listed in
   `.env.example` and in the README.
3. Build and start:
   ```sh
   docker compose up -d --build
   ```
   The first build downloads the images and packages and takes a few
   minutes. Both containers restart by themselves after a crash and after a
   reboot, as long as the Docker service is enabled
   (`systemctl is-enabled docker`).
4. Check it, see "Checking that it works".

The data is in the Docker volume `miot-sensor-collector_pgdata` and survives
restarts, rebuilds and updates.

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
4. Point it at the database. `.env` is read from the working directory. A
   password with characters such as `@ : / %` has to be URL-encoded here.
   ```sh
   sudo sh -c 'cat > .env' <<'EOF'
   DATABASE_URL=postgresql+asyncpg://miot:<password>@localhost:5432/miot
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

## Checking that it works

On the VM:

```sh
curl http://localhost:8000/api/v1/health
# {"status":"ok","db":true}
```

From another machine on campus, to check the firewall:

```sh
curl http://dt-core-01.ovgu.de:8000/api/v1/health
```

A test with simulated nodes: three fake nodes (IDs 18, 19, 20) send three
packets each, then the nodes are listed:

```sh
docker compose exec app python tools/simulate_nodes.py --interval 1 --rounds 3   # with Docker
.venv/bin/python tools/simulate_nodes.py --interval 1 --rounds 3                 # without Docker
curl http://localhost:8000/api/v1/nodes
```

Every simulated packet must be answered with `201`. The interactive API
documentation is at `http://<host>:8000/docs`.

The simulated packets stay in the database. To start the real operation with
an empty database, see "Removing all data".

## Operation

| Task | With Docker | Without Docker |
|---|---|---|
| Logs | `docker compose logs -f app` | `journalctl -u miot-collector -f` |
| State | `docker compose ps` | `systemctl status miot-collector` |
| Restart | `docker compose restart app` | `sudo systemctl restart miot-collector` |
| Database shell | `docker compose exec db psql -U miot -d miot` | `psql -h localhost -U miot miot` |
| Backup | `docker compose exec -T db pg_dump -U miot miot \| gzip > miot-$(date +%F).sql.gz` | `pg_dump -h localhost -U miot miot \| gzip > miot-$(date +%F).sql.gz` |

### Updating to a new version

Unpack the new package over the old directory (`.env` is not part of the
package and stays), then:

```sh
docker compose up -d --build                     # with Docker
```

```sh
sudo .venv/bin/pip install -r requirements.txt   # without Docker
sudo .venv/bin/pip install --no-deps --force-reinstall .
sudo systemctl restart miot-collector
```

The database is migrated at the start, the data stays.

### Node table

`config/node_rooms.json` assigns rooms to nodes. Its three entries are
placeholders for the simulator; the real table follows when the real nodes
are connected. A node that is not in the file still works: it appears in
`/api/v1/nodes` with its first packet, without a room. After editing the file,
run `docker compose up -d --build` (the file is built into the image) or
restart the service.

### Removing all data

With Docker, `docker compose down -v` deletes the containers and the
database volume; `docker compose up -d` then starts with an empty database.
Without Docker:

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
| `health` answers `503` with `"db": false` | The app does not reach the database. Docker: `docker compose ps` and `docker compose logs db`. Without Docker: check `DATABASE_URL` in `.env` and that PostgreSQL accepts password logins from `localhost` (`pg_hba.conf`). |
| `password authentication failed` after changing `POSTGRES_PASSWORD` | The password is set only when the volume is created. Set the new one in the database too: `docker compose exec db psql -U miot -d miot -c "ALTER USER miot PASSWORD '<new>'"`, then `docker compose up -d`. |
| The app container keeps restarting | Usually the migration at the start fails; `docker compose logs app` shows why. |
| `curl` works on the VM, but not from another machine | The firewall blocks port 8000 (see "Network"). |
| `port is already allocated` | Port 8000 or 5433 is taken on the VM. Set `APP_PORT` or `DB_PORT` in `.env` to another port and tell us the new API port. |
| The nodes do not show up | Data only arrives while our testbed experiment runs. The app log shows every received packet; nothing in it means the packets do not reach the VM (firewall). |
| Unity receives REST data but no WebSocket messages through a reverse proxy | The proxy has to pass on WebSocket upgrades (nginx: `proxy_http_version 1.1` and the `Upgrade` / `Connection` headers). |
| `python3.12: command not found` | The distribution has an older Python (Debian 12: 3.11). Use Docker. |
