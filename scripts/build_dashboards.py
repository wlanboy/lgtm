"""Erzeugt die Grafana-Dashboards lgtm-stack.json, services.json und containers.json.

Die drei Dashboards sind Code, die JSON-Dateien in shared/dashboards/ sind das Ergebnis.
Änderungen gehören in dieses Skript, danach neu erzeugen:

    uv run scripts/build_dashboards.py                # schreibt nach shared/dashboards/
    uv run scripts/build_dashboards.py --out /tmp/x   # anderes Zielverzeichnis

node-exporter.json und alertmanager.json sind importierte Community-Dashboards und
entstehen nicht hier.
"""

# /// script
# requires-python = ">=3.12"
# ///

import argparse
import json
import pathlib

_parser = argparse.ArgumentParser(description="Erzeugt die LGTM-Dashboards für Grafana.")
_parser.add_argument(
    "--out", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parent.parent / "shared" / "dashboards"
)
OUT = _parser.parse_args().out
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
TEMPO = {"type": "tempo", "uid": "tempo"}


class Builder:
    def __init__(self):
        self.panels = []
        self.y = 0
        self.x = 0
        self.row_h = 0
        self.next_id = 1

    def _pos(self, w, h):
        if self.x + w > 24:
            self.y += self.row_h
            self.x = 0
            self.row_h = 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title):
        if self.x:
            self.y += self.row_h
        self.x = 0
        self.row_h = 0
        self.panels.append(
            {
                "type": "row",
                "title": title,
                "id": self.next_id,
                "collapsed": False,
                "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1},
                "panels": [],
            }
        )
        self.next_id += 1
        self.y += 1

    def add(self, panel, w, h):
        panel["id"] = self.next_id
        self.next_id += 1
        panel["gridPos"] = self._pos(w, h)
        self.panels.append(panel)


def targets(*exprs, ds=PROM):
    out = []
    for i, e in enumerate(exprs):
        expr, legend = e if isinstance(e, tuple) else (e, "")
        t = {"datasource": ds, "expr": expr, "refId": chr(65 + i)}
        if legend:
            t["legendFormat"] = legend
        out.append(t)
    return out


def ts(title, exprs, unit="short", desc="", stack=False):
    p = {
        "type": "timeseries",
        "title": title,
        "datasource": PROM,
        "targets": targets(*exprs),
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "custom": {
                    "fillOpacity": 10,
                    "showPoints": "never",
                    "stacking": {"mode": "normal" if stack else "none"},
                },
            },
            "overrides": [],
        },
        "options": {
            "legend": {"displayMode": "list", "placement": "bottom"},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    }
    if desc:
        p["description"] = desc
    return p


def stat(title, expr, unit="short", thresholds=None, mappings=None, desc=""):
    p = {
        "type": "stat",
        "title": title,
        "datasource": PROM,
        "targets": targets(expr),
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "mappings": mappings or [],
                "thresholds": {"mode": "absolute", "steps": thresholds or [{"color": "green", "value": None}]},
            },
            "overrides": [],
        },
        "options": {
            "colorMode": "background",
            "graphMode": "none",
            "reduceOptions": {"calcs": ["lastNotNull"]},
            "textMode": "value_and_name",
        },
    }
    if desc:
        p["description"] = desc
    return p


def dashboard(uid, title, tags, builder, variables=(), refresh="30s", time_from="now-1h", links=()):
    return {
        "uid": uid,
        "title": title,
        "tags": list(tags),
        "editable": False,
        "schemaVersion": 39,
        "time": {"from": time_from, "to": "now"},
        "refresh": refresh,
        "timezone": "browser",
        "templating": {"list": list(variables)},
        "annotations": {"list": []},
        "links": list(links),
        "panels": builder.panels,
    }


def query_var(name, label, query, multi=True, include_all=True, ds=PROM):
    return {
        "type": "query",
        "name": name,
        "label": label,
        "datasource": ds,
        "query": {"query": query, "refId": "PrometheusVariableQueryEditor-VariableQuery"},
        "definition": query,
        "refresh": 2,
        "sort": 1,
        "multi": multi,
        "includeAll": include_all,
        "current": {"selected": True, "text": "All", "value": "$__all"} if include_all else {},
    }


UP_MAPPING = [
    {"type": "value", "options": {"0": {"text": "DOWN", "color": "red"}, "1": {"text": "UP", "color": "green"}}}
]
RED_GREEN = [{"color": "red", "value": None}, {"color": "green", "value": 1}]

# --- LGTM Stack ---------------------------------------------------------------
b = Builder()
b.row("Zustand")
b.add(
    stat(
        "Scrape-Targets",
        "up",
        thresholds=RED_GREEN,
        mappings=UP_MAPPING,
        desc="Alle Jobs aus shared/prometheus.yaml. DOWN = Prometheus erreicht den Endpunkt nicht.",
    )
    | {"targets": [{"datasource": PROM, "expr": "up", "legendFormat": "{{job}}", "refId": "A", "instant": True}]},
    16,
    5,
)
b.add(
    stat(
        "Aktive Alerts",
        'count(ALERTS{alertstate="firing"}) or vector(0)',
        thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 3}],
    ),
    4,
    5,
)
b.add(
    stat(
        "Logstash",
        "max(logstash_info_up) or vector(0)",
        thresholds=RED_GREEN,
        mappings=UP_MAPPING,
        desc="logstash_info_up vom Logstash-Exporter",
    ),
    4,
    5,
)

b.row("Eingang")
b.add(
    ts(
        "Loki: Logzeilen/s",
        [
            ("sum by (tenant) (rate(loki_distributor_lines_received_total[5m]))", "angenommen"),
            ("sum by (reason) (rate(loki_discarded_samples_total[5m]))", "verworfen: {{reason}}"),
        ],
        "short",
    ),
    8,
    8,
)
b.add(
    ts(
        "Tempo: Spans/s",
        [
            ("sum(rate(tempo_distributor_spans_received_total[5m]))", "angenommen"),
            ("sum by (reason) (rate(tempo_discarded_spans_total[5m]))", "verworfen: {{reason}}"),
        ],
        "short",
    ),
    8,
    8,
)
b.add(
    ts(
        "Prometheus: Samples/s",
        [
            ("sum(rate(prometheus_tsdb_head_samples_appended_total[5m]))", "geschrieben"),
            ("sum(prometheus_tsdb_head_series)", "Serien im Head"),
        ],
        "short",
    ),
    8,
    8,
)
b.add(
    ts(
        "Logstash: Events/s pro Ein- und Ausgang",
        [
            (
                'sum by (plugin_id) (rate(logstash_stats_pipeline_plugin_events_out{plugin_type=~"input|output"}[5m]))',
                "{{plugin_id}}",
            )
        ],
        "short",
        desc="Events, die Ein- und Ausgänge weitergegeben haben: in_beats, in_logback, in_fluentd, out_loki.",
    ),
    12,
    8,
)
b.add(
    ts(
        "Alloy: Remote Write",
        [
            ('sum(rate(prometheus_remote_storage_samples_total{job="alloy"}[5m]))', "gesendet"),
            ('sum(rate(prometheus_remote_storage_samples_failed_total{job="alloy"}[5m]))', "fehlgeschlagen"),
        ],
        "short",
    ),
    12,
    8,
)

b.row("Ressourcen der Stack-Container")
b.add(
    ts(
        "CPU",
        [
            (
                'sum by (name) (rate(container_cpu_usage_seconds_total{name!="", container_label_com_docker_compose_project=~"$project"}[5m]))',
                "{{name}}",
            )
        ],
        "percentunit",
        desc="Aus cAdvisor in Alloy. 1 = ein voller CPU-Kern.",
    ),
    12,
    8,
)
b.add(
    ts(
        "Speicher (Working Set)",
        [
            (
                'sum by (name) (container_memory_working_set_bytes{name!="", container_label_com_docker_compose_project=~"$project"})',
                "{{name}}",
            )
        ],
        "bytes",
    ),
    12,
    8,
)

project_var = query_var(
    "project",
    "Compose-Projekt",
    "label_values(container_memory_working_set_bytes, container_label_com_docker_compose_project)",
    multi=False,
    include_all=True,
)
(OUT / "lgtm-stack.json").write_text(
    json.dumps(dashboard("lgtm-stack", "LGTM Stack", ["lgtm"], b, [project_var]), indent=2, ensure_ascii=False) + "\n"
)

# --- Services (RED aus Span-Metriken) -----------------------------------------
b = Builder()
sel = 'service=~"$service"'
b.row("Rate, Fehler, Dauer")
b.add(
    ts(
        "Requests/s",
        [
            (
                f'sum by (service) (rate(traces_spanmetrics_calls_total{{{sel}, span_kind=~"SPAN_KIND_SERVER|SPAN_KIND_CONSUMER"}}[$__rate_interval]))',
                "{{service}}",
            )
        ],
        "reqps",
        desc="Server- und Consumer-Spans aus Tempos Metrics Generator",
    ),
    8,
    8,
)
b.add(
    ts(
        "Fehlerquote",
        [
            (
                f'sum by (service) (rate(traces_spanmetrics_calls_total{{{sel}, status_code="STATUS_CODE_ERROR"}}[$__rate_interval])) / sum by (service) (rate(traces_spanmetrics_calls_total{{{sel}}}[$__rate_interval]))',
                "{{service}}",
            )
        ],
        "percentunit",
    ),
    8,
    8,
)
b.add(
    ts(
        "Latenz p95",
        [
            (
                f"histogram_quantile(0.95, sum by (service, le) (rate(traces_spanmetrics_latency_bucket{{{sel}}}[$__rate_interval])))",
                "{{service}}",
            )
        ],
        "s",
    ),
    8,
    8,
)
table = {
    "type": "table",
    "title": "Operationen",
    "datasource": PROM,
    "targets": [
        {
            "datasource": PROM,
            "refId": "A",
            "instant": True,
            "format": "table",
            "expr": f"sum by (service, span_name) (rate(traces_spanmetrics_calls_total{{{sel}}}[5m]))",
        },
        {
            "datasource": PROM,
            "refId": "B",
            "instant": True,
            "format": "table",
            "expr": f'sum by (service, span_name) (rate(traces_spanmetrics_calls_total{{{sel}, status_code="STATUS_CODE_ERROR"}}[5m])) / sum by (service, span_name) (rate(traces_spanmetrics_calls_total{{{sel}}}[5m]))',
        },
        {
            "datasource": PROM,
            "refId": "C",
            "instant": True,
            "format": "table",
            "expr": f"histogram_quantile(0.95, sum by (service, span_name, le) (rate(traces_spanmetrics_latency_bucket{{{sel}}}[5m])))",
        },
    ],
    "transformations": [
        {"id": "merge", "options": {}},
        {
            "id": "organize",
            "options": {
                "excludeByName": {"Time": True},
                "renameByName": {"Value #A": "Requests/s", "Value #B": "Fehlerquote", "Value #C": "p95"},
            },
        },
    ],
    "fieldConfig": {
        "defaults": {},
        "overrides": [
            {
                "matcher": {"id": "byName", "options": "Requests/s"},
                "properties": [{"id": "unit", "value": "reqps"}, {"id": "decimals", "value": 2}],
            },
            {
                "matcher": {"id": "byName", "options": "Fehlerquote"},
                "properties": [{"id": "unit", "value": "percentunit"}],
            },
            {"matcher": {"id": "byName", "options": "p95"}, "properties": [{"id": "unit", "value": "s"}]},
        ],
    },
    "options": {"sortBy": [{"displayName": "Requests/s", "desc": True}]},
}
b.add(table, 24, 9)
b.row("Logs und Traces")
b.add(
    {
        "type": "logs",
        "title": "Logs der Services",
        "datasource": LOKI,
        "targets": [{"datasource": LOKI, "refId": "A", "expr": '{service_name=~"$service"}'}],
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending", "enableLogDetails": True},
    },
    12,
    12,
)
b.add(
    {
        "type": "table",
        "title": "Langsame und fehlerhafte Traces",
        "datasource": TEMPO,
        "targets": [
            {
                "datasource": TEMPO,
                "refId": "A",
                "queryType": "traceql",
                "limit": 20,
                "query": '{ resource.service.name =~ "${service:regex}" && (status = error || duration > 500ms) }',
            }
        ],
    },
    12,
    12,
)
service_var = query_var("service", "Service", "label_values(traces_spanmetrics_calls_total, service)")
(OUT / "services.json").write_text(
    json.dumps(
        dashboard("lgtm-services", "Services (RED)", ["lgtm", "traces"], b, [service_var]), indent=2, ensure_ascii=False
    )
    + "\n"
)

# --- Container (cAdvisor) -----------------------------------------------------
b = Builder()
sel = 'name=~"$container"'
b.row("Container")
b.add(
    ts(
        "CPU",
        [(f"sum by (name) (rate(container_cpu_usage_seconds_total{{{sel}}}[$__rate_interval]))", "{{name}}")],
        "percentunit",
        desc="1 = ein voller CPU-Kern",
    ),
    12,
    8,
)
b.add(
    ts(
        "Speicher (Working Set)",
        [(f"sum by (name) (container_memory_working_set_bytes{{{sel}}})", "{{name}}")],
        "bytes",
    ),
    12,
    8,
)
b.add(
    ts(
        "Netz empfangen",
        [(f"sum by (name) (rate(container_network_receive_bytes_total{{{sel}}}[$__rate_interval]))", "{{name}}")],
        "Bps",
    ),
    12,
    8,
)
b.add(
    ts(
        "Netz gesendet",
        [(f"sum by (name) (rate(container_network_transmit_bytes_total{{{sel}}}[$__rate_interval]))", "{{name}}")],
        "Bps",
    ),
    12,
    8,
)
b.add(
    ts(
        "Lesen von Datenträgern",
        [(f"sum by (name) (rate(container_fs_reads_bytes_total{{{sel}}}[$__rate_interval]))", "{{name}}")],
        "Bps",
    ),
    12,
    8,
)
b.add(
    ts(
        "Schreiben auf Datenträger",
        [(f"sum by (name) (rate(container_fs_writes_bytes_total{{{sel}}}[$__rate_interval]))", "{{name}}")],
        "Bps",
    ),
    12,
    8,
)
b.row("Logs")
b.add(
    {
        "type": "logs",
        "title": "Container-Logs",
        "datasource": LOKI,
        "targets": [{"datasource": LOKI, "refId": "A", "expr": '{container=~"$container"}'}],
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending", "enableLogDetails": True},
    },
    24,
    12,
)
container_var = query_var("container", "Container", 'label_values(container_memory_working_set_bytes{name!=""}, name)')
(OUT / "containers.json").write_text(
    json.dumps(
        dashboard("lgtm-containers", "Docker-Container", ["lgtm", "docker"], b, [container_var]),
        indent=2,
        ensure_ascii=False,
    )
    + "\n"
)
print(f"Dashboards geschrieben nach {OUT}")
