"""Small, read-only station monitor served on Pi loopback."""

from __future__ import annotations

import html
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from .config import Config


def format_riga_time(value: str | None) -> str:
    if not value:
        return "—"
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo is None:
            return "—"
        return instant.astimezone(ZoneInfo("Europe/Riga")).strftime("%d.%m.%Y %H:%M:%S")
    except ValueError:
        return "—"


def station_snapshot(config: Config, *, fetch=None) -> dict:
    if fetch is None:
        fetch = _fetch_json
    stations = fetch(config.server_url + "/api/stations")
    station = next((row for row in stations if row.get("id") == config.station_id), None)
    if station is None:
        raise ValueError("configured station was not found on the server")
    detectors = [row for row in fetch(config.server_url + "/api/detectors")
                 if row.get("station", {}).get("id") == config.station_id]
    ids = {row["id"] for row in detectors}
    latest = {}
    for row in fetch(config.server_url + "/api/measurements/latest"):
        detector_id = row.get("detector", {}).get("id")
        if detector_id in ids and detector_id not in latest:
            latest[detector_id] = row
    heartbeats = fetch(config.server_url + "/api/heartbeat/latest")
    heartbeat = next((row for row in heartbeats
                      if row.get("station", {}).get("id") == config.station_id), None)
    now = datetime.now(timezone.utc)
    hourly = {}
    for detector in detectors:
        detector_id = detector["id"]
        if detector_id in config.temperature_detector_ids:
            history = fetch(config.server_url + f"/api/measurements/detector/{detector_id}/500")
            hourly[detector_id] = temperature_average(history, now=now)
    return {"station": station, "detectors": detectors, "latest": latest,
            "heartbeat": heartbeat, "hourly": hourly,
            "temperature_detector_ids": config.temperature_detector_ids}


def monitor_snapshot(config: Config, *, fetch=None) -> dict:
    try:
        return station_snapshot(config, fetch=fetch)
    except (OSError, ValueError):
        return local_snapshot(config)


def local_snapshot(config: Config, *, now: datetime | None = None) -> dict:
    """Use measurements saved on Pi when the central API is unavailable."""
    now = now or datetime.now(timezone.utc)
    detectors = ([{"id": detector_id, "name": f"Детектор {detector_id}", "type": "Radiation"}
                  for detector_id in config.detector_ids] +
                 [{"id": detector_id, "name": f"DS18B20 {index + 1}", "type": "Temperature"}
                  for index, detector_id in enumerate(config.temperature_detector_ids)])
    configured = set(config.detector_ids) | set(config.temperature_detector_ids)
    latest = {}
    history = {detector_id: [] for detector_id in config.temperature_detector_ids}
    rows, queued = _local_measurements(config.outbox_path, since=now - timedelta(hours=1))
    last_seen = None
    for row in rows:
        detector_id = row.get("detectorId")
        if type(detector_id) is not int or detector_id not in configured:
            continue
        try:
            measured_at = datetime.fromisoformat(row["measuredAt"].replace("Z", "+00:00"))
        except (KeyError, AttributeError, ValueError):
            continue
        if measured_at.tzinfo is None or measured_at > now:
            continue
        if last_seen is None or measured_at > last_seen:
            last_seen = measured_at
        if detector_id in history:
            history[detector_id].append(row)
        if (detector_id not in latest and measured_at >= now - timedelta(minutes=5)
                and row.get("source") in {"SENSOR", "EMULATOR"}
                and row.get("unit") == ("°C" if detector_id in history else config.unit)):
            latest[detector_id] = {"value": row.get("value"), "unit": row["unit"],
                                   "source": row["source"], "createdAt": row["measuredAt"]}
    return {"station": {"name": "Raspberry Pi", "status": "ЛОКАЛЬНО",
                        "lastSeen": last_seen.isoformat() if last_seen else None},
            "detectors": detectors, "latest": latest, "heartbeat": None,
            "hourly": {detector_id: temperature_average(history[detector_id], now=now)
                       for detector_id in history},
            "temperature_detector_ids": config.temperature_detector_ids,
            "local_mode": True, "queued": queued}


def _local_measurements(path: Path, *, since: datetime) -> tuple[list[dict], int]:
    path = Path(path)
    if not path.is_file():
        return [], 0
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            queued = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            try:
                bodies = db.execute(
                    "SELECT body FROM recent_measurements WHERE created_at >= ? "
                    "ORDER BY created_at DESC", (since.timestamp(),)
                ).fetchall()
            except sqlite3.OperationalError as error:
                if "no such table" not in str(error):
                    raise
                bodies = db.execute(
                    "SELECT body FROM messages WHERE kind = 'measurement' AND created_at >= ? "
                    "ORDER BY id DESC", (since.timestamp(),)
                ).fetchall()
    except sqlite3.Error:
        return [], 0
    rows = []
    for (body,) in bodies:
        try:
            row = json.loads(body)
            if isinstance(row, dict):
                rows.append(row)
        except (TypeError, ValueError):
            continue
    return rows, queued


def temperature_average(rows: list[dict], *, now: datetime) -> Decimal | None:
    """Average physical readings measured during the preceding hour."""
    values = []
    for row in rows:
        if row.get("source") != "SENSOR" or row.get("unit") != "°C":
            continue
        try:
            measured_at = datetime.fromisoformat(row["measuredAt"].replace("Z", "+00:00"))
            value = Decimal(str(row["value"]))
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
            continue
        if (measured_at.tzinfo is not None and value.is_finite()
                and now - timedelta(hours=1) <= measured_at <= now):
            values.append(value)
    if not values:
        return None
    return (sum(values) / len(values)).quantize(Decimal("0.01"))


def _fetch_json(url: str) -> list[dict]:
    with urlopen(url, timeout=5) as response:
        if response.status != 200:
            raise ValueError("server returned an unexpected status")
        payload = response.read(1_000_001)
    if len(payload) > 1_000_000:
        raise ValueError("server response is too large")
    result = json.loads(payload)
    if not isinstance(result, list):
        raise ValueError("server returned invalid data")
    return result


def read_smoke_cache(path: Path, *, now: datetime | None = None) -> dict:
    """Read the last cloud poll without making a network request from the page."""
    now = now or datetime.now(timezone.utc)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        checked = datetime.fromisoformat(data["last_success"].replace("Z", "+00:00"))
        if checked.tzinfo is None or checked > now:
            raise ValueError("invalid timestamp")
        data["stale"] = now - checked > timedelta(minutes=10)
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return {"stale": True}


def render_page(snapshot: dict) -> bytes:
    station = snapshot["station"]
    heartbeat = snapshot["heartbeat"]
    escape = lambda value: html.escape(str(value if value is not None else "—"))
    rows = []
    for detector in snapshot["detectors"]:
        measurement = snapshot["latest"].get(detector["id"])
        value = (f'{measurement.get("value")} {measurement.get("unit", "")}'
                 if measurement else "—")
        timestamp = format_riga_time(measurement.get("createdAt")) if measurement else "—"
        source = ({"SENSOR": "Датчик", "EMULATOR": "Эмулятор"}.get(
            measurement.get("source"), "Не указан") if measurement else "—")
        hourly = snapshot.get("hourly", {}).get(detector["id"])
        hourly_text = f"{hourly} °C" if hourly is not None else "—"
        rows.append(f"<tr><td>{escape(detector.get('name'))}</td>"
                    f"<td>{escape(detector.get('type'))}</td>"
                    f"<td>{escape(value)}</td><td>{escape(source)}</td>"
                    f"<td>{escape(timestamp)}</td><td>{escape(hourly_text)}</td></tr>")
    physical = []
    for detector_id in snapshot.get("temperature_detector_ids", ()):
        measurement = snapshot["latest"].get(detector_id)
        if measurement and measurement.get("source") == "SENSOR" and measurement.get("unit") == "°C":
            try:
                temperature = Decimal(str(measurement["value"]))
                if temperature.is_finite():
                    physical.append(temperature)
            except (KeyError, ValueError, InvalidOperation):
                pass
    combined = ((sum(physical) / 2).quantize(Decimal("0.01"))
                if len(snapshot.get("temperature_detector_ids", ())) == 2 and len(physical) == 2 else None)
    combined_text = f"{combined} °C" if combined is not None else "— (нужны показания обоих датчиков)"
    local_mode = snapshot.get("local_mode", False)
    status = station.get("status", "UNKNOWN")
    status_class = "local" if local_mode else "online" if status == "ONLINE" else "offline"
    health = (f"CPU: {escape(heartbeat.get('cpuTemp'))} °C · "
              f"Disk: {escape(heartbeat.get('freeDiskGb'))} GB · "
              f"RAM: {escape(heartbeat.get('memoryPercent'))} %"
              if heartbeat else "Технические показатели недоступны")
    notice = ("<p class=\"notice\">Центральный сервер недоступен. Показаны локальные "
              "измерения Raspberry Pi; синхронизация возобновится после восстановления связи.</p>"
              if local_mode else "")
    seen_label = "Последнее локальное измерение" if local_mode else "Последняя связь"
    footer = (f"Локальная история Pi · В очереди отправки: {escape(snapshot.get('queued', 0))}. "
              "Страница обновляется каждые 10 секунд."
              if local_mode else "Данные центрального сервера. Страница обновляется каждые 10 секунд.")
    smoke = snapshot.get("smoke") or {"stale": True}
    smoke_ok = (not smoke.get("stale") and smoke.get("poll_error") is not True
                and smoke.get("online") is True)
    smoke_state = ({"normal": "Норма", "alarm": "Тревога"}.get(smoke.get("smoke"),
                   smoke.get("smoke") or "—") if smoke_ok else "Нет свежих данных")
    smoke_health = (f"Батарея: {escape(smoke.get('battery_percentage'))} % · "
                    f"Тревога вскрытия корпуса: {'Да' if smoke.get('temper_alarm') else 'Нет'}"
                    if smoke_ok and type(smoke.get("battery_percentage")) is int else "")
    smoke_note = ("Данные Tuya Cloud актуальны" if smoke_ok else
                  "Нет связи с Tuya Cloud или данные устарели; проверьте датчик в Smart Life")
    smoke_section = (f"<h2>Smoke Detector</h2><p>Дым: <strong>{escape(smoke_state)}</strong><br>"
                     f"{smoke_health}<br>Последний ответ (Рига): "
                     f"{escape(format_riga_time(smoke.get('last_success')))}</p>"
                     f"<small>{escape(smoke_note)}. Это отображение состояния, а не пожарная сигнализация.</small>")
    page = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="10"><title>Radiation Pi — {escape(station.get('name'))}</title>
<style>body{{font:16px system-ui,sans-serif;max-width:850px;margin:2rem auto;padding:0 1rem;background:#f5f7fa;color:#192536}}
main{{background:white;padding:1.5rem;border-radius:12px;box-shadow:0 2px 14px #0001}}
table{{width:100%;border-collapse:collapse}}td,th{{padding:.7rem;text-align:left;border-bottom:1px solid #ddd}}
.online{{color:#087a36}}.offline{{color:#b52121}}.local{{color:#986000}}
.notice{{background:#fff4d6;padding:.8rem;border-radius:8px}}.scroll{{overflow-x:auto}}small{{color:#52606d}}</style></head>
<body><main><h1>{escape(station.get('name'))}</h1>{notice}
<p>Статус: <strong class="{status_class}">{escape(status)}</strong><br>
{seen_label} (Рига): {escape(format_riga_time(station.get('lastSeen')))}</p>
<p>{health}</p><h2>Последние измерения</h2><div class="scroll"><table>
<thead><tr><th>Датчик</th><th>Тип</th><th>Значение</th><th>Источник</th><th>Время (Рига)</th><th>Ср.темп/1ч</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<p><strong>Средняя температура по двум датчикам:</strong> {escape(combined_text)}</p>
<small>Средние значения рассчитаны только по показаниям с меткой «Датчик».</small><br>
{smoke_section}<br>
<small>{footer}</small>
</main></body></html>"""
    return page.encode("utf-8")


def serve(config: Config, *, port: int = 8765) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            try:
                snapshot = monitor_snapshot(config)
                cache_path = Path(__file__).resolve().parents[2] / "data" / "smoke-status.json"
                snapshot["smoke"] = read_smoke_cache(cache_path)
                body = render_page(snapshot)
                status = 200
            except (OSError, ValueError, json.JSONDecodeError):
                body = b"The monitoring server is temporarily unavailable."
                status = 503
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8" if status == 200 else "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Pi monitor: http://127.0.0.1:{port}/", flush=True)
        server.serve_forever()
