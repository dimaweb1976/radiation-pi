"""Pi station monitor and authenticated controls served on loopback."""

from __future__ import annotations

import html
import json
import base64
import hmac
import secrets
import sqlite3
import subprocess
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from .config import Config
from .thermostat import Thermostat


REBOOT_HELPER = "/usr/local/sbin/radiation-pi-reboot"


def reboot_helper_available() -> bool:
    """The web process must never prompt for a system password."""
    if not Path(REBOOT_HELPER).is_file():
        return False
    try:
        result = subprocess.run(["sudo", "-n", "-l", REBOOT_HELPER],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=3, check=False)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def prepare_reboot(thermostat: Thermostat) -> None:
    """Stop automation and require confirmed OFF before restarting the Pi."""
    thermostat.set_enabled(False)
    state = thermostat.status()
    if state["relay_on"] is not False:
        raise RuntimeError("розетка не подтвердила OFF; перезагрузка отменена")


def control_start_error(message: str, *, relay_on: bool | None) -> bytes:
    """Explain a rejected start without exposing untrusted text as HTML."""
    socket_note = ("Розетка включена вручную; Pi не управляет ей и верхний порог не действует."
                   if relay_on is True else "Розетка выключена." if relay_on is False else
                   "Состояние розетки неизвестно; проверьте её в Smart Life.")
    return ("<!doctype html><html lang=ru><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>Слежение не включено</title>"
            "<style>body{font:18px system-ui;max-width:620px;margin:2rem auto;padding:1rem}</style>"
            "<h1>Слежение не включено</h1>"
            f"<p>{html.escape(message)}</p>"
            "<p>Проверьте оба DS18B20 и заданные пороги.</p>"
            f"<p>{socket_note}</p>"
            "<p><a href=/control>Вернуться к управлению</a></p></html>").encode("utf-8")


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


def active_network_channel(route_table: str | None = None) -> str:
    """Report the interface carrying the lowest-metric IPv4 default route."""
    if route_table is None:
        try:
            route_table = Path("/proc/net/route").read_text(encoding="ascii")
        except OSError:
            return "Неизвестно"
    routes = []
    for line in route_table.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8 or fields[1] != "00000000" or fields[7] != "00000000":
            continue
        try:
            if int(fields[3], 16) & 1:
                routes.append((int(fields[6]), fields[0]))
        except ValueError:
            continue
    if not routes:
        return "Нет сети"
    interface = min(routes)[1]
    return {"eth0": "Ethernet", "wlan0": "Wi-Fi"}.get(interface, interface)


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
    thermostat = snapshot.get("thermostat") or {}
    thermostat_status = ("Ручное управление" if thermostat.get("manual_override") else
                         "Включено" if thermostat.get("enabled") else "Выключено")
    relay_status = {True: "Включено", False: "Выключено"}.get(thermostat.get("relay_on"), "Неизвестно")
    on_below = escape(thermostat.get("on_below", "16"))
    off_at = escape(thermostat.get("off_at", "18"))
    thermostat_rule = ("Ручной режим: Pi не применяет температурные пороги к розетке."
                       if thermostat.get("manual_override") else
                       f"Включение при средней &lt; {on_below} °C; выключение при ≥ {off_at} °C. "
                       "Только два свежих показания с меткой «Датчик».")
    thermostat_section = (f"<h2>Слежение за температурой</h2>"
                          f"<p>Режим: {thermostat_status} · Реле: {relay_status}</p>"
                          f"<p>{thermostat_rule}</p>"
                          f"<p><a class=\"control-button\" href=\"/control\">Управление слежением</a></p>"
                          f"<small>{escape(thermostat.get('error') or '')} "
                          f"{escape(thermostat.get('socket_error') or '')} "
                          f"{escape(thermostat.get('log_error') or '')}</small>")
    page = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="10"><title>Radiation Pi — {escape(station.get('name'))}</title>
<style>body{{font:16px system-ui,sans-serif;max-width:850px;margin:2rem auto;padding:0 1rem;background:#f5f7fa;color:#192536}}
main{{background:white;padding:1.5rem;border-radius:12px;box-shadow:0 2px 14px #0001}}
table{{width:100%;border-collapse:collapse}}td,th{{padding:.7rem;text-align:left;border-bottom:1px solid #ddd}}
.online{{color:#087a36}}.offline{{color:#b52121}}.local{{color:#986000}}
.notice{{background:#fff4d6;padding:.8rem;border-radius:8px}}.scroll{{overflow-x:auto}}small{{color:#52606d}}
.control-button{{display:inline-block;background:#1765a8;color:white;padding:.7rem 1rem;border-radius:6px;text-decoration:none}}</style></head>
<body><main><h1>{escape(station.get('name'))}</h1>{notice}
<p>Статус: <strong class="{status_class}">{escape(status)}</strong> · Канал: {escape(snapshot.get('network_channel', 'Неизвестно'))}<br>
{seen_label} (Рига): {escape(format_riga_time(station.get('lastSeen')))}</p>
<p>{health}</p><h2>Последние измерения</h2><div class="scroll"><table>
<thead><tr><th>Датчик</th><th>Тип</th><th>Значение</th><th>Источник</th><th>Время (Рига)</th><th>Ср.темп/1ч</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<p><strong>Средняя температура по двум датчикам:</strong> {escape(combined_text)}</p>
<small>Средние значения рассчитаны только по показаниям с меткой «Датчик».</small><br>
{smoke_section}<br>
{thermostat_section}<br>
<small>{footer}</small>
</main></body></html>"""
    return page.encode("utf-8")


def serve(config: Config, *, port: int = 8765) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")

    root = Path(__file__).resolve().parents[2]
    thermostat = Thermostat(config.outbox_path, config.temperature_detector_ids, root)
    thermostat.run()
    csrf_token = secrets.token_urlsafe(24)
    auth_file = root / "data" / "thermostat.auth"
    reboot_pending = threading.Event()

    def request_system_reboot() -> None:
        try:
            result = subprocess.run(["sudo", "-n", REBOOT_HELPER],
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=10, check=False)
            if result.returncode == 0:
                return
            error = "reboot helper exited without restarting Pi"
        except (OSError, subprocess.TimeoutExpired):
            error = "reboot helper failed to start"
        log_path = root / "data" / "pi-postgres" / "reboot.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as log:
                log.write(error + "\n")
        except OSError:
            pass
        reboot_pending.clear()

    class Handler(BaseHTTPRequestHandler):
        def authorized(self):
            try:
                import os
                if os.stat(auth_file).st_mode & 0o077:
                    return False
                password = auth_file.read_text(encoding="utf-8").strip()
                supplied = self.headers.get("Authorization", "")
                if not supplied.startswith("Basic "):
                    return False
                decoded = base64.b64decode(supplied[6:], validate=True).decode("utf-8")
                return hmac.compare_digest(decoded, "admin:" + password)
            except (OSError, ValueError, UnicodeError):
                return False

        def send_body(self, body: bytes, status=200):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def require_auth(self):
            if self.authorized():
                return True
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Pi temperature control"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        def do_GET(self):
            if self.path == "/control":
                if not self.require_auth():
                    return
                thermostat.observe_socket()
                state = thermostat.status()
                action = ("Выключить слежение" if state["enabled"] else
                          "Передать управление Pi" if state["manual_override"] else
                          "Включить слежение и нагрев")
                mode = ("Ручное управление" if state["manual_override"] else
                        "Включено" if state["enabled"] else "Выключено")
                relay = {True: "Включено", False: "Выключено"}.get(state["relay_on"], "Неизвестно")
                phase = ("Pi не переключает розетку; верхний порог не действует"
                         if state["manual_override"] else
                         "Слежение выключено" if not state["enabled"]
                         else "Нагрев идёт до верхнего порога" if state["relay_on"] is True
                         else "Ожидание нижнего порога")
                on_below = html.escape(state["on_below"])
                off_at = html.escape(state["off_at"])
                reboot_ready = reboot_helper_available()
                reboot_button = ("<form method=post action=/control>"
                                 f"<input type=hidden name=csrf value='{csrf_token}'>"
                                 "<input type=hidden name=action value=reboot>"
                                 "<label><input type=checkbox name=confirm value=yes required>"
                                 "Подтверждаю перезагрузку Pi</label>"
                                 "<button type=submit>Перезагрузить Pi</button></form>"
                                 if reboot_ready else
                                 "<p>Кнопка пока недоступна: выполните в SSH "
                                 "<code>sudo sh scripts/install-reboot-helper.sh</code>.</p>")
                body = ("<!doctype html><html lang=ru><meta charset=utf-8>"
                        "<meta name=viewport content='width=device-width,initial-scale=1'>"
                        "<meta http-equiv=refresh content=20>"
                        "<title>Управление температурой</title>"
                        "<style>body{font:18px system-ui;max-width:620px;margin:2rem auto;padding:1rem}"
                        "button,input{font-size:1.1rem;padding:.5rem}label{display:block;margin:.7rem 0}"
                        "input[type=number]{width:7rem}</style>"
                        f"<h1>Слежение за температурой</h1><p>Режим: {mode} · Реле: {relay}</p>"
                        f"<p>Цикл: {phase}</p>"
                        f"<p>Средняя: {html.escape(state['mean'] or '—')} °C</p>"
                        f"<p>{html.escape(state['error'])}</p>"
                        f"<p>{html.escape(state['socket_error'])}</p>"
                        f"<p>Включить при средней &lt; {on_below} °C, выключить при ≥ {off_at} °C. "
                        "При ручном включении режима нагрев начинается сразу, если средняя ниже верхнего порога. "
                        "После достижения верхнего порога новый цикл начнётся только ниже нижнего. "
                        "Потеря любого датчика останавливает режим. "
                        "Розетка отключается своим таймером не позднее 120 секунд после остановки Pi.</p>"
                        f"<form method=post action=/control><input type=hidden name=csrf value='{csrf_token}'>"
                        "<input type=hidden name=action value=set_enabled>"
                        f"<input type=hidden name=enabled value='{0 if state['enabled'] else 1}'>"
                        f"<button type=submit>{action}</button></form>"
                        "<h2>Пороги срабатывания</h2>"
                        f"<form method=post action=/control><input type=hidden name=csrf value='{csrf_token}'>"
                        "<input type=hidden name=action value=save_thresholds>"
                        f"<label>Включить ниже <input type=number name=on_below min=5 max=30 step=0.1 required value='{on_below}'> °C</label>"
                        f"<label>Выключить от <input type=number name=off_at min=5 max=30 step=0.1 required value='{off_at}'> °C</label>"
                        "<p>Допустимо 5–30 °C с шагом 0,1 °C; разница не меньше 1 °C.</p>"
                        "<button type=submit>Сохранить пороги</button></form>"
                        "<h2>Перезагрузка Pi</h2>"
                        "<p>Слежение остановится, розетка должна подтвердить OFF. "
                        "Перезагрузка ОС не снимает питание с датчиков DS18B20.</p>"
                        f"{reboot_button}"
                        "<p><a href=/ >Назад к монитору</a></p>"
                        "</html>").encode("utf-8")
                self.send_body(body)
                return
            if self.path != "/":
                self.send_error(404)
                return
            try:
                snapshot = monitor_snapshot(config)
                cache_path = Path(__file__).resolve().parents[2] / "data" / "smoke-status.json"
                snapshot["smoke"] = read_smoke_cache(cache_path)
                snapshot["thermostat"] = thermostat.status()
                snapshot["network_channel"] = active_network_channel()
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

        def do_POST(self):
            if self.path != "/control":
                self.send_error(404)
                return
            if not self.require_auth():
                return
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin", "")
            allowed = {"https://" + host}
            if host in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                allowed.add("http://" + host)
            if origin not in allowed:
                self.send_error(403, "invalid origin")
                return
            try:
                reboot_requested = False
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 200:
                    raise ValueError
                form = parse_qs(self.rfile.read(size).decode("ascii"), strict_parsing=True)
                if form.get("csrf") != [csrf_token]:
                    raise ValueError
                if form.get("action") == ["set_enabled"] and set(form) == {"csrf", "action", "enabled"}:
                    if form.get("enabled") not in (["0"], ["1"]):
                        raise ValueError
                    try:
                        thermostat.set_enabled(form["enabled"] == ["1"])
                    except ValueError as error:
                        thermostat.observe_socket()
                        state = thermostat.status()
                        self.send_body(control_start_error(str(error), relay_on=state["relay_on"]), status=503)
                        return
                elif (form.get("action") == ["resume_tracking"]
                      and set(form) == {"csrf", "action", "expected_relay"}
                      and host in {f"127.0.0.1:{port}", f"localhost:{port}"}):
                    if form.get("expected_relay") not in (["0"], ["1"]):
                        raise ValueError
                    thermostat.resume_tracking(form["expected_relay"] == ["1"])
                elif form.get("action") == ["save_thresholds"] and set(form) == {"csrf", "action", "on_below", "off_at"}:
                    if len(form["on_below"]) != 1 or len(form["off_at"]) != 1:
                        raise ValueError
                    thermostat.set_thresholds(form["on_below"][0], form["off_at"][0])
                elif form.get("action") == ["reboot"] and set(form) == {"csrf", "action", "confirm"}:
                    if form.get("confirm") != ["yes"]:
                        raise ValueError
                    if reboot_pending.is_set():
                        self.send_error(409, "reboot is already scheduled")
                        return
                    if not reboot_helper_available():
                        self.send_error(503, "reboot helper is not installed")
                        return
                    prepare_reboot(thermostat)
                    reboot_requested = True
                else:
                    raise ValueError
            except (ValueError, UnicodeError):
                self.send_error(400, "invalid request, sensor data, or threshold values")
                return
            except OSError:
                self.send_error(503, "could not save threshold values")
                return
            except RuntimeError:
                self.send_error(503, "socket did not confirm OFF; reboot cancelled")
                return
            if reboot_requested:
                reboot_pending.set()
                self.send_body(("<!doctype html><html lang=ru><meta charset=utf-8>"
                                "<h1>Pi перезагружается</h1>"
                                "<p>Розетка выключена. Подождите около минуты и откройте монитор снова.</p>"
                                "</html>").encode("utf-8"))
                timer = threading.Timer(2, request_system_reboot)
                timer.daemon = True
                timer.start()
                return
            self.send_response(303)
            self.send_header("Location", "/control")
            self.send_header("Content-Length", "0")
            self.end_headers()

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Pi monitor: http://127.0.0.1:{port}/", flush=True)
        server.serve_forever()
