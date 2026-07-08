"""
Home Assistant long-term statistics via WebSocket.

HA biedt geen REST-endpoint voor statistics; dit module gebruikt de
recorder/statistics_during_period WebSocket-API.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import pandas as pd
import websocket

from authconfig import HA_URL, HA_TOKEN


class HAStatisticsError(RuntimeError):
    """Fout bij ophalen van long-term statistics uit Home Assistant."""


def _ha_ws_url() -> str:
    parsed = urlparse(HA_URL.rstrip("/"))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    netloc = parsed.netloc or parsed.path
    return f"{scheme}://{netloc}/api/websocket"


def _connect_ha_ws(timeout: int = 30) -> websocket.WebSocket:
    ws = websocket.create_connection(_ha_ws_url(), timeout=timeout)
    try:
        hello = json.loads(ws.recv())
        if hello.get("type") != "auth_required":
            raise HAStatisticsError(
                f"Onverwacht WebSocket-antwoord van Home Assistant: {hello}"
            )
        ws.send(json.dumps({"type": "auth", "access_token": HA_TOKEN}))
        auth = json.loads(ws.recv())
        if auth.get("type") != "auth_ok":
            raise HAStatisticsError("Home Assistant WebSocket-authenticatie mislukt")
        return ws
    except Exception:
        ws.close()
        raise


def _ws_command(ws: websocket.WebSocket, payload: Dict[str, Any]) -> Any:
    msg_id = payload["id"]
    ws.send(json.dumps(payload))
    while True:
        raw = ws.recv()
        msg = json.loads(raw)
        if msg.get("type") != "result" or msg.get("id") != msg_id:
            continue
        if not msg.get("success"):
            error = msg.get("error", msg)
            raise HAStatisticsError(f"Home Assistant WebSocket-fout: {error}")
        return msg.get("result")


def _parse_stat_timestamp(value: Any) -> pd.Timestamp:
    if isinstance(value, (int, float)):
        return pd.to_datetime(value, unit="ms", utc=True)
    return pd.to_datetime(value, utc=True)


def fetch_statistics_change_series(
    entity_id: str,
    start_date: datetime,
    end_date: datetime,
    chunk_days: int = 90,
) -> pd.Series:
    """
    Haal uurlijkse energie op via de ``change``-statistiek van een HA-sensor.

    Returns:
        Series met uur-index (Europe/Amsterdam) en ruwe delta-waarden
        (nog niet omgerekend naar kWh).
    """
    start = pd.Timestamp(start_date)
    end = pd.Timestamp(end_date)
    parts: List[pd.Series] = []
    current_start = start

    ws = _connect_ha_ws()
    try:
        msg_id = 1
        while current_start < end:
            current_end = min(current_start + timedelta(days=chunk_days), end)
            result = _ws_command(ws, {
                "id": msg_id,
                "type": "recorder/statistics_during_period",
                "start_time": current_start.isoformat(),
                "end_time": current_end.isoformat(),
                "statistic_ids": [entity_id],
                "period": "hour",
                "types": ["change"],
            })
            msg_id += 1

            rows = result.get(entity_id) if isinstance(result, dict) else None
            if rows:
                timestamps = []
                values = []
                for row in rows:
                    change = row.get("change")
                    if change is None:
                        continue
                    timestamps.append(_parse_stat_timestamp(row["start"]))
                    values.append(float(change))
                if timestamps:
                    s = pd.Series(values, index=pd.DatetimeIndex(timestamps))
                    parts.append(s)

            current_start = current_end
    finally:
        ws.close()

    if not parts:
        return pd.Series(dtype=float)

    combined = pd.concat(parts)
    combined = combined[~combined.index.duplicated(keep="last")].sort_index()
    combined.index = (
        pd.DatetimeIndex(combined.index, tz="UTC")
        .tz_convert("Europe/Amsterdam")
    )
    return combined
