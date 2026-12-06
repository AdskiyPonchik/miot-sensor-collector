"""Packets shared by the tests."""

import copy
import json
from typing import Any

VALID_PACKET: dict[str, Any] = {
    "v": 1,
    "node_id": 18,
    "seq": 1042,
    "uptime_ms": 10420000,
    "measured_at": None,
    "experiment_id": None,
    "readings": [
        {"sensor": "bme680", "quantity": "temperature", "value": 21.53, "unit": "C"},
        {"sensor": "bme680", "quantity": "humidity", "value": 38.2, "unit": "%RH"},
        {"sensor": "bme680", "quantity": "pressure", "value": 1013.4, "unit": "hPa"},
        {"sensor": "bme680", "quantity": "gas_resistance", "value": 51230, "unit": "Ohm"},
        {"sensor": "sht3x", "quantity": "temperature", "value": 21.41, "unit": "C"},
    ],
    "errors": [{"sensor": "sht3x", "quantity": "humidity", "code": "no_response"}],
}


def packet(**changes: Any) -> dict[str, Any]:
    data = copy.deepcopy(VALID_PACKET)
    data.update(changes)
    return data


def body(**changes: Any) -> bytes:
    return json.dumps(packet(**changes)).encode()
