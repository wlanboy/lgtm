"""Schickt Test-Logs an alle Eingänge der Logstash-Pipeline.

Das Skript spricht die Protokolle der echten Sender, damit die Events denselben Weg nehmen wie im Betrieb:

- beats    Port 5044   Lumberjack v2 wie Filebeat, mit Felder-Layout von Filebeat (ECS)
- logback  Port 5000   JSON-Zeilen über TCP wie der LogstashTcpSocketAppender
- fluentd  Port 24224  Forward-Protokoll (MessagePack) wie Fluentd/Fluent Bit mit time_as_integer

Danach zeigt `uv run scripts/logstash_pipelines.py`, welche Eingänge Daten bekommen haben.

Aufruf:
    uv run scripts/testdata.py                          # je 50 Events an alle drei Eingänge
    uv run scripts/testdata.py --count 200 --only beats,fluentd
    uv run scripts/testdata.py --duration 120 --rate 5  # 2 Minuten lang 5 Events/s pro Eingang
    uv run scripts/testdata.py --host logstash.example.org
"""

# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "msgpack",
# ]
# ///

import argparse
import json
import random
import secrets
import socket
import struct
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime

import msgpack

SERVICES = {
    "order-service": ("de.demo.order.OrderController", "de.demo.order.OrderRepository"),
    "payment-service": ("de.demo.payment.PaymentClient", "de.demo.payment.FraudCheck"),
    "inventory-service": ("de.demo.inventory.StockService", "de.demo.inventory.Reservation"),
}
HOSTS = ("app-host-1", "app-host-2", "worker-1")
LEVELS = ("DEBUG", "INFO", "INFO", "INFO", "INFO", "WARN", "ERROR")
MESSAGES = {
    "DEBUG": ("Cache-Treffer für Schlüssel {id}", "SQL in {ms} ms ausgeführt"),
    "INFO": ("Bestellung {id} angelegt", "Zahlung {id} bestätigt", "Lagerbestand für Artikel {id} reserviert"),
    "WARN": ("Antwortzeit {ms} ms über Schwellwert", "Wiederholungsversuch 2 für Auftrag {id}"),
    "ERROR": ("Zahlung {id} abgelehnt: Timeout beim Provider", "Artikel {id} nicht auf Lager"),
}


def fake_log() -> dict[str, str]:
    """Erzeugt die gemeinsamen Inhalte eines Log-Events, unabhängig vom Protokoll."""
    service = random.choice(list(SERVICES))
    level = random.choice(LEVELS)
    text = random.choice(MESSAGES[level]).format(id=random.randint(1000, 9999), ms=random.randint(5, 3000))
    return {
        "service": service,
        "host": random.choice(HOSTS),
        "level": level,
        "logger": random.choice(SERVICES[service]),
        "thread": f"http-nio-8080-exec-{random.randint(1, 10)}",
        "message": text,
        "trace_id": secrets.token_hex(16),
        "span_id": secrets.token_hex(8),
        "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }


# --- Logback: ein JSON-Objekt pro Zeile, Felder wie LogstashEncoder ---


def logback_event(log: dict[str, str]) -> dict[str, object]:
    return {
        "@timestamp": log["timestamp"],
        "@version": "1",
        "message": log["message"],
        "logger_name": log["logger"],
        "thread_name": log["thread"],
        "level": log["level"],
        "level_value": {"DEBUG": 10000, "INFO": 20000, "WARN": 30000, "ERROR": 40000}[log["level"]],
        "HOSTNAME": log["host"],
        "service_name": log["service"],
        "trace_id": log["trace_id"],
        "span_id": log["span_id"],
    }


def send_logback(host: str, port: int, logs: list[dict[str, str]]) -> None:
    payload = "".join(json.dumps(logback_event(log)) + "\n" for log in logs).encode()
    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(payload)


# --- Filebeat: Lumberjack v2 mit JSON-Frames ---


def beats_event(log: dict[str, str]) -> dict[str, object]:
    path = f"/var/log/{log['service']}/app.log"
    line = f"{log['timestamp']} {log['level']:<5} [{log['thread']}] {log['logger']} - {log['message']}"
    return {
        "@timestamp": log["timestamp"],
        "@metadata": {"beat": "filebeat", "type": "_doc", "version": "9.5.5"},
        "message": line,
        "host": {"name": log["host"]},
        "log": {"file": {"path": path}, "offset": random.randint(0, 10**6)},
        "input": {"type": "filestream"},
        "agent": {"type": "filebeat", "version": "9.5.5", "name": log["host"]},
        "ecs": {"version": "8.0.0"},
        "fields": {"service_name": log["service"]},
    }


def send_beats(host: str, port: int, logs: list[dict[str, str]]) -> None:
    """Schickt die Events als ein Lumberjack-Window und wartet auf das ACK der letzten Sequenznummer.

    Frames: Window '2W' + Anzahl, Daten '2J' + Sequenz + Länge + JSON. Logstash antwortet mit '2A' + Sequenz.
    Zwischendurch kann ein ACK mit kleinerer Sequenz als Keepalive kommen, deshalb die Schleife.
    """
    frames = [struct.pack(">ccI", b"2", b"W", len(logs))]
    for seq, log in enumerate(logs, start=1):
        data = json.dumps(beats_event(log)).encode()
        frames.append(struct.pack(">ccII", b"2", b"J", seq, len(data)) + data)

    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(b"".join(frames))
        acked = 0
        while acked < len(logs):
            frame = recv_exact(sock, 6)
            version, kind, acked = struct.unpack(">ccI", frame)
            if (version, kind) != (b"2", b"A"):
                raise ConnectionError(f"unerwarteter Frame vom Beats-Eingang: {frame!r}")


def recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = b""
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError("Beats-Eingang hat die Verbindung vor dem ACK geschlossen")
        buf += chunk
    return buf


# --- Fluentd: Forward-Protokoll im Forward-Mode [tag, [[time, record], ...]] ---


def fluent_record(log: dict[str, str]) -> dict[str, str]:
    return {
        "log": log["message"],
        "service_name": log["service"],
        "level": log["level"].lower(),
        "trace_id": log["trace_id"],
        "span_id": log["span_id"],
        "container_name": f"/{log['service']}-1",
        "source": "stdout",
    }


def send_fluentd(host: str, port: int, logs: list[dict[str, str]]) -> None:
    by_tag: dict[str, list[list[object]]] = {}
    now = int(time.time())  # ganze Sekunden, entspricht time_as_integer
    for log in logs:
        by_tag.setdefault(f"docker.{log['service']}", []).append([now, fluent_record(log)])
    with socket.create_connection((host, port), timeout=10) as sock:
        for tag, entries in by_tag.items():
            sock.sendall(msgpack.packb([tag, entries]))


# --- Ablauf ---

SENDERS: dict[str, tuple[Callable[[str, int, list[dict[str, str]]], None], int]] = {
    "beats": (send_beats, 5044),
    "logback": (send_logback, 5000),
    "fluentd": (send_fluentd, 24224),
}


def batches(count: int, duration: float, rate: float) -> Iterator[int]:
    """Liefert Batch-Größen: einmal `count`, oder im Dauerbetrieb jede Sekunde `rate` Events."""
    if duration <= 0:
        yield count
        return
    end = time.monotonic() + duration
    carry = 0.0
    while time.monotonic() < end:
        carry += rate
        size, carry = int(carry), carry - int(carry)
        if size:
            yield size
        time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Test-Logs an die Logstash-Eingänge schicken")
    parser.add_argument("--host", default="localhost", help="Logstash-Host (Default: localhost)")
    parser.add_argument("--only", default=",".join(SENDERS), help="Eingänge, kommagetrennt (Default: alle)")
    parser.add_argument("--count", type=int, default=50, help="Events pro Eingang bei einmaligem Lauf")
    parser.add_argument("--duration", type=float, default=0, help="Sekunden Dauerbetrieb statt einmaligem Lauf")
    parser.add_argument("--rate", type=float, default=2, help="Events pro Sekunde und Eingang im Dauerbetrieb")
    for name, (_, port) in SENDERS.items():
        parser.add_argument(f"--{name}-port", type=int, default=port, help=f"Port für {name} (Default: {port})")
    args = parser.parse_args()

    selected = [name.strip() for name in args.only.split(",") if name.strip()]
    unknown = [name for name in selected if name not in SENDERS]
    if unknown:
        parser.error(f"unbekannte Eingänge: {', '.join(unknown)}, erlaubt sind {', '.join(SENDERS)}")

    sent = dict.fromkeys(selected, 0)
    failed: set[str] = set()
    try:
        for size in batches(args.count, args.duration, args.rate):
            for name in selected:
                if name in failed:
                    continue
                send, _ = SENDERS[name]
                port = getattr(args, f"{name}_port")
                try:
                    send(args.host, port, [fake_log() for _ in range(size)])
                    sent[name] += size
                except OSError as exc:
                    print(f"{name}: {args.host}:{port} nicht erreichbar oder Fehler: {exc}", file=sys.stderr)
                    failed.add(name)
            if len(failed) == len(selected):
                break
    except KeyboardInterrupt:
        pass

    for name in selected:
        state = "Fehler" if name in failed else "ok"
        print(f"{name:<8} {sent[name]:>6} Events  {state}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
