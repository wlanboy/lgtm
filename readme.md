# LGTM Observability Stack

Lokales Observability-Setup auf Basis des Grafana-Stacks. Kombiniert Metriken, Logs und Traces in einer einzigen Grafana-Oberfläche. Der Stack läuft vollständig mit Docker Compose und braucht keine Cloud-Dienste.

---

## Architektur

```
 Anwendung auf dem Host / k6-tracing
                 │ OTLP :4317 / :4318, Jaeger :14268, Zipkin :9411
                 ▼
             ┌───────┐  metrics_generator (Remote Write)
             │ Tempo │──────────────────────────────┐
             └───────┘                              │
                 ▲ OTLP (nur im Compose-Netz)       ▼
             ┌───────┐  Host-Metriken          ┌────────────┐  Alerts  ┌──────────────┐
             │ Alloy │ ──────────────────────▶ │ Prometheus │ ───────▶ │ Alertmanager │
             └───────┘  (Remote Write)         └────────────┘          └──────────────┘
                 │ /var/log, Docker-Logs            │
                 ▼                                  │
             ┌──────┐  Loki-Push  ┌──────────┐      │
             │ Loki │ ◀────────── │ Logstash │ ◀────┼──── Filebeat :5044, Logback :5000, Fluentd :24224
             └──────┘             └──────────┘      │
                 │          Tempo, Loki, Prometheus │
                 └──────────────┬───────────────────┘
                                ▼
                           ┌─────────┐
                           │ Grafana │
                           └─────────┘
```

Die OTLP-Ports 4317 und 4318 auf dem Host gehören zu Tempo. Anwendungen auf dem Host senden ihre Traces deshalb direkt an Tempo. Durch Alloy laufen nur Traces von Containern im Compose-Netz, die `alloy:4317` als Ziel nutzen.

---

## Komponenten

| Service | Image | Beschreibung |
|---|---|---|
| **Grafana** | `grafana/grafana` | Visualisierung, Dashboards, Explore |
| **Loki** | `grafana/loki` | Log-Aggregation und -Abfrage |
| **Tempo** | `grafana/tempo` | Distributed Tracing Backend |
| **Prometheus** | `prom/prometheus` | Metriken-Scraping und -Speicherung |
| **Alloy** | `grafana/alloy` | Collector: Host- und Docker-Logs an Loki, Host-Metriken an Prometheus, OTLP aus dem Compose-Netz an Tempo |
| **Alertmanager** | `prom/alertmanager` | Alert-Routing und -Benachrichtigung |
| **Logstash** | `grafana/logstash-output-loki` | nimmt Logs von Filebeat, Logback und Fluentd/Fluent Bit an und schreibt sie nach Loki |
| **Memcached** | `memcached` | Cache für Tempo Frontend-Search |
| **init** | `busybox` | setzt vor dem Start von Tempo den Besitzer des Volumes `tempo-data` auf `10001:10001` und beendet sich dann |
| **k6-tracing** *(optional)* | `xk6-client-tracing` | Synthetischer Trace-Generator |

Die Image-Versionen stehen in [docker-compose.yaml](docker-compose.yaml). Tempo läuft als User `10001`, Docker legt das Volume aber als `root` an. Ohne den Container `init` kann Tempo nicht in sein Volume schreiben. `docker compose ps -a` zeigt `init` deshalb mit dem Status `Exited (0)`, das ist kein Fehler. Memcached ist nur im Compose-Netz erreichbar, Compose veröffentlicht keinen Port.

### k6-tracing (optional)

`k6-tracing` sendet kontinuierlich synthetische Traces an Tempo und ist nur für Demo- und Testzwecke gedacht. Damit sind sofort Traces in Grafana sichtbar, ohne eine eigene Anwendung instrumentieren zu müssen.

**Eigene Anwendungen senden Traces?** Dann `k6-tracing` aus `docker-compose.yaml` entfernen, sonst mischen sich synthetische Traces unter die eigenen.

### Alloy als zentraler Collector

Alloy übernimmt mehrere Aufgaben und ersetzt Promtail:

- **Traces**: Empfängt OTLP (gRPC + HTTP) unter `alloy:4317` und `alloy:4318` im Compose-Netz und leitet an Tempo weiter
- **Logs**: Liest `/var/log/*log` vom Host und die Logs aller Docker-Container über den Docker-Socket und sendet sie an Loki
- **Host Metriken**: Erfasst Node-Metriken (entspricht node_exporter) und sendet an Prometheus

Konfiguration: [shared/config.alloy](shared/config.alloy)

### Logstash für Filebeat, Logback und Fluentd

Alloy sammelt Logs selbst ein. Für Quellen, die ihre Logs aktiv verschicken, steht zusätzlich Logstash bereit. Das Image `grafana/logstash-output-loki` ist das offizielle Logstash mit vorinstalliertem Loki-Output-Plugin, seine Tag-Version folgt den Loki-Releases.

| Port | Quelle | Protokoll |
|---|---|---|
| 5044 | Filebeat | Beats |
| 5000 | Logback mit `logstash-logback-encoder` | ein JSON-Objekt pro Zeile über TCP |
| 24224 | Fluentd, Fluent Bit | Forward (MessagePack) |
| 9600 | | Monitoring-API von Logstash |

Alle Logs landen in Loki mit `job="logstash"`. Weitere Labels und die Structured Metadata beschreibt [config/config.md](config/config.md#logstashconf). Welche Pipelines und Eingänge tatsächlich Daten bekommen, zeigt das Skript [scripts/logstash_pipelines.py](scripts/logstash_pipelines.py):

```bash
uv run scripts/logstash_pipelines.py                    # Übersicht als Tabelle
uv run scripts/logstash_pipelines.py --json             # dasselbe als JSON
uv run scripts/logstash_pipelines.py --fail-on-unused   # Exit-Code 2, wenn ein Eingang nichts bekommt
```

Das Skript fragt `http://localhost:9600` ab, `--url` setzt einen anderen Host. Eine Pipeline oder ein Eingang gilt als *aktiv*, wenn in der letzten Minute Events durchliefen (`--window` ändert das Zeitfenster), als *benutzt*, wenn seit dem Start von Logstash Events ankamen, sonst als *unbenutzt*.

Testdaten für alle drei Eingänge erzeugt [scripts/testdata.py](scripts/testdata.py). Es spricht dieselben Protokolle wie die echten Sender, also Lumberjack v2 wie Filebeat, JSON-Zeilen wie Logback und das Forward-Protokoll wie Fluentd. Die Events stammen von drei erfundenen Services mit zufälligem Level, Logger und Trace-ID.

```bash
uv run scripts/testdata.py                           # je 50 Events an alle Eingänge
uv run scripts/testdata.py --only beats --count 200  # nur Filebeat-Weg
uv run scripts/testdata.py --duration 120 --rate 5   # 2 Minuten lang 5 Events/s pro Eingang
```

In Grafana erscheinen die Testdaten unter `{job="logstash"}`, die Services heißen `order-service`, `payment-service` und `inventory-service`.

### Tempo Metrics Generator

Tempo generiert automatisch Metriken aus Traces und schreibt sie per Remote Write in Prometheus:
- **Service Graphs**: Abhängigkeiten und Latenz zwischen Services
- **Span Metrics**: Rate, Fehlerrate, Dauer pro Operation
- **Local Blocks**: Metriken-Abfragen direkt über TraceQL

### Datenpersistenz

Alle Daten werden in benannten Docker Volumes gespeichert und überleben `docker compose down`:

| Volume | Service | Inhalt |
|---|---|---|
| `tempo-data` | Tempo | Trace-Daten |
| `loki-data` | Loki | Log-Daten |
| `prometheus-data` | Prometheus | Metriken-Daten |
| `grafana-data` | Grafana | Dashboards, Einstellungen |
| `alertmanager-data` | Alertmanager | Silences, Notification-Log |

**Achtung:** `docker compose down -v` löscht alle Volumes unwiderruflich.

Die Speicher löschen alte Daten selbst: Tempo nach 24 Stunden, Loki nach 7 Tagen, Prometheus nach 15 Tagen (Default). Details und die zugehörigen Einstellungen stehen in [config/config.md](config/config.md#aufbewahrung).

---

## URLs

| Service | URL | Beschreibung |
|---|---|---|
| **Grafana** | http://localhost:3000 | Haupt-UI: Dashboards, Explore |
| **Grafana Traces** | http://localhost:3000/a/grafana-traces-app | Trace Explorer |
| **Prometheus** | http://localhost:9090 | PromQL, Targets, Alerts |
| **Alertmanager** | http://localhost:9093 | Alert-Routing UI |
| **Alloy UI** | http://localhost:12345 | Pipeline-Graph, Debug |
| **Tempo API** | http://localhost:3200 | Tempo HTTP API |
| **Loki API** | http://localhost:3100 | Loki HTTP API |
| **Loki Ready** | http://localhost:3100/ready | Readiness Check |
| **Loki Metrics** | http://localhost:3100/metrics | Loki interne Metriken |
| **Logstash API** | http://localhost:9600/_node/stats/pipelines | Pipeline-Statistik von Logstash |

---

## Voraussetzungen

- Linux-Host mit Docker Engine und dem Compose-Plugin (`docker compose`, nicht `docker-compose`).
- Freie Ports auf dem Host: 3000, 3100, 3200, 4317, 4318, 5000, 5044, 9090, 9093, 9095, 9411, 9600, 12345, 14268, 24224.
- Alloy bindet `/proc`, `/sys`, `/`, `/var/log` und `/var/run/docker.sock` des Hosts read-only ein. Unter Docker Desktop (macOS, Windows) gehören diese Pfade zur Linux-VM von Docker Desktop. Host-Metriken und Logs beschreiben dann diese VM und nicht den Rechner.
- Für die Kubernetes-Anbindung müssen die Cluster-Nodes die Ports 3100, 4317 und 9090 des Hosts erreichen (siehe [kubernetes.md](kubernetes.md)).

---

## Sicherheit

Der Stack ist für ein lokales Netz oder einen Entwicklungsrechner gebaut und hat keine Zugangskontrolle:

- Grafana läuft mit anonymem Zugang in der Rolle `Admin` und ohne Login-Formular (`GF_AUTH_ANONYMOUS_ENABLED`, `GF_AUTH_ANONYMOUS_ORG_ROLE=Admin`, `GF_AUTH_DISABLE_LOGIN_FORM`). Wer Port 3000 erreicht, kann Datenquellen abfragen und Einstellungen ändern.
- Prometheus, Loki (`auth_enabled: false`), Tempo, Alertmanager, Alloy und Logstash prüfen keine Anmeldung. Jeder mit Netzzugang kann Daten lesen und, über Remote Write, Loki-Push, OTLP und die Logstash-Eingänge, auch Daten schreiben. Die Eingänge von Logstash nehmen Daten unverschlüsselt an.
- Docker veröffentlicht die Ports auf allen Netzwerkschnittstellen des Hosts. Docker trägt dafür eigene iptables-Regeln ein, die Regeln von `ufw` oder `firewalld` greifen für diese Ports nicht.
- Alloy hat Zugriff auf den Docker-Socket. Das `:ro` im Mount verhindert keine API-Aufrufe, Zugriff auf den Socket entspricht Root-Rechten auf dem Host. Alloy läuft im Container außerdem als `root`.

Soll der Stack außerhalb eines vertrauenswürdigen Netzes laufen, gehören davor mindestens ein Reverse Proxy mit Authentifizierung und TLS, und die Ports sollten nur an `127.0.0.1` gebunden sein (zum Beispiel `"127.0.0.1:3000:3000"`).

---

## Start / Stop

```bash
# Stack starten
docker compose up -d

# Status prüfen
docker compose ps

# Logs eines Service anzeigen
docker compose logs -f alloy

# Stack stoppen (Volumes behalten)
docker compose down

# Stack stoppen und alle Volumes löschen
docker compose down -v
```

---

## Daten senden

### Traces via OTLP

Anwendungen auf dem Host senden Traces an diese Ports. Sie landen direkt bei Tempo, ohne die Alloy-Pipeline:

```
OTLP gRPC:    localhost:4317
OTLP HTTP:    localhost:4318
Jaeger HTTP:  localhost:14268
Zipkin:       localhost:9411
```

Anwendungen in einem Container im Compose-Netz nutzen stattdessen `alloy:4317` (gRPC) oder `alloy:4318` (HTTP). Dann laufen die Traces durch die Alloy-Pipeline in [shared/config.alloy](shared/config.alloy).

### Eigene Anwendung anbinden

Die OpenTelemetry-SDKs und -Agents lesen ihre Einstellungen aus Umgebungsvariablen. Für eine Anwendung auf dem Host:

```bash
export OTEL_SERVICE_NAME=my-app
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
export OTEL_EXPORTER_OTLP_PROTOCOL=grpc
export OTEL_TRACES_EXPORTER=otlp
export OTEL_METRICS_EXPORTER=none
export OTEL_LOGS_EXPORTER=none
```

Die Metriken- und Log-Exporter stehen auf `none`, weil der Stack Metriken und Logs auf anderen Wegen einsammelt (Scrape bzw. Docker-Logs, siehe unten). Ohne diese Einstellung versuchen manche SDKs, auch Metriken per OTLP an Port 4317 zu senden, und Tempo lehnt sie ab.

Für einen Container, der im selben Compose-Netz laufen soll, als eigener Service in `docker-compose.yaml` oder in einer zweiten Compose-Datei:

```yaml
services:
  my-app:
    image: my-app:latest
    environment:
      - OTEL_SERVICE_NAME=my-app
      - OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317
      - OTEL_EXPORTER_OTLP_PROTOCOL=grpc
      - OTEL_METRICS_EXPORTER=none
      - OTEL_LOGS_EXPORTER=none
    networks:
      - lgtm

networks:
  lgtm:
    name: lgtm_default
    external: true
```

Der Block `networks` ist nur bei einer separaten Compose-Datei nötig. `lgtm_default` ist das Default-Netz dieses Stacks, der Name setzt sich aus dem Projektnamen (Verzeichnisname `lgtm`) und `_default` zusammen. `docker network ls` zeigt den tatsächlichen Namen.

Die Logs eines solchen Containers sammelt Alloy automatisch über den Docker-Socket ein, in Grafana unter `{container="<containername>"}`.

### Metriken einer Anwendung

Prometheus scrapt nur die Jobs aus [shared/prometheus.yaml](shared/prometheus.yaml). Für eine Anwendung mit `/metrics`-Endpunkt im Compose-Netz einen Job ergänzen und Prometheus neu starten:

```yaml
scrape_configs:
  # ... bestehende Jobs ...
  - job_name: my-app
    static_configs:
      - targets: ['my-app:8080']
```

Läuft die Anwendung auf dem Host, erreicht der Prometheus-Container sie unter Linux nicht über `localhost`. Dafür beim Service `prometheus` in `docker-compose.yaml` `extra_hosts: ["host.docker.internal:host-gateway"]` ergänzen und `host.docker.internal:<port>` als Target eintragen.

Für Java-Anwendungen ohne eigenen Metrik-Endpunkt liegt unter [java-agent/](java-agent/) eine Konfiguration für den Prometheus JMX Exporter, die Regeln dort sind auf Hadoop zugeschnitten. Beschreibung: [java-agent/java-agent.md](java-agent/java-agent.md).

### Logs

Alloy liest automatisch alle Dateien, deren Name auf `log` endet, direkt in `/var/log` des Hosts und schickt sie an Loki. Unterverzeichnisse wie `/var/log/nginx/` erfasst das Muster nicht, ebenso wenig das systemd-Journal. Dazu kommen die Logs aller Docker-Container. Für eigene Log-Pfade [shared/config.alloy](shared/config.alloy) anpassen:

```alloy
local.file_match "my_app" {
  path_targets = [{
    __path__ = "/var/log/myapp/*.log",
    job      = "myapp",
  }]
}
```

#### Logs über Logstash senden

In den Beispielen steht `docker-host` für den Rechner, auf dem der Stack läuft.

**Filebeat** (`filebeat.yml`):

```yaml
filebeat.inputs:
  - type: filestream
    id: myapp
    paths: ["/var/log/myapp/*.log"]
    fields:
      service_name: myapp    # wird in Loki zum Label service_name
output.logstash:
  hosts: ["docker-host:5044"]
```

`filestream` erkennt Dateien ab Filebeat 9 an einem Fingerprint der ersten 1024 Byte. Kleinere Dateien liest Filebeat erst, wenn sie so groß geworden sind.

**Logback** mit [logstash-logback-encoder](https://github.com/logfellow/logstash-logback-encoder) (`logback.xml`):

```xml
<appender name="LOGSTASH" class="net.logstash.logback.appender.LogstashTcpSocketAppender">
  <destination>docker-host:5000</destination>
  <encoder class="net.logstash.logback.encoder.LogstashEncoder">
    <customFields>{"service_name":"myapp"}</customFields>
  </encoder>
</appender>
```

Der Encoder schickt `level`, `logger_name`, `thread_name` und den Hostnamen mit. Setzt die Anwendung `trace_id` und `span_id` in den MDC (das macht zum Beispiel der OpenTelemetry-Java-Agent), kommen diese ebenfalls in Loki an.

**Fluent Bit** (`fluent-bit.yaml`):

```yaml
pipeline:
  outputs:
    - name: forward
      match: "*"
      host: docker-host
      port: 24224
      time_as_integer: true
```

**Fluentd**:

```
<match **>
  @type forward
  time_as_integer true
  <server>
    host docker-host
    port 24224
  </server>
</match>
```

`time_as_integer` ist Pflicht. Ohne die Option schicken Fluentd und Fluent Bit Zeitstempel als MessagePack-Erweiterung `EventTime`, die der Fluent-Codec von Logstash nicht kennt. Logstash schließt die Verbindung dann mit `UnknownExtTypeError`. Die Logzeile erwartet Logstash im Feld `log` oder `message`, ein Feld `service_name` im Record wird zum Label.

---

## Grafana verwenden

### Dashboards

Grafana provisioniert beim Start die Dashboards „Node Exporter Full“ (Host-Metriken) und „Alertmanager“. Die JSON-Dateien liegen unter [shared/dashboards/](shared/dashboards/).

### Traces erkunden

1. http://localhost:3000 öffnen (kein Login erforderlich)
2. **Explore** → Datenquelle **Tempo** → Tab **Search** → **Run query**
3. Einen Trace auswählen um das Trace-Diagramm zu sehen
4. Tab **Service graph** für automatisch generierte Service-Maps (nach ~2 Minuten verfügbar)

### Logs erkunden

1. **Explore** → Datenquelle **Loki**
2. Label-Filter: `{job="varlogs"}` für System-Logs, `{container="alloy"}` für Docker-Logs
3. Mit LogQL filtern, z.B.: `{job="varlogs"} |= "error"`

### Metriken erkunden

1. **Explore** → Datenquelle **Prometheus**
2. Tempo-generierte Metriken z.B.: `rate(traces_spanmetrics_calls_total[5m])`
3. Host-Metriken von Alloy z.B.: `rate(node_cpu_seconds_total{mode!="idle"}[5m])`
4. Status aller Scrape-Targets: `up`

Container-Metriken wie `container_cpu_usage_seconds_total` gibt es in diesem Stack nicht, dafür fehlt ein cAdvisor. Im Kubernetes-Setup scrapt Alloy cAdvisor über das kubelet, dort sind diese Metriken vorhanden.

### Metrik Targets überprüfen
1. http://localhost:9090/targets öffnen

### Traces mit Metriken verknüpfen (Exemplars)

Prometheus startet mit `--enable-feature=exemplar-storage`, und Tempo schickt mit seinen Span-Metriken Exemplars mit (`send_exemplars: true`). In Grafana erscheinen sie unter **Explore → Prometheus** als Punkte im Graph, wenn in den Query-Optionen **Exemplars** eingeschaltet ist.

Den Sprung vom Exemplar zum Trace bietet Grafana erst an, wenn die Prometheus-Datenquelle die Trace-ID einer Datenquelle zuordnet. Diese Zuordnung fehlt in [shared/grafana-datasources.yaml](shared/grafana-datasources.yaml) bisher. Sie gehört unter `jsonData` der Datenquelle Prometheus:

```yaml
  jsonData:
    httpMethod: GET
    exemplarTraceIdDestinations:
      - name: traceID
        datasourceUid: tempo
```

`traceID` ist der Label-Name, unter dem Tempos Metrics Generator die Trace-ID in die Exemplars schreibt.

Danach `docker compose restart grafana`.

---

## Alerting

Alerts werden in Prometheus als Regeln definiert und über Alertmanager geroutet.

### Alert-Regel anlegen

Neue Datei `config/alerts.yaml` anlegen:

```yaml
groups:
  - name: example
    rules:
      - alert: HighErrorRate
        expr: rate(traces_spanmetrics_calls_total{status_code="STATUS_CODE_ERROR"}[5m]) > 0.1
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Hohe Fehlerrate bei {{ $labels.service }}"
          description: "Fehlerrate: {{ $value | humanizePercentage }}"

      - alert: TargetDown
        expr: up == 0
        for: 1m
        labels:
          severity: critical
        annotations:
          summary: "Scrape-Target nicht erreichbar: {{ $labels.job }} ({{ $labels.instance }})"
```

`TargetDown` meldet jeden Job aus `shared/prometheus.yaml`, den Prometheus eine Minute lang nicht scrapen kann, zum Beispiel einen gestoppten Loki- oder Tempo-Container.

Dann in [shared/prometheus.yaml](shared/prometheus.yaml) einbinden:

```yaml
rule_files:
  - /etc/prometheus/alerts.yaml
```

Und in [docker-compose.yaml](docker-compose.yaml) das Volume mounten:

```yaml
prometheus:
  volumes:
    - ./config/alerts.yaml:/etc/prometheus/alerts.yaml
```

### Alertmanager konfigurieren

Empfänger und Routen in [config/alertmanager.yaml](config/alertmanager.yaml) definieren:

```yaml
global:
  smtp_smarthost: 'localhost:25'

route:
  receiver: default
  group_by: [alertname, severity]
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h
  routes:
    - match:
        severity: critical
      receiver: oncall

receivers:
  - name: default
    email_configs:
      - to: 'team@example.com'
        from: 'alertmanager@example.com'

  - name: oncall
    webhook_configs:
      - url: 'http://oncall-service/webhook'
```

Die mitgelieferte `config/alertmanager.yaml` hat nur den Receiver `null` ohne Ziel. Bis ein echter Receiver eingetragen ist, zeigt Alertmanager Alerts nur an und verschickt nichts. Die übrigen Einstellungen beschreibt [config/config.md](config/config.md#alertmanageryaml).

### Alert-Status prüfen

- Aktive Alerts: http://localhost:9090/alerts
- Routing und Silences: http://localhost:9093

---

## Kubernetes

Für die Anbindung eines Kubernetes-Clusters an diesen Stack siehe [kubernetes.md](kubernetes.md).

Kurzzusammenfassung: Grafana Alloy läuft als DaemonSet im Cluster und sendet Logs, Metriken und Traces an den laufenden Docker-Stack. Die Manifeste liegen unter [kubernetes/](kubernetes/) und sind in [kubernetes/kubernetes-crds.md](kubernetes/kubernetes-crds.md) beschrieben. Alternativ gibt es ein Helm-Chart unter [helm/alloy-lgtm/](helm/alloy-lgtm/), beschrieben in [helm/alloy-helm-chart.md](helm/alloy-helm-chart.md).

`ca/ca.pem` ist das Root-Zertifikat der Homelab-CA (`CN=Homelab Root CA`, gültig bis 08.08.2035). Es wird nur gebraucht, wenn Alloy im Cluster Prometheus per TLS erreicht, siehe [kubernetes.md](kubernetes.md#prometheus-per-tls-istio-tls-origination). In einer anderen Umgebung gehört dort das CA-Zertifikat hin, das das Zertifikat des eigenen Prometheus-Endpunkts ausgestellt hat.

---

## Konfigurationsdateien

Was in `config/` liegt, beschreibt [config/config.md](config/config.md). Was in `shared/` liegt und welche Teile des Repos die Dateien nutzen, beschreibt [shared/shared.md](shared/shared.md).

```
├── config/                     # Erklärung: config/config.md
│   ├── alertmanager.yaml       # Alertmanager Routen und Receiver
│   ├── loki-config.yaml        # Loki Storage, Schema, Pattern Ingester
│   ├── logstash.conf           # Logstash-Pipeline: Filebeat, Logback, Fluentd → Loki
│   └── tempo.yaml              # Tempo Distributor, Ingester, Metrics Generator
├── shared/                     # Erklärung: shared/shared.md
│   ├── config.alloy            # Alloy Pipeline (Traces, Logs, Docker, Host-Metriken)
│   ├── dashboards/             # Grafana Dashboard-Provisioning (dashboards.yaml) + Dashboard JSONs
│   ├── grafana-datasources.yaml# Grafana Datasource-Provisioning
│   └── prometheus.yaml         # Prometheus Scrape-Config
├── kubernetes/                 # Erklärung: kubernetes/kubernetes-crds.md
│   ├── namespace.yaml          # Namespace monitoring
│   ├── rbac.yaml               # ServiceAccount, ClusterRole
│   ├── configmap.yaml          # Alloy-Config für Kubernetes
│   ├── configmap-with-istio.yaml # Alloy-Config inkl. Istio
│   ├── daemonset.yaml          # Alloy DaemonSet
│   ├── service.yaml            # Service für Alloy
│   ├── events.yaml             # Kubernetes-Events an Loki
│   ├── istio.yaml              # Istio Telemetry + Service (optional)
│   └── istio-prometheus-tls.yaml # TLS zu Prometheus über Istio (optional)
├── helm/
│   ├── alloy-helm-chart.md     # Erklärung des Charts
│   └── alloy-lgtm/             # Helm-Chart-Äquivalent zu kubernetes/
├── java-agent/
│   ├── jmx_config.yml          # JMX-Exporter-Regeln für Hadoop
│   └── java-agent.md           # Einbindung und exportierte Metriken
├── scripts/
│   ├── logstash_pipelines.py   # zeigt geladene und genutzte Logstash-Pipelines
│   └── testdata.py             # schickt Test-Logs an alle Logstash-Eingänge
├── ca/
│   └── ca.pem                  # Homelab-Root-CA für Prometheus per TLS
├── kubernetes.md               # Anbindung eines Kubernetes-Clusters
├── troubleshooting-*.md        # Runbooks für Alloy, Grafana, Loki, Prometheus, Tempo
└── docker-compose.yaml
```

---

## Updates

Alle Images sind in [docker-compose.yaml](docker-compose.yaml) auf eine feste Version gesetzt. So hebt man eine Version an:

1. Die Release Notes zwischen alter und neuer Version lesen. Loki und Tempo benennen Konfigurationsschlüssel zwischen Minor-Versionen um oder entfernen sie. Dann startet der Container mit einem Fehler zur Konfigurationsdatei in `config/`.
2. Den Tag in `docker-compose.yaml` ändern.
3. Neues Image laden und den Service neu erstellen:

   ```bash
   docker compose pull <service>
   docker compose up -d <service>
   docker compose logs -f <service>
   ```

4. Prüfen, ob der Dienst bereit ist (Endpunkte unter [URLs](#urls)) und ob in Grafana weiter Daten ankommen.

Die Volumes bleiben dabei erhalten. Vor einem Update über mehrere Major-Versionen lohnt eine Sicherung der Volumes, weil ein neueres Loki, Tempo oder Prometheus die Daten beim Start umschreiben kann und ein Downgrade dann nicht mehr geht.

Beim Neuerstellen des Alloy-Containers vergisst Alloy, wie weit es die Dateien in `/var/log` gelesen hat, und liest sie erneut (siehe [troubleshooting-alloy.md](troubleshooting-alloy.md#doppelte-oder-alte-log-zeilen-nach-neuerstellen-des-containers)).

Das Helm-Chart unter `helm/alloy-lgtm/` hat eine eigene Alloy-Version in `appVersion` in `Chart.yaml`. Sie ist unabhängig vom Compose-Stack und muss separat angehoben werden.

---

## Troubleshooting

Dieser Abschnitt deckt die häufigsten Fehler ab. Ausführliche Runbooks pro Dienst:

| Dienst | Runbook |
|---|---|
| Alloy | [troubleshooting-alloy.md](troubleshooting-alloy.md) |
| Grafana | [troubleshooting-grafana.md](troubleshooting-grafana.md) |
| Loki | [troubleshooting-loki.md](troubleshooting-loki.md) |
| Prometheus | [troubleshooting-prometheus.md](troubleshooting-prometheus.md) |
| Tempo | [troubleshooting-tempo.md](troubleshooting-tempo.md) |

### Grafana zeigt "No data"

1. Alloy UI prüfen: http://localhost:12345 → Pipeline-Graph auf Fehler prüfen
2. Prometheus Targets prüfen: http://localhost:9090/targets → alle Targets `UP`?
3. Loki Readiness: `curl http://localhost:3100/ready` → muss `ready` zurückgeben
4. Container-Logs prüfen: `docker compose logs -f <service>`

### Loki startet nicht / bleibt unhealthy

```bash
docker compose logs loki
# Häufige Ursache: Berechtigungsproblem auf loki-data Volume
docker compose down -v && docker compose up -d
```

### Tempo-Traces fehlen nach Neustart

Traces liegen im Volume `tempo-data`, das `docker compose down` übersteht. Bei `docker compose down -v` gehen sie verloren. Volume-Status prüfen:

```bash
docker volume ls | grep lgtm
docker volume inspect lgtm_tempo-data
```

### Alloy sammelt keine Docker-Logs

Docker-Socket muss für Alloy erreichbar sein:

```bash
# Prüfen ob Socket gemountet ist
docker compose exec alloy ls -la /var/run/docker.sock

# Alloy neu starten
docker compose restart alloy
```

### Alertmanager sendet keine Benachrichtigungen

Mit der mitgelieferten Konfiguration ist das so gewollt, der einzige Receiver `null` hat kein Ziel (siehe [Alertmanager konfigurieren](#alertmanager-konfigurieren)). Nach dem Eintragen eines Receivers:

```bash
# Alertmanager-Konfiguration validieren
docker compose exec alertmanager amtool check-config /etc/alertmanager/alertmanager.yaml

# Aktive Alerts anzeigen
docker compose exec alertmanager amtool alert query
```

### Prometheus Remote Write schlägt fehl (Kubernetes)

Prometheus muss mit `--web.enable-remote-write-receiver` gestartet sein (bereits konfiguriert). Firewall-Regel prüfen: Cluster-Nodes müssen Port `9090` des LGTM-Hosts erreichen können.

```bash
# Vom Kubernetes-Node aus testen
curl -v http://<LGTM-HOST>:9090/-/healthy
```

---

## Links

- [Grafana Stack Übersicht](https://grafana.com/about/grafana-stack/)
- [Alloy Dokumentation](https://grafana.com/docs/alloy/latest/)
- [Loki Setup](https://grafana.com/docs/loki/latest/setup/)
- [Tempo Getting Started](https://grafana.com/docs/tempo/latest/getting-started/)
- [Tempo Instrumentation](https://grafana.com/docs/tempo/latest/getting-started/instrumentation/)
- [Prometheus Remote Write](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#remote_write)
- [OpenTelemetry Protokoll](https://opentelemetry.io/docs/specs/otlp/)
