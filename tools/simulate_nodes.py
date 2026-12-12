"""Simulated G29 nodes: each one posts a v1 packet to the backend every few seconds.

    uv run python tools/simulate_nodes.py                    # nodes 18 19 20, every 10 s
    uv run python tools/simulate_nodes.py --nodes 18 --interval 2 --bad-every 5

The values drift slowly around a per-node baseline, like a room would.
Now and then a sensor chip "does not answer": its quantities move from
`readings` to `errors`, as on the real board. Stop with Ctrl+C.
"""

import argparse
import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

INGEST_PATH = "/api/v1/ingest/g29"


@dataclass
class Quantity:
    """A value that wanders around `mean` (Ornstein-Uhlenbeck process)."""

    name: str
    unit: str
    mean: float
    noise: float
    digits: int
    value: float = field(init=False)

    def __post_init__(self) -> None:
        self.value = self.mean

    def step(self, rng: random.Random) -> float:
        self.value += 0.05 * (self.mean - self.value) + rng.gauss(0, self.noise)
        return round(self.value, self.digits)


@dataclass
class SimNode:
    node_id: int
    rng: random.Random
    sensors: dict[str, list[Quantity]]
    seq: int = 0
    boot_offset_ms: int = 0

    @classmethod
    def create(cls, node_id: int, seed: int | None) -> "SimNode":
        rng = random.Random(None if seed is None else seed + node_id)
        temp = rng.uniform(19.5, 23.5)
        hum = rng.uniform(32, 50)
        sensors = {
            "bme680": [
                Quantity("temperature", "C", temp, 0.04, 2),
                Quantity("humidity", "%RH", hum, 0.15, 2),
                Quantity("pressure", "hPa", rng.uniform(1005, 1020), 0.05, 1),
                Quantity("gas_resistance", "Ohm", rng.uniform(40_000, 90_000), 400, 0),
            ],
            "sht3x": [
                Quantity("temperature", "C", temp - rng.uniform(0.1, 0.4), 0.04, 2),
                Quantity("humidity", "%RH", hum + rng.uniform(-1.5, 1.5), 0.15, 2),
            ],
        }
        return cls(node_id, rng, sensors, boot_offset_ms=rng.randint(0, 3_600_000))

    def packet(self, started: float, error_rate: float, with_time: bool) -> dict:
        readings, errors = [], []
        for sensor, quantities in self.sensors.items():
            silent = self.rng.random() < error_rate
            for q in quantities:
                value = q.step(self.rng)  # keep drifting even while silent
                if silent:
                    errors.append({"sensor": sensor, "quantity": q.name, "code": "no_response"})
                else:
                    readings.append(
                        {"sensor": sensor, "quantity": q.name, "value": value, "unit": q.unit}
                    )
        now = datetime.now(UTC)
        return {
            "v": 1,
            "node_id": self.node_id,
            "seq": self.seq,
            "uptime_ms": self.boot_offset_ms + int((time.monotonic() - started) * 1000),
            "measured_at": now.isoformat().replace("+00:00", "Z") if with_time else None,
            "experiment_id": None,
            "readings": readings,
            "errors": errors,
        }


def broken_body(packet: dict, count: int) -> tuple[bytes, str]:
    """Every second broken packet is not JSON at all, the others have v=2."""
    if count % 2:
        return b'{"v": 1, "node_id": ', "not JSON"
    return json.dumps({**packet, "v": 2}).encode(), "v=2"


async def run_node(node: SimNode, client: httpx.AsyncClient, args: argparse.Namespace) -> None:
    started = time.monotonic()
    broken = 0
    # Spread the nodes over the interval instead of sending all at once.
    await asyncio.sleep(node.rng.uniform(0, args.interval))
    while args.rounds == 0 or node.seq < args.rounds:
        packet = node.packet(started, args.error_rate, args.with_time)
        label = f"{len(packet['readings'])} readings, {len(packet['errors'])} errors"
        body = json.dumps(packet).encode()
        if args.bad_every and (node.seq + 1) % args.bad_every == 0:
            broken += 1
            body, label = broken_body(packet, broken)
            label = f"BROKEN ({label})"

        stamp = datetime.now().strftime("%H:%M:%S")
        try:
            response = await client.post(
                INGEST_PATH, content=body, headers={"Content-Type": "application/json"}
            )
            answer = f"{response.status_code} {response.text}"
        except httpx.HTTPError as e:
            answer = f"no answer: {e!r}"
        print(
            f"{stamp} node {node.node_id:3d} seq {node.seq:5d} {label:28s} -> {answer}",
            flush=True,
        )

        node.seq += 1
        await asyncio.sleep(args.interval)


async def main(args: argparse.Namespace) -> None:
    nodes = [SimNode.create(node_id, args.seed) for node_id in args.nodes]
    print(
        f"simulating nodes {', '.join(map(str, args.nodes))} -> {args.url}{INGEST_PATH}, "
        f"every {args.interval:g} s (Ctrl+C to stop)"
    )
    async with httpx.AsyncClient(base_url=args.url, timeout=5.0) as client:
        await asyncio.gather(*(run_node(node, client, args) for node in nodes))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", default="http://localhost:8000", help="backend base URL")
    parser.add_argument(
        "--nodes", type=int, nargs="+", default=[18, 19, 20], help="node IDs (0-255)"
    )
    parser.add_argument("--interval", type=float, default=10.0, help="seconds between packets")
    parser.add_argument(
        "--bad-every", type=int, default=0, metavar="N", help="make every N-th packet broken"
    )
    parser.add_argument(
        "--error-rate",
        type=float,
        default=0.03,
        help="chance per packet and sensor chip that it does not answer",
    )
    parser.add_argument(
        "--with-time",
        action="store_true",
        help="set measured_at, as a node with SNTP would (default: null)",
    )
    parser.add_argument(
        "--rounds", type=int, default=0, help="packets per node, then stop (0: run forever)"
    )
    parser.add_argument("--seed", type=int, help="random seed for repeatable values")
    return parser.parse_args()


if __name__ == "__main__":
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        print("stopped")
