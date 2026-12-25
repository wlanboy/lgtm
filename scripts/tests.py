"""Prüft den LGTM-Stack von der Konfiguration bis zur Verknüpfung der Signale in Grafana.

Drei Stufen:

1. Statisch: Die Konfigurationsdateien prüfen die Werkzeuge der Images selbst
   (promtool, amtool, loki -verify-config, alloy fmt, docker compose config).
2. Erreichbarkeit: Ready-Endpunkte, Scrape-Targets, Auswertung der Alert-Regeln
   in Prometheus und Loki, Datenquellen und Dashboards in Grafana.
3. Datenfluss: Das Skript schickt Traces, Metriken und Logs per OTLP an Alloy und
   Test-Logs an alle Logstash-Eingänge und sucht sie in Tempo, Prometheus und Loki.
   Dazu kommen die Pipelines, die Alloy selbst sammelt (Journal, Docker-Logs,
   Host- und Container-Metriken, Profile).

Aufruf:
    uv run scripts/tests.py                     # laufenden Stack auf den Standard-Ports prüfen
    uv run scripts/tests.py --port-offset 20000 # Stack, dessen Host-Ports um 20000 verschoben sind
    uv run scripts/tests.py --isolated          # eigenen Test-Stack starten, prüfen, wieder löschen
    uv run scripts/tests.py --isolated --keep   # Test-Stack nach der Prüfung laufen lassen
    uv run scripts/tests.py --only static       # nur die statischen Prüfungen

--isolated startet das Compose-Projekt "lgtm-test" mit allen Host-Ports auf 127.0.0.1
und um --port-offset (Default dort 20000) verschoben. Danach löscht es Container und
Volumes des Test-Projekts. Der eigentliche Stack bleibt unberührt.

Exit-Code 0, wenn keine Prüfung fehlschlägt (Warnungen zählen nicht), sonst 1.
"""

# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "httpx2",
# ]
# ///

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

REPO = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO / "docker-compose.yaml"
TEST_PROJECT = "lgtm-test"

# Standard-Host-Ports aus docker-compose.yaml
PORTS = {
    "grafana": 3000,
    "loki": 3100,
    "tempo": 3200,
    "prometheus": 9090,
    "alertmanager": 9093,
    "pyroscope": 4040,
    "alloy": 12345,
    "otlp_http": 4318,
    "logstash": 9600,
    "beats": 5044,
    "logback": 5000,
    "fluentd": 24224,
}

OK, WARN, FAIL = "ok", "warn", "FEHLER"


@dataclass
class Result:
    group: str
    name: str
    status: str
    detail: str = ""


@dataclass
class Runner:
    ports: dict[str, int]
    host: str = "localhost"
    timeout: float = 120.0
    results: list[Result] = field(default_factory=list)
    client: httpx2.Client = field(default_factory=lambda: httpx2.Client(timeout=10.0))

    def url(self, service: str, path: str = "") -> str:
        return f"http://{self.host}:{self.ports[service]}{path}"

    def record(self, group: str, name: str, status: str, detail: str = "") -> None:
        self.results.append(Result(group, name, status, detail))
        mark = {OK: "✓", WARN: "!", FAIL: "✗"}[status]
        print(f"  {mark} {name}" + (f"  ({detail})" if detail else ""), flush=True)

    def check(
        self, group: str, name: str, fn: Callable[[], str | None], *, wait: bool = False, warn_only: bool = False
    ) -> None:
        """Führt fn aus. fn wirft AssertionError bei Fehlschlag und liefert optional ein Detail.

        Mit wait=True wiederholt der Runner fn bis zum Timeout, weil Daten erst nach
        Batch-, Flush- und Scrape-Intervallen ankommen.
        """
        deadline = time.monotonic() + (self.timeout if wait else 0)
        while True:
            try:
                detail = fn() or ""
                self.record(group, name, OK, detail)
                return
            except (AssertionError, httpx2.HTTPError, KeyError, IndexError, ValueError) as exc:
                if time.monotonic() >= deadline:
                    self.record(group, name, WARN if warn_only else FAIL, str(exc) or type(exc).__name__)
                    return
                time.sleep(3)

    # --- Abfragen ---------------------------------------------------------------

    def get_json(self, service: str, path: str, **params) -> dict:
        resp = self.client.get(self.url(service, path), params=params or None)
        resp.raise_for_status()
        return resp.json()

    def promql(self, query: str) -> list[dict]:
        data = self.get_json("prometheus", "/api/v1/query", query=query)
        assert data["status"] == "success", data.get("error")
        return data["data"]["result"]

    def logql(self, query: str, minutes: int = 60, limit: int = 100) -> list[dict]:
        now = time.time_ns()
        data = self.get_json(
            "loki", "/loki/api/v1/query_range", query=query, limit=limit, start=now - minutes * 60 * 10**9, end=now
        )
        return data["data"]["result"]


# --- Stufe 1: statisch ------------------------------------------------------------


def compose_images() -> dict[str, str]:
    out = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return {name: svc["image"] for name, svc in json.loads(out)["services"].items()}


def docker_run(image: str, args: list[str], mounts: list[tuple[Path, str]], entrypoint: str | None = None):
    cmd = ["docker", "run", "--rm"]
    if entrypoint:
        cmd += ["--entrypoint", entrypoint]
    for src, dst in mounts:
        cmd += ["-v", f"{src}:{dst}:ro"]
    return subprocess.run(cmd + [image, *args], check=False, capture_output=True, text=True)


def static_checks(r: Runner) -> None:
    group = "statisch"
    print("\nStatische Prüfungen")

    def compose_config() -> None:
        res = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "-q"], check=False, capture_output=True, text=True
        )
        assert res.returncode == 0, res.stderr.strip()

    r.check(group, "docker compose config", compose_config)
    try:
        images = compose_images()
    except subprocess.CalledProcessError as exc:
        r.record(group, "Images aus docker-compose.yaml", FAIL, exc.stderr.strip())
        return

    def tool(
        image: str,
        args: list[str],
        mounts: list[tuple[Path, str]],
        entrypoint: str | None = None,
        expect: str | None = None,
    ) -> Callable[[], None]:
        def run() -> None:
            res = docker_run(image, args, mounts, entrypoint)
            output = (res.stdout + res.stderr).strip()
            assert res.returncode == 0, output.splitlines()[-1] if output else f"Exit {res.returncode}"
            if expect:
                assert expect in output, output.splitlines()[-1] if output else "keine Ausgabe"

        return run

    shared, config = REPO / "shared", REPO / "config"
    prom_mounts = [
        (shared / "prometheus.yaml", "/etc/prometheus/prometheus.yaml"),
        (shared / "prometheus-rules.yaml", "/etc/prometheus/rules.yaml"),
    ]
    r.check(
        group,
        "promtool check config (inkl. Regeln)",
        tool(images["prometheus"], ["check", "config", "/etc/prometheus/prometheus.yaml"], prom_mounts, "promtool"),
    )
    r.check(
        group,
        "amtool check-config",
        tool(
            images["alertmanager"], ["check-config", "/a.yaml"], [(config / "alertmanager.yaml", "/a.yaml")], "amtool"
        ),
    )
    r.check(
        group,
        "loki -verify-config",
        tool(
            images["loki"],
            ["-config.file=/etc/loki/config.yaml", "-verify-config"],
            [(config / "loki-config.yaml", "/etc/loki/config.yaml"), (config / "loki-rules", "/etc/loki/rules/fake")],
            expect="config is valid",
        ),
    )
    r.check(group, "alloy fmt", tool(images["alloy"], ["fmt", "/c.alloy"], [(shared / "config.alloy", "/c.alloy")]))

    def dashboards_json() -> str:
        files = sorted((shared / "dashboards").glob("*.json"))
        uids = [json.loads(f.read_text())["uid"] for f in files]
        assert len(uids) == len(set(uids)), f"doppelte UIDs: {uids}"
        return f"{len(files)} Dateien"

    r.check(group, "Dashboard-JSON lesbar, UIDs eindeutig", dashboards_json)


# --- Stufe 2: Erreichbarkeit --------------------------------------------------------


def availability_checks(r: Runner) -> None:
    group = "erreichbar"
    print("\nErreichbarkeit")
    ready = {
        "grafana": "/api/health",
        "loki": "/ready",
        "tempo": "/ready",
        "prometheus": "/-/ready",
        "alertmanager": "/-/ready",
        "pyroscope": "/ready",
        "alloy": "/-/ready",
        "logstash": "/",
    }
    for service, path in ready.items():

        def probe(service=service, path=path) -> None:
            r.client.get(r.url(service, path)).raise_for_status()

        r.check(group, f"{service} bereit", probe, wait=True)

    def targets_up() -> str:
        result = r.promql("up")
        down = [x["metric"]["job"] for x in result if x["value"][1] != "1"]
        assert result, "keine Targets"
        assert not down, f"down: {', '.join(down)}"
        return f"{len(result)} Targets"

    r.check(group, "Prometheus: alle Targets up", targets_up, wait=True)

    def rules_ok(service: str, path: str) -> Callable[[], str]:
        def run() -> str:
            groups = r.get_json(service, path)["data"]["groups"]
            rules = [rule for g in groups for rule in g["rules"]]
            assert rules, "keine Regeln geladen"
            bad = [
                f"{x['name']}: {x.get('health')} {x.get('lastError', '')}".strip()
                for x in rules
                if x.get("health") != "ok"
            ]
            assert not bad, "; ".join(bad)
            return f"{len(rules)} Regeln"

        return run

    r.check(group, "Prometheus: Alert-Regeln ausgewertet", rules_ok("prometheus", "/api/v1/rules"), wait=True)
    r.check(group, "Loki: Alert-Regeln ausgewertet", rules_ok("loki", "/prometheus/api/v1/rules"), wait=True)

    for uid in ("prometheus", "tempo", "loki", "pyroscope"):

        def ds_health(uid=uid) -> None:
            data = r.get_json("grafana", f"/api/datasources/uid/{uid}/health")
            assert data.get("status") == "OK", data.get("message")

        r.check(group, f"Grafana-Datenquelle {uid}", ds_health, wait=True)

    def alertmanager_ds() -> None:
        # Die Alertmanager-Datenquelle hat keinen Health-Endpunkt, der Proxy zeigt die Verbindung.
        status = r.get_json("grafana", "/api/datasources/proxy/uid/alertmanager/api/v2/status")
        assert status["cluster"]["status"] == "ready", status["cluster"]

    r.check(group, "Grafana-Datenquelle alertmanager", alertmanager_ds, wait=True)

    def tempo_links() -> None:
        ds = r.get_json("grafana", "/api/datasources/uid/tempo")["jsonData"]
        for key in ("tracesToLogsV2", "tracesToMetrics", "tracesToProfiles", "serviceMap"):
            assert key in ds, f"{key} fehlt"
        # Provisioning ersetzt $NAME durch Umgebungsvariablen, $__tags muss die Ersetzung überleben.
        queries = [q["query"] for q in ds["tracesToMetrics"]["queries"]]
        assert all("$__tags" in q for q in queries), f"$__tags verloren: {queries}"
        loki = r.get_json("grafana", "/api/datasources/uid/loki")["jsonData"]
        urls = [f["url"] for f in loki["derivedFields"]]
        assert all(u == "${__value.raw}" for u in urls), f"derivedFields-URL: {urls}"

    r.check(group, "Grafana: Verknüpfungen Trace ↔ Logs/Metriken/Profile", tempo_links)

    files = sorted((REPO / "shared" / "dashboards").glob("*.json"))
    for f in files:
        dash = json.loads(f.read_text())

        def dashboard(dash=dash) -> str:
            r.get_json("grafana", f"/api/dashboards/uid/{dash['uid']}")
            exprs = [
                t["expr"]
                for t in iter_targets(dash)
                if t.get("datasource", {}).get("uid") == "prometheus" and "expr" in t and "${" not in t["expr"]
            ]
            errors = []
            for expr in exprs:
                expr = re.sub(r"\$__rate_interval|\$__interval", "5m", expr)
                expr = re.sub(r'=~"\$\w+"', '=~".*"', expr)
                try:
                    r.promql(expr)
                except AssertionError as exc:
                    errors.append(f"{expr[:60]}: {exc}")
            assert not errors, "; ".join(errors)
            if not exprs:
                return "geladen, Datenquelle ist eine Variable, Abfragen nicht geprüft"
            return f"{len(exprs)} PromQL-Abfragen gültig"

        r.check(group, f"Dashboard „{dash['title']}“", dashboard, wait=True)


def iter_targets(obj):
    if isinstance(obj, dict):
        if "refId" in obj:
            yield obj
        for value in obj.values():
            yield from iter_targets(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from iter_targets(value)


# --- Stufe 3: Datenfluss ------------------------------------------------------------


def otlp_payloads(service: str, trace_id: str, span_id: str) -> dict[str, dict]:
    now = time.time_ns()
    resource = {
        "attributes": [
            {"key": "service.name", "value": {"stringValue": service}},
            {"key": "deployment.environment.name", "value": {"stringValue": "test"}},
        ]
    }
    scope = {"name": "lgtm-tests"}
    return {
        "traces": {
            "resourceSpans": [
                {
                    "resource": resource,
                    "scopeSpans": [
                        {
                            "scope": scope,
                            "spans": [
                                {
                                    "traceId": trace_id,
                                    "spanId": span_id,
                                    "name": "GET /check",
                                    "kind": 2,
                                    "startTimeUnixNano": str(now - 50_000_000),
                                    "endTimeUnixNano": str(now),
                                    "status": {"code": 2, "message": "Testfehler"},
                                }
                            ],
                        }
                    ],
                }
            ]
        },
        "metrics": {
            "resourceMetrics": [
                {
                    "resource": resource,
                    "scopeMetrics": [
                        {
                            "scope": scope,
                            "metrics": [
                                {
                                    "name": "lgtm_tests_checks",
                                    "sum": {
                                        "aggregationTemporality": 2,
                                        "isMonotonic": True,
                                        "dataPoints": [
                                            {
                                                "asInt": "1",
                                                "startTimeUnixNano": str(now - 10**9),
                                                "timeUnixNano": str(now),
                                            }
                                        ],
                                    },
                                }
                            ],
                        }
                    ],
                }
            ]
        },
        "logs": {
            "resourceLogs": [
                {
                    "resource": resource,
                    "scopeLogs": [
                        {
                            "scope": scope,
                            "logRecords": [
                                {
                                    "timeUnixNano": str(now),
                                    "severityNumber": 17,
                                    "severityText": "ERROR",
                                    "body": {"stringValue": f"Testfehler im Trace {trace_id}"},
                                    "traceId": trace_id,
                                    "spanId": span_id,
                                }
                            ],
                        }
                    ],
                }
            ]
        },
    }


def dataflow_checks(r: Runner) -> None:
    group = "Datenfluss"
    print("\nDatenfluss")
    run_id = secrets.token_hex(3)
    service = f"lgtm-tests-{run_id}"
    trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)

    def send_otlp() -> str:
        for signal, body in otlp_payloads(service, trace_id, span_id).items():
            resp = r.client.post(r.url("otlp_http", f"/v1/{signal}"), json=body)
            assert resp.status_code == 200, f"{signal}: HTTP {resp.status_code} {resp.text[:100]}"
        return f"service.name={service}"

    r.check(group, "OTLP an Alloy senden (Traces, Metriken, Logs)", send_otlp, wait=True)

    def trace_in_tempo() -> None:
        resp = r.client.get(r.url("tempo", f"/api/v2/traces/{trace_id}"))
        assert resp.status_code == 200, f"HTTP {resp.status_code}"

    r.check(group, "Trace in Tempo", trace_in_tempo, wait=True)

    def metric_in_prometheus() -> None:
        assert r.promql(f'lgtm_tests_checks_total{{job="{service}"}}'), "Metrik fehlt"

    r.check(group, "OTLP-Metrik in Prometheus", metric_in_prometheus, wait=True)

    def log_in_loki() -> None:
        streams = r.logql(f'{{service_name="{service}"}} | trace_id="{trace_id}"', minutes=10)
        assert streams, "Logzeile mit trace_id fehlt"

    r.check(group, "OTLP-Log mit trace_id in Loki", log_in_loki, wait=True)

    def span_metrics() -> None:
        assert r.promql(f'traces_spanmetrics_calls_total{{service="{service}", status_code="STATUS_CODE_ERROR"}}'), (
            "Span-Metrik fehlt"
        )

    r.check(group, "Tempo Metrics Generator → Prometheus", span_metrics, wait=True)

    def logstash_inputs() -> str:
        result = subprocess.run(
            [
                "uv",
                "run",
                "-q",
                str(REPO / "scripts" / "testdata.py"),
                "--host",
                r.host,
                "--count",
                "5",
                "--beats-port",
                str(r.ports["beats"]),
                "--logback-port",
                str(r.ports["logback"]),
                "--fluentd-port",
                str(r.ports["fluentd"]),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, (result.stdout + result.stderr).strip().splitlines()[-1]
        return "je 5 Events"

    r.check(group, "Test-Logs an Logstash senden", logstash_inputs)

    def logstash_in_loki() -> None:
        streams = r.logql('sum by (logstash_input) (count_over_time({job="logstash"}[10m]))', minutes=10)
        found = {s["metric"].get("logstash_input") for s in streams}
        missing = {"beats", "logback", "fluentd"} - found
        assert not missing, f"fehlt: {', '.join(sorted(missing))}"

    r.check(group, "Logstash-Eingänge in Loki", logstash_in_loki, wait=True)

    def logstash_exporter() -> None:
        result = r.promql("logstash_info_up")
        assert result and result[0]["value"][1] == "1", "logstash_info_up != 1"

    r.check(group, "Logstash-Exporter", logstash_exporter, wait=True)

    def docker_logs() -> str:
        streams = r.logql('{compose_service=~".+"} | level=~".+"', minutes=30)
        assert streams, "keine Docker-Logs mit compose_service und level"
        return f"{len({s['stream']['compose_service'] for s in streams})} Services"

    r.check(group, "Docker-Logs mit compose_service und level", docker_logs, wait=True)

    def journal() -> None:
        assert r.logql('{job="journal"}', minutes=12 * 60, limit=1), "keine Journal-Einträge"

    r.check(group, "systemd-Journal", journal, wait=True, warn_only=True)

    def host_metrics() -> None:
        assert r.promql("node_cpu_seconds_total"), "node_cpu_seconds_total fehlt"

    r.check(group, "Host-Metriken (Unix-Exporter)", host_metrics, wait=True)

    def container_metrics() -> str:
        mem = r.promql('container_memory_working_set_bytes{name!=""}')
        net = r.promql('container_network_receive_bytes_total{name!=""}')
        assert len(mem) > 1, "cAdvisor sieht keine Container"
        assert len(net) > 1, "Netzwerk-Metriken nur für einen Container (pid: host fehlt?)"
        return f"{len(mem)} Container"

    r.check(group, "Container-Metriken (cAdvisor)", container_metrics, wait=True)

    def profiles() -> str:
        resp = r.client.post(
            r.url("pyroscope", "/querier.v1.QuerierService/LabelValues"), json={"name": "service_name"}
        )
        resp.raise_for_status()
        names = set(resp.json().get("names", []))
        missing = {"alloy", "loki", "tempo", "prometheus"} - names
        assert not missing, f"fehlt: {', '.join(sorted(missing))}"
        return ", ".join(sorted(names))

    r.check(group, "Profile in Pyroscope", profiles, wait=True)


# --- isolierter Test-Stack ----------------------------------------------------------


def write_override(offset: int, path: Path) -> None:
    """Override, das alle Host-Ports auf 127.0.0.1 legt, verschiebt und feste Containernamen entfernt."""
    out = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    lines = ["services:"]
    for name, svc in json.loads(out)["services"].items():
        entries = []
        if "container_name" in svc:
            entries.append("    container_name: !reset null")
        ports = [f'"127.0.0.1:{int(p["published"]) + offset}:{p["target"]}"' for p in svc.get("ports", [])]
        if ports:
            entries.append(f"    ports: !override [{', '.join(ports)}]")
        if entries:
            lines += [f"  {name}:", *entries]
    path.write_text("\n".join(lines) + "\n")


def compose(override: Path, *args: str) -> subprocess.CompletedProcess:
    cmd = ["docker", "compose", "-p", TEST_PROJECT, "-f", str(COMPOSE_FILE), "-f", str(override), *args]
    return subprocess.run(cmd, check=False, cwd=REPO)


# --- Einstieg -----------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="localhost", help="Host des Stacks (Default: localhost)")
    parser.add_argument(
        "--port-offset", type=int, default=None, help="Verschiebung aller Host-Ports (Default 0, mit --isolated 20000)"
    )
    parser.add_argument("--isolated", action="store_true", help=f"eigenen Test-Stack '{TEST_PROJECT}' starten")
    parser.add_argument("--keep", action="store_true", help="Test-Stack nach --isolated nicht löschen")
    parser.add_argument(
        "--only",
        choices=["static", "availability", "dataflow"],
        action="append",
        help="nur diese Stufe(n) ausführen, mehrfach möglich",
    )
    parser.add_argument(
        "--timeout", type=float, default=120.0, help="Sekunden, die eine Prüfung auf Daten wartet (Default: 120)"
    )
    args = parser.parse_args()

    offset = args.port_offset if args.port_offset is not None else (20000 if args.isolated else 0)
    stages = set(args.only or ["static", "availability", "dataflow"])
    runner = Runner(ports={k: v + offset for k, v in PORTS.items()}, host=args.host, timeout=args.timeout)

    override = None
    if args.isolated and stages - {"static"}:
        override = Path(tempfile.mkstemp(prefix="lgtm-test-", suffix=".yaml")[1])
        write_override(offset, override)
        print(f"Starte Test-Stack '{TEST_PROJECT}', Ports +{offset} auf 127.0.0.1 …", flush=True)
        if compose(override, "up", "-d", "--wait", "--wait-timeout", "300").returncode != 0:
            print("Test-Stack ist nicht gestartet.", file=sys.stderr)
            if not args.keep:
                compose(override, "down", "-v")
            override.unlink()
            return 1

    try:
        if "static" in stages:
            static_checks(runner)
        if "availability" in stages:
            availability_checks(runner)
        if "dataflow" in stages:
            dataflow_checks(runner)
    finally:
        if override:
            if args.keep:
                print(f"\nTest-Stack läuft weiter. Stoppen mit:\n  docker compose -p {TEST_PROJECT} down -v")
            else:
                print(f"\nLösche Test-Stack '{TEST_PROJECT}' …", flush=True)
                compose(override, "down", "-v")
            override.unlink()

    failed = [x for x in runner.results if x.status == FAIL]
    warned = [x for x in runner.results if x.status == WARN]
    print(
        f"\n{len(runner.results)} Prüfungen: {len(runner.results) - len(failed) - len(warned)} ok, "
        f"{len(warned)} Warnungen, {len(failed)} Fehler"
    )
    for x in failed:
        print(f"  ✗ [{x.group}] {x.name}: {x.detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    os.chdir(REPO)
    sys.exit(main())
