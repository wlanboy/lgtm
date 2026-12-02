"""Zeigt, welche Pipelines in Logstash laufen und welche davon Events verarbeiten.

Fragt die Monitoring-API von Logstash ab (Default http://localhost:9600):

- /_node/pipelines        welche Pipelines geladen sind
- /_node/stats/pipelines  Events, Durchsatz (Flow-Metriken) und Zähler pro Plugin

Eine Pipeline oder ein Input gilt als
- "aktiv", wenn der Durchsatz im gewählten Flow-Fenster über 0 liegt,
- "benutzt", wenn seit dem Start von Logstash Events durchgelaufen sind,
- "unbenutzt", wenn seit dem Start kein Event angekommen ist.

Aufruf:
    uv run scripts/logstash_pipelines.py
    uv run scripts/logstash_pipelines.py --url http://logstash:9600 --window last_5_minutes
    uv run scripts/logstash_pipelines.py --json
    uv run scripts/logstash_pipelines.py --fail-on-unused   # Exit-Code 2, wenn etwas unbenutzt ist
"""

# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "httpx2",
# ]
# ///

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx2

FLOW_WINDOWS = ("current", "last_1_minute", "last_5_minutes", "last_15_minutes", "last_1_hour", "lifetime")


@dataclass
class PluginInfo:
    id: str
    name: str
    events_in: int | None
    events_out: int
    throughput: float | None
    status: str
    connections: int | None = None


@dataclass
class PipelineInfo:
    id: str
    workers: int | None
    batch_size: int | None
    queue_type: str | None
    events_in: int
    events_filtered: int
    events_out: int
    throughput: float | None
    flow_window: str | None
    reload_successes: int
    reload_failures: int
    last_reload_error: str | None
    status: str
    inputs: list[PluginInfo] = field(default_factory=list)
    outputs: list[PluginInfo] = field(default_factory=list)


def fetch(client: httpx2.Client, path: str) -> dict[str, Any]:
    response = client.get(path)
    response.raise_for_status()
    return response.json()


def pick_flow(flow: dict[str, Any] | None, window: str) -> tuple[float | None, str | None]:
    """Liefert den Durchsatz im gewünschten Fenster.

    Längere Fenster wie last_5_minutes meldet Logstash erst, wenn es so lange läuft. Dann
    nimmt die Funktion das nächstkürzere Fenster und gibt dessen Namen mit zurück.
    """
    if not flow:
        return None, None
    candidates = FLOW_WINDOWS[: FLOW_WINDOWS.index(window) + 1]
    for name in reversed(candidates):
        if name in flow:
            return float(flow[name]), name
    return None, None


def classify(total: int, throughput: float | None) -> str:
    if throughput:
        return "aktiv"
    return "benutzt" if total > 0 else "unbenutzt"


def plugin_info(raw: dict[str, Any], window: str, inbound: bool) -> PluginInfo:
    events = raw.get("events", {})
    flow = raw.get("flow", {})
    out = int(events.get("out", 0))
    if inbound:
        throughput, _ = pick_flow(flow.get("throughput"), window)
        activity, total = throughput, out
    else:
        # Outputs melden keinen Durchsatz, nur die Auslastung der Worker. Die zeigt, ob gerade geschrieben wird.
        throughput = None
        activity, _ = pick_flow(flow.get("worker_utilization"), window)
        total = int(events.get("in", 0))
    return PluginInfo(
        id=raw["id"],
        name=raw.get("name", "?"),
        events_in=None if inbound else int(events.get("in", 0)),
        events_out=out,
        throughput=throughput,
        status=classify(total, activity),
        connections=raw.get("current_connections"),
    )


def collect(url: str, window: str, timeout: float) -> tuple[dict[str, Any], list[PipelineInfo]]:
    with httpx2.Client(base_url=url, timeout=timeout) as client:
        node = fetch(client, "/_node/pipelines")
        stats = fetch(client, "/_node/stats/pipelines")

    loaded = node.get("pipelines", {})
    stat_pipelines = stats.get("pipelines", {})
    result: list[PipelineInfo] = []

    for pid in sorted(set(loaded) | set(stat_pipelines)):
        conf = loaded.get(pid, {})
        st = stat_pipelines.get(pid, {})
        events = st.get("events", {})
        reloads = st.get("reloads", {})
        throughput, used_window = pick_flow(st.get("flow", {}).get("input_throughput"), window)
        events_in = int(events.get("in", 0))
        last_error = reloads.get("last_error")

        result.append(
            PipelineInfo(
                id=pid,
                workers=conf.get("workers"),
                batch_size=conf.get("batch_size"),
                queue_type=st.get("queue", {}).get("type"),
                events_in=events_in,
                events_filtered=int(events.get("filtered", 0)),
                events_out=int(events.get("out", 0)),
                throughput=throughput,
                flow_window=used_window,
                reload_successes=int(reloads.get("successes", 0)),
                reload_failures=int(reloads.get("failures", 0)),
                last_reload_error=last_error.get("message") if isinstance(last_error, dict) else None,
                status=classify(events_in, throughput),
                inputs=[plugin_info(p, window, True) for p in st.get("plugins", {}).get("inputs", [])],
                outputs=[plugin_info(p, window, False) for p in st.get("plugins", {}).get("outputs", [])],
            )
        )

    meta = {"host": node.get("host"), "version": node.get("version"), "status": node.get("status")}
    return meta, result


def fmt_rate(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}/s"


def print_report(meta: dict[str, Any], pipelines: list[PipelineInfo]) -> None:
    print(f"Logstash {meta['version']} auf {meta['host']}, Status {meta['status']}")
    print(f"{len(pipelines)} Pipeline(s) geladen\n")

    header = f"{'Pipeline':<20} {'Status':<10} {'in':>10} {'out':>10} {'Durchsatz':>11}  {'Queue':<9} Workers"
    print(header)
    print("-" * len(header))
    for p in pipelines:
        print(
            f"{p.id:<20} {p.status:<10} {p.events_in:>10} {p.events_out:>10} {fmt_rate(p.throughput):>11}  "
            f"{p.queue_type or '-':<9} {p.workers or '-'}"
        )

    for p in pipelines:
        window = f", Fenster {p.flow_window}" if p.flow_window else ""
        print(f"\n[{p.id}] {p.status}{window}")
        if p.reload_failures:
            print(f"  Reload-Fehler: {p.reload_failures}, zuletzt: {p.last_reload_error}")
        for label, plugins in (("Input", p.inputs), ("Output", p.outputs)):
            for plugin in plugins:
                count = plugin.events_out if label == "Input" else plugin.events_in
                conns = f", {plugin.connections} Verbindung(en)" if plugin.connections is not None else ""
                print(
                    f"  {label:<6} {plugin.id:<24} {plugin.name:<10} {plugin.status:<10} "
                    f"{count:>10} Events  {fmt_rate(plugin.throughput):>9}{conns}"
                )

    unused_pipelines = [p.id for p in pipelines if p.status == "unbenutzt"]
    unused_inputs = [f"{p.id}/{i.id}" for p in pipelines for i in p.inputs if i.status == "unbenutzt"]
    print()
    print("Unbenutzte Pipelines: " + (", ".join(unused_pipelines) or "keine"))
    print("Unbenutzte Inputs:    " + (", ".join(unused_inputs) or "keine"))


def has_unused(pipelines: list[PipelineInfo]) -> bool:
    return any(p.status == "unbenutzt" or any(i.status == "unbenutzt" for i in p.inputs) for p in pipelines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Logstash-Pipelines und ihre Nutzung anzeigen")
    parser.add_argument("--url", default="http://localhost:9600", help="Monitoring-API von Logstash")
    parser.add_argument(
        "--window",
        choices=FLOW_WINDOWS,
        default="last_1_minute",
        help="Flow-Fenster, nach dem eine Pipeline als aktiv gilt (Default: last_1_minute)",
    )
    parser.add_argument("--timeout", type=float, default=5.0, help="HTTP-Timeout in Sekunden")
    parser.add_argument("--json", action="store_true", help="Ergebnis als JSON ausgeben")
    parser.add_argument(
        "--fail-on-unused", action="store_true", help="Exit-Code 2, wenn eine Pipeline oder ein Input unbenutzt ist"
    )
    args = parser.parse_args()

    try:
        meta, pipelines = collect(args.url.rstrip("/"), args.window, args.timeout)
    except httpx2.HTTPError as exc:
        print(f"Logstash-API unter {args.url} nicht erreichbar: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({**meta, "pipelines": [asdict(p) for p in pipelines]}, indent=2))
    else:
        print_report(meta, pipelines)

    return 2 if args.fail_on_unused and has_unused(pipelines) else 0


if __name__ == "__main__":
    sys.exit(main())
