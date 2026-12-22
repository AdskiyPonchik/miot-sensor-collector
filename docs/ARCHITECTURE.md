# Architecture of miot-sensor-collector

How the backend of the Campus Digital Twin is built: its parts, how the data
flows through them, and how it is stored. Installation and operation are in
[DEPLOY.md](../DEPLOY.md), the API and the packet format in
[README.md](../README.md).

The diagrams are written in Mermaid, which GitLab and GitHub draw in place;
other viewers show their source text, which is readable as well.

## Purpose

The backend collects measurements from several kinds of sources, keeps all of
them in one database, and serves them to the Unity digital twin:

- **MIoT nodes in G29**: boards with temperature, humidity, pressure and gas
  sensors in the testbed. They send one packet every 10 s.
- **Building automation of G82**: the university's API, which the backend
  asks every 30 s.
- **Future sources**: another building, another sensor network, another API.
  Each is one class in the code (see "Adding a source").

## Components

```mermaid
flowchart LR
    subgraph G29["Building G29: MIoT testbed"]
        STM["Nucleo board<br/>firmware c_sensors"] -- "UART, 1 JSON line / 10 s" --> APU["APU host<br/>sender program"]
    end
    subgraph VM["University VM dt-core-01"]
        APP["app<br/>FastAPI + uvicorn<br/>Python 3.12"]
        DB[("PostgreSQL<br/>volume pgdata")]
        APP <-->|SQL| DB
    end
    BAS["University API<br/>building automation G82"]
    UNITY["Unity<br/>digital twin"]

    APU -- "HTTP POST :8000<br/>/api/v1/ingest/g29" --> APP
    APP -- "HTTP GET every 30 s" --> BAS
    UNITY -- "REST :8000<br/>/api/v1/nodes/..." --> APP
    APP -- "WebSocket :8000<br/>/api/v1/ws" --> UNITY
```

| Part | What it does | Where |
|---|---|---|
| Nucleo board | measures, prints one packet (contract v1) per line on its UART | testbed node in G29 |
| APU host | reads the UART and posts every packet to the backend; runs as a testbed experiment | testbed node in G29 |
| app | receives and fetches the data, stores it, serves it to Unity | VM, container `app` |
| PostgreSQL | stores everything; reachable only by the app | VM, container `db` |
| University API | delivers the current values of the building automation of G82 | university network |
| Unity | reads the stored data (REST) and the live data (WebSocket) | the Unity machines |

Network: the app listens on TCP 8000 (nodes and Unity) and opens outbound
connections to the university API. PostgreSQL is not published to the
network.

## Inside the app

```mermaid
classDiagram
    direction TB
    class Proc {
        <<abstract>>
        building
        source
        handle(msg) HandleResult
        parse(msg) ReadingBatch*
    }
    class HTTPProc {
        <<abstract>>
        source = "http"
        ingest(request) JSONResponse
    }
    class PollProc {
        <<abstract>>
        source = "poll"
        url
        interval_s
        headers
        poll_once(client) HandleResult
        run(client)
    }
    class MIoTProc {
        building = "g29"
        parse(msg) ReadingBatch
    }
    class G82Proc {
        building = "g82"
        parse(msg) None
    }
    class Repo {
        save_raw()
        save_batch()
        mark_failed()
        list_nodes()
        latest()
        readings()
    }
    class LiveHub {
        subscribe()
        publish(batch, room)
    }
    Proc <|-- HTTPProc
    Proc <|-- PollProc
    HTTPProc <|-- MIoTProc
    PollProc <|-- G82Proc
    Proc --> Repo : stores
    Proc --> LiveHub : publishes
```

The design separates three questions:

- **How the data arrives** is a transport class. `HTTPProc` answers a POST
  from a source; `PollProc` fetches an API at a fixed interval.
- **What the data means** is a building class. It only implements
  `parse()`, which turns one raw message into a `ReadingBatch`: the same
  structure for every source.
- **What happens with it** is the same for all and lives in `Proc.handle()`:
  store raw, parse, store the values, publish them live.

| Module | Content |
|---|---|
| `main.py` | the FastAPI app; at start: database, node rooms, the registry of sources, the polling tasks |
| `proc/base.py` | `Proc` with the pipeline, `RawMessage`, `ParseError`, strict JSON decoding |
| `proc/http.py`, `proc/poll.py` | the two transports |
| `proc/miot.py`, `proc/g82.py` | the two buildings |
| `repo.py` | all SQL |
| `live.py` | `LiveHub`: hands every new batch to the WebSocket clients |
| `api/ingest.py`, `api/rest.py`, `api/ws.py` | the HTTP endpoints |
| `models.py`, `migrations/` | the database schema (ORM models and the Alembic migrations that create it) |
| `schemas.py` | packet contract v1, `ReadingBatch`, the API and WebSocket messages |
| `config.py` | settings from the environment, the room table |

The app runs as **one process**. `LiveHub` lives in its memory, so a second
worker process would not see the packets of the first one.

## Data flows

### The pipeline of every message

Whatever the source, every message goes through `Proc.handle()`:

```mermaid
flowchart TD
    IN["Raw message<br/>(POST body or API answer)"] --> RAW["1. save_raw()<br/>raw_messages, own transaction"]
    RAW --> PARSE{"2. parse()"}
    PARSE -- "ParseError" --> FAILED["mark_failed()<br/>parse_status = failed"]
    PARSE -- "None: no parser for this format yet" --> PENDING["stays parse_status = pending"]
    PARSE -- "ReadingBatch" --> BATCH["3. save_batch(), one transaction:<br/>nodes: upsert, last_seen<br/>readings: one row per value<br/>latest_readings: newest value per series<br/>raw_messages: parse_status = ok"]
    BATCH --> LIVE["4. LiveHub.publish()<br/>to every WebSocket client"]
```

The raw message is stored **first and on its own**. A message that cannot be
parsed, or whose format has no parser yet, is never lost: when the parser is
fixed or written, the stored messages can be parsed again. Every value in
`readings` points to the raw message it came from (`raw_id`).

### A G29 node sends a packet

```mermaid
sequenceDiagram
    autonumber
    participant STM as Nucleo board
    participant APU as APU sender
    participant API as app, POST /api/v1/ingest/g29
    participant P as MIoTProc
    participant DB as PostgreSQL
    participant WS as WebSocket clients

    STM->>APU: one JSON line (packet v1) every 10 s
    APU->>API: POST, body = the line
    API->>P: RawMessage(source http, body, received_at)
    P->>DB: INSERT raw_messages
    P->>P: parse(): check packet v1 strictly
    alt packet is valid
        P->>DB: upsert nodes, INSERT readings, upsert latest_readings, raw ok
        P-)WS: batch message
        API-->>APU: 201 {"raw_id": n, "status": "ok"}
    else packet is wrong
        P->>DB: raw_messages failed + error
        API-->>APU: 422 {"raw_id": n, "status": "failed", "error": "..."}
    else database unavailable
        API-->>APU: 503, the node sends its next packet as usual
    end
```

### The backend fetches G82

```mermaid
sequenceDiagram
    autonumber
    participant T as polling task (in the app)
    participant BAS as University API
    participant P as G82Proc
    participant DB as PostgreSQL

    loop every G82_POLL_INTERVAL_S (30 s)
        T->>BAS: GET G82_API_URL with G82_API_HEADERS
        alt 200 within 10 s, at most 1 MB
            BAS-->>T: JSON
            T->>P: RawMessage(source poll, body, received_at)
            P->>DB: INSERT raw_messages
            P->>P: parse(): format not known yet, returns None
            Note over P,DB: stays pending until the parser is written
        else other status, timeout, no connection
            T->>T: nothing stored, logged once, shown in /api/v1/health
        end
    end
```

### Unity reads the data

```mermaid
sequenceDiagram
    participant U as Unity
    participant A as app
    participant DB as PostgreSQL

    U->>A: GET /api/v1/nodes
    A->>DB: nodes
    A-->>U: building, node_id, room, last_seen, online
    U->>A: GET /api/v1/nodes/{building}/{node_id}/readings?quantity=&from=&to=&before_id=
    A->>DB: readings, newest first
    A-->>U: history
    U->>A: WebSocket /api/v1/ws
    A->>DB: nodes + latest_readings
    A-->>U: snapshot: every node with its newest values
    loop every new batch
        A-->>U: batch: one node, its new values
    end
```

A WebSocket client is subscribed before the snapshot is read, so no batch
falls between the two (one may be in both). Each client has a queue of 100
messages; a client that reads too slowly loses its oldest messages instead
of slowing down the pipeline.

## Database

PostgreSQL, created and changed only by the Alembic migrations in
`migrations/versions/`. The app applies them at every start
(`alembic upgrade head`).

```mermaid
erDiagram
    raw_messages ||--o{ readings : "raw_id"
    nodes ||--o{ readings : "building, node_id"
    nodes ||--o{ latest_readings : "building, node_id"

    raw_messages {
        bigint id PK
        text source "http or poll"
        text path "endpoint or polled URL"
        timestamptz received_at
        jsonb payload "the body, if JSON"
        text payload_text "the body, if not JSON"
        text parse_status "pending, ok, failed"
        text parse_error
    }
    nodes {
        text building PK "g29, g82"
        text node_id PK "18, or a data point name"
        text room "from config/node_rooms.json"
        timestamptz first_seen
        timestamptz last_seen
        integer last_seq "G29 packet counter"
    }
    readings {
        bigint id PK
        bigint raw_id FK
        text building FK
        text node_id FK
        text sensor "bme680"
        text quantity "temperature"
        double value
        text unit "C"
        timestamptz measured_at "clock of the source, if any"
        timestamptz received_at
        text experiment_id
    }
    latest_readings {
        text building PK
        text node_id PK
        text sensor PK
        text quantity PK
        double value
        text unit
        timestamptz ts
    }
```

| Table | One row per | Written | Read by |
|---|---|---|---|
| `raw_messages` | message as it arrived | first, for every message | maintenance, re-parsing |
| `nodes` | device that reports values (`building` + `node_id`) | with every parsed batch; rooms at start | `/nodes`, snapshot |
| `readings` | measured value | with every parsed batch | `/readings` (history) |
| `latest_readings` | series (`building`, `node_id`, `sensor`, `quantity`) | with every parsed batch, only if newer | `/latest`, snapshot |

Rules worth knowing:

- **Time of a value** (`ts` in the API) is `measured_at` when the source had a
  clock, else `received_at`: `coalesce(measured_at, received_at)`. A G29
  time that is more than 5 min ahead of the arrival or more than 24 h behind
  it is dropped (the raw packet keeps it), so a wrong clock cannot block
  `latest_readings`. The
  history indexes `readings_node_q_ts` and `readings_node_ts` are built on
  exactly this expression.
- **`latest_readings`** keeps the newest measurement, not the last arrival: a
  late packet with an older time does not replace a newer value. `/latest`
  and the WebSocket snapshot read only this table, so they stay fast however
  long the history gets.
- **`node_id` is text** (since migration 0003): a G29 node is `"18"`, other
  sources can use names, up to 64 characters out of `A-Z a-z 0-9 . _ : ~ -`.
- **Nothing is deleted** by the app. Growth is about 30 MB per G29 node and
  day; the G82 answers add their own size every 30 s (unknown until a sample
  exists).

| Migration | Change |
|---|---|
| 0001 | `raw_messages`, `nodes`, `readings` |
| 0002 | `latest_readings`, filled from the history; indexes on the time of the measurement |
| 0003 | `node_id` as text in all tables |

## Sources of different kinds

Every source is mapped onto the same model: a **building**, a **node** in it
(anything that reports values: a board, a controller, a data point), and
values with **sensor**, **quantity**, **unit** and a **time**.

| | MIoT nodes (G29) | Building automation (G82) | A future source |
|---|---|---|---|
| Transport | they POST (`HTTPProc`) | the backend GETs (`PollProc`) | either, or a new transport class |
| Node ID | EEPROM byte as text, `"18"` | to be decided from the API's answer | its own text IDs |
| Format | packet v1, parsed | JSON, stored raw (`pending`) until the format is known | its own `parse()` |
| Room | `config/node_rooms.json` | `config/node_rooms.json` or from the data | either |

Limits of the current model: a value is a number (`double`). States such as
on/off can be stored as 1/0; text values stay in `raw_messages` until a
column for them is added.

### Adding a source

1. Write a building class with `building = "<name>"` and a `parse()` that
   returns a `ReadingBatch`, as a subclass of `HTTPProc` (the source posts) or
   `PollProc` (the backend fetches).
2. Register it in `main.py`: in `procs` (it is then served at
   `POST /api/v1/ingest/<name>`) or in `pollers` (started at boot).
3. Add its settings to `config.py`, `.env.example` and `docker-compose.yml`.
4. Write tests next to `tests/test_parse.py` and `tests/test_g82.py`.

The database, the API and Unity need no change: the new nodes appear in
`/api/v1/nodes` with their first values.

## Decisions

| Decision | Why |
|---|---|
| HTTP (REST, WebSocket, POST), no MQTT broker | one service less to run; the nodes' APU hosts and Unity speak HTTP anyway |
| Store the raw message first | nothing is lost when a parser is wrong or missing; values can be traced and parsed again |
| `node_id` as text | building automation and future sources have no 0-255 IDs |
| One app process | the live stream is kept in memory; the load (a few packets per second) needs no more |
| Time of the source if it has a clock, else arrival time | the G29 nodes have no clock yet (`measured_at: null`) |
| No authentication, open CORS (prototype) | inside the campus network only; to be added before the API is reachable from outside |
