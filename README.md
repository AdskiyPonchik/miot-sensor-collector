# miot-sensor-collector

Python backend for the Campus Digital Twin: collects and stores the sensor
data of the MIoT boards in G29 (they post it, the firmware is a separate
repository) and of the building automation of G82 (the backend fetches it
from the university's API), and serves it to Unity.

Upstream repository (GitLab, OVGU):
https://code.ovgu.de/comsys-group/campus-digital-twin/miot-sensor-collector

This is prototype v0: the whole chain `node -> HTTP POST -> Proc -> PostgreSQL
-> REST/WebSocket` works end to end, fed by simulated G29 nodes.

```
node (G29) --HTTP POST--> /api/v1/ingest/g29 --> MIoTProc.handle()
                                                   1. raw_messages  (always, first)
                                                   2. parse()       (packet v1 -> ReadingBatch)
                                                   3. nodes + readings
                                                   4. LiveHub ------> WebSocket /api/v1/ws
Unity <-- REST /api/v1/nodes/... <-- PostgreSQL

backend --GET every 30 s--> university API (G82) --> G82Proc.handle()
                                                   raw_messages only, until the format is known
```

Architecture, data flows and database schema with diagrams:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

Installing it on a server: [DEPLOY.md](DEPLOY.md).

## Quick start

Requirements: Docker with Compose v2. For the simulator and the tests also
[uv](https://docs.astral.sh/uv/) (it fetches Python 3.12 by itself).

```sh
docker compose up --build        # Postgres + app; add -d to run in the background
curl localhost:8000/api/v1/health
# {"status":"ok","version":"0.2.0","db":true,"polls":{}}
```

On start the app container runs `alembic upgrade head`, then loads
`config/node_rooms.json` into the `nodes` table. Data lives in the Docker volume
`pgdata` and survives restarts; `docker compose down -v` deletes it.

The interactive API docs are at http://localhost:8000/docs.

| Port | What | Reachable from |
|---|---|---|
| 8000 | API; the nodes post here, Unity reads here | the network (`APP_PORT`) |
| 5433 | Postgres, for tests and `psql` | localhost only (`DB_PORT`) |

Postgres is published on 5433, not 5432, so that it does not collide with
another local Postgres.

## Simulated nodes

```sh
uv run python tools/simulate_nodes.py                          # nodes 18 19 20, every 10 s
uv run python tools/simulate_nodes.py --interval 2 --bad-every 5
uv run python tools/simulate_nodes.py --nodes 18 --with-time --rounds 3
```

| Option | Default | Meaning |
|---|---|---|
| `--url` | `http://localhost:8000` | backend |
| `--nodes` | `18 19 20` | node IDs |
| `--interval` | `10` | seconds between packets of one node |
| `--bad-every N` | off | every N-th packet is broken (alternately not JSON, `v: 2`) |
| `--error-rate` | `0.03` | chance per packet that a sensor chip "does not answer" |
| `--with-time` | off | set `measured_at` as a node with SNTP would |
| `--rounds` | `0` (forever) | packets per node, then stop |
| `--seed` | random | repeatable values |

Each node prints one line per packet with the answer of the backend. The
values drift slowly around a per-node baseline. Without uv, the same script
runs inside the container:
`docker compose exec app python tools/simulate_nodes.py`.

## Packet contract v1

A node posts one packet with all its readings every 10 s:
`POST /api/v1/ingest/g29`, `Content-Type: application/json`, at most 16 KB.
The building comes from the path, not from the body.

```json
{
  "v": 1,
  "node_id": 18,
  "seq": 1042,
  "uptime_ms": 10420000,
  "measured_at": null,
  "experiment_id": null,
  "readings": [
    {"sensor": "bme680", "quantity": "temperature", "value": 21.53, "unit": "C"},
    {"sensor": "sht3x",  "quantity": "temperature", "value": 21.41, "unit": "C"}
  ],
  "errors": [
    {"sensor": "sht3x", "quantity": "humidity", "code": "no_response"}
  ]
}
```

| Field | Type | Rule |
|---|---|---|
| `v` | int | schema version; only `1` is accepted |
| `node_id` | int 0-255 | byte from the EEPROM; `254` (0xFE) and `255` (0xFF) mean the EEPROM holds no ID: accepted, with a warning in the log |
| `seq` | int | packet counter since boot (shows losses and reboots) |
| `uptime_ms` | int | uptime of the node |
| `measured_at` | ISO 8601 with offset, or `null` | `null` until the node has SNTP; then `received_at` is used. Also used when the time is more than 5 min ahead of the arrival or more than 24 h behind it: the node's clock is wrong |
| `experiment_id` | string or `null` | optional |
| `readings[]` | array | may be empty when no sensor answered |
| `errors[]` | array | sensors that did not answer; the packet is sent anyway |

Types are checked strictly (`"18"` is not a number). Names, codes and units
are printable ASCII (`C`, `%RH`, `hPa`, `Ohm`); `value` must be a finite
number. Unknown extra fields are ignored. A node is identified by the pair
`(building, node_id)`. In the packet `node_id` is a number; the backend stores
and serves it as text (`18` -> `"18"`), the type used for every source (see
"API for Unity").

Answers of the receiver:

| Code | When | Raw packet stored | Node sends again |
|---|---|---|---|
| 201 | stored and parsed: `{"raw_id": 123, "status": "ok"}` | yes | no |
| 422 | stored, parsing failed: `{"raw_id": 124, "status": "failed", "error": "..."}` | yes | no, the packet itself is wrong |
| 404 | unknown building in the path | no | no |
| 413 | body larger than 16 KB | no | no |
| 503 | database unavailable | no | yes, with the next packet |

```sh
# valid packet -> 201
curl -i localhost:8000/api/v1/ingest/g29 -H 'Content-Type: application/json' \
  -d '{"v":1,"node_id":18,"seq":1,"uptime_ms":1000,"measured_at":null,
       "readings":[{"sensor":"sht3x","quantity":"temperature","value":21.4,"unit":"C"}],
       "errors":[]}'

# broken packet -> 422, still kept in raw_messages with parse_status 'failed'
curl -i localhost:8000/api/v1/ingest/g29 -H 'Content-Type: application/json' -d '{oops'
```

## Building G82 (building automation)

The data of G82 is not posted to the backend: the backend fetches it. Every
`G82_POLL_INTERVAL_S` seconds (30) it sends `GET <G82_API_URL>` with the
headers from `G82_API_HEADERS` and stores the answer. Without `G82_API_URL`
G82 is not polled (a warning at the start says so).

The format of the answer is not known yet, so nothing is parsed: every
answer is stored in `raw_messages` (`source` `poll`, `path` the URL) with
`parse_status` `pending`, and nothing goes to `readings`, `nodes` or the
WebSocket. When a sample is there, `G82Proc.parse()` gets written and the
pending rows can be parsed.

| Answer of the API | Stored | `parse_status` |
|---|---|---|
| 200 with JSON | yes | `pending` |
| 200, not JSON | yes, as text | `failed` |
| any other status, no answer within 10 s, more than 1 MB | no | |

A failure is logged once, and once more when the API answers again. The
health check shows the state of every polled source:

```sh
curl localhost:8000/api/v1/health
# {"status":"ok","version":"0.2.0","db":true,"polls":{"g82":{"url":"https://.../values",
#   "last_ok":"2026-12-16T10:00:30Z","last_error":null,"last_error_at":null}}}
```

Credentials go either into the URL (`https://user:password@host/...` or an
API key in the query) or into the headers, for example
`G82_API_HEADERS={"Authorization": "Bearer <token>"}`. They stay in the
settings: logs, the health check and `raw_messages` show the URL without
user, password and query.

```sh
# what the API has answered so far
docker compose exec db psql -U miot -d miot -c \
  "SELECT id, received_at, payload FROM raw_messages WHERE source = 'poll' ORDER BY id DESC LIMIT 5"
```

## API for Unity

All paths are under `/api/v1`, all times are ISO 8601 UTC (`...Z`). `ts` is the
time of a measurement: `measured_at` when the node had a clock, else
`received_at`.

| Method | Path | Answer |
|---|---|---|
| GET | `/health` | `{"status":"ok","version":"0.2.0","db":true,"polls":{...}}`; 503 and `db: false` without the database; `polls`: state of every polled API |
| GET | `/nodes` | all nodes: `building`, `node_id`, `room`, `last_seen`, `online` |
| GET | `/nodes/{building}/{node_id}/latest` | newest value of every `sensor` + `quantity` pair |
| GET | `/nodes/{building}/{node_id}/readings` | history, newest first; filters `quantity`, `from` (inclusive), `to` (exclusive), `limit` (default 500, max 5000), `before_id` (next page) |
| WS | `/ws` | first a `snapshot`, then a `batch` per packet |

- `node_id` is a string for every building: a G29 node is `"18"`, a data
  point of a building automation system can be a name. It has 1 to 64
  characters out of `A-Z a-z 0-9 . _ : ~ -`, so it can be put into a URL as
  it is; anything else in the path gives 422. Nodes are listed by building,
  numeric IDs in numeric order.
- `online` is true when the last packet is less than `OFFLINE_AFTER_S` (30 s,
  three send intervals) old.
- A node that is not known in the path gives 404. Nodes from
  `node_rooms.json` are known before they send anything.
- To page through a long history, ask for the next page with `to` = `ts` and
  `before_id` = `id` of the last row, until the answer is empty. `to` alone
  would skip values: all values of a packet have the same `ts`, and a page can
  end in the middle of a packet.
- In `from`/`to`, write UTC as `Z` (`2026-12-06T15:00:00Z`): a `+` in a URL
  means a space, so an offset like `+01:00` must be sent as `%2B01:00`. A time
  without offset is taken as UTC.

```sh
curl localhost:8000/api/v1/nodes
curl localhost:8000/api/v1/nodes/g29/18/latest
curl 'localhost:8000/api/v1/nodes/g29/18/readings?quantity=temperature&from=2026-12-06T15:00:00Z&limit=10'
curl 'localhost:8000/api/v1/nodes/g29/18/readings?to=2026-12-06T15:42:10Z&before_id=1234'   # next page
uv run python -m websockets ws://localhost:8000/api/v1/ws
```

WebSocket messages carry their version `v`:

```json
{"v": 1, "type": "snapshot", "nodes": [{"building": "g29", "node_id": "18", "room": "G29-312", "last_seen": "2026-12-06T15:42:10Z", "online": true, "latest": [{"sensor": "sht3x", "quantity": "temperature", "value": 21.41, "unit": "C", "ts": "2026-12-06T15:42:10Z"}]}]}
{"v": 1, "type": "batch", "building": "g29", "node_id": "18", "room": "G29-312", "ts": "2026-12-06T15:42:20Z", "readings": [...], "errors": [...]}
```

The client is subscribed before the snapshot is read, so no batch is lost
between the two (one may appear in both). Each client has a queue of 100
messages; a client that falls behind loses its oldest messages instead of
slowing down the pipeline. CORS is open to every origin (v0 only).

## Configuration

Environment variables, or a `.env` file (see `.env.example`). Everything has a
default, so `.env` is optional.

| Variable | Default | Used by |
|---|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `miot` / `miot` / `miot` | Compose |
| `DB_PORT` | `5433` | Compose: host port of Postgres |
| `APP_PORT` | `8000` | Compose: host port of the API |
| `DATABASE_URL` | `postgresql+asyncpg://miot:miot@localhost:5433/miot` | app, Alembic, tests; Compose sets its own for the container |
| `OFFLINE_AFTER_S` | `30` | app |
| `NODE_ROOMS_PATH` | `config/node_rooms.json` | app |
| `G82_API_URL` | empty: G82 is not polled | app: the API with the data of G82 |
| `G82_POLL_INTERVAL_S` | `30` | app: seconds from one request to the next |
| `G82_API_HEADERS` | `{}` | app: extra headers as a JSON object, e.g. for a token |
| `LOG_LEVEL` | `INFO` | app |

`config/node_rooms.json` maps nodes to rooms. The entries are placeholders
until the lab provides the real table; they are upserted into `nodes.room` at
every start (rooms only, nothing is deleted). `node_id` may be written as text
or, for G29, as a number:

```json
[{"building": "g29", "node_id": "18", "room": "G29-312"}]
```

## Database

Four tables, created by Alembic (`migrations/`), not by `create_all()`:

- `raw_messages`: every packet as it arrived, stored first. `payload` (JSONB)
  when the body is JSON, otherwise `payload_text`; `parse_status` is
  `pending`, `ok` or `failed` with `parse_error`.
- `nodes`: one row per `(building, node_id)` with `room`, `first_seen`,
  `last_seen`, `last_seq`.
- `readings`: one row per value, with `raw_id` pointing to its packet, so every
  value can be traced back and the parser can be run again.
- `latest_readings`: the newest value of every `(building, node_id, sensor,
  quantity)`, updated in the same transaction as `readings`. `/latest` and the
  WebSocket snapshot read only this table, so they stay fast however long the
  history grows. A packet that arrives late with an older measurement does not
  replace a newer value.

The history queries filter and sort by `coalesce(measured_at, received_at)`
(`TS` in `repo.py`), and the indexes `readings_node_q_ts` and
`readings_node_ts` are built on exactly this expression. Change both together,
or Postgres stops using the indexes.

```sh
docker compose exec db psql -U miot -d miot
```

## Development

```sh
uv sync                          # .venv with all dependencies, incl. dev
docker compose up -d db          # the integration tests need Postgres
uv run pytest                    # unit + integration tests
uv run ruff check . && uv run ruff format --check .
```

The integration tests use a separate database `miot_test` in the same Postgres
(created and migrated automatically, emptied before every test). Without a
reachable Postgres they are skipped and only the unit tests run, except in CI
(environment variable `CI` set), where that is an error. Another database URL
can be given with `TEST_DATABASE_URL`.

Running the app on the host instead of in Docker:

```sh
docker compose up -d db
uv run alembic upgrade head
uv run uvicorn miot_collector.main:app --reload
```

`requirements.txt` (for installs without Docker, see DEPLOY.md) is generated
from `uv.lock`; after changing dependencies, regenerate it, CI checks it:
`uv export --frozen --no-dev --no-emit-project --format requirements-txt --no-header --quiet -o requirements.txt`.

A schema change is a new migration:
`uv run alembic revision --autogenerate -m "..."`, then check the generated file.

### CI

`.gitlab-ci.yml` (GitLab) and `.github/workflows/ci.yml` (GitHub) run the same
two jobs in `python:3.12-slim`. GitLab runs them on every push and merge
request; GitHub on pushes to `main` and on pull requests, so that a branch with
an open pull request is not tested twice:

- `lint`: `ruff check` and `ruff format --check`;
- `test`: `pytest` against a `postgres:16-alpine` service, then
  `alembic check`, which fails when the ORM models and the migrations describe
  different schemas.

On GitLab the jobs need a runner with the Docker executor (`image:` and
`services:` are ignored by a shell runner).

### Adding a source

`Proc` (in `proc/base.py`) owns the pipeline: `handle()` stores the raw
packet, calls `parse()`, stores the batch and publishes it. A transport class
turns what it gets into a `RawMessage`: `HTTPProc` for sources that post to
the backend, `PollProc` for APIs the backend fetches. A building class only
implements `parse()`: `MIoTProc` (an `HTTPProc`), `G82Proc` (a `PollProc`).
Another source is one more subclass of either, registered in `main.py`: in
`procs` (served at `POST /api/v1/ingest/{building}`) or in `pollers` (started
as a background task). `parse()` returning `None` keeps the packet `pending`
(G82 for now). A source that has no node ID of 0-255 uses its own text IDs
(see `node_id` in "API for Unity"). More in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Layout

```
alembic.ini, migrations/        schema migrations
config/node_rooms.json          node -> room, placeholders for now
src/miot_collector/
  main.py                       FastAPI app, Proc registry, lifespan
  config.py                     settings, node_rooms.json loader
  db.py                         engine, sessions
  models.py                     ORM: RawMessage, Node, Reading, LatestReading
  schemas.py                    PacketV1, ReadingBatch, API and WebSocket messages
  repo.py                       all SQL
  live.py                       LiveHub
  proc/base.py                  Proc, RawMessage, ParseError
  proc/http.py                  HTTPProc: sources that post
  proc/poll.py                  PollProc: APIs the backend fetches
  proc/miot.py                  MIoTProc (G29)
  proc/g82.py                   G82Proc (building automation): raw storage only
  api/ingest.py, rest.py, ws.py
tools/simulate_nodes.py         simulated G29 nodes
tools/make_package.sh           deployment package from a commit
docs/ARCHITECTURE.md            architecture, data flows, database schema
tests/                          pytest
```
