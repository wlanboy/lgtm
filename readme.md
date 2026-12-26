# LGTM Observability Stack

Lokales Observability-Setup auf Basis des Grafana-Stacks. Kombiniert Metriken, Logs, Traces und Profile in einer einzigen Grafana-Oberfläche und verknüpft sie miteinander. Der Stack läuft vollständig mit Docker Compose und braucht keine Cloud-Dienste.

---

## Architektur

```
 Quelle                                    Eingang                     Speicher
 Apps per OTLP :4317 / :4318          ─┐                            ┌─▶ Tempo        Traces
 /var/log, Journal, Docker-Logs       ─┤                            ├─▶ Prometheus   Metriken
 Host- und Container-Metriken         ─┼──▶ Alloy ──────────────────┼─▶ Loki         Logs
 pprof von Alloy, Loki, Tempo, Prom.  ─┘                            └─▶ Pyroscope    Profile
 Jaeger :14268, Zipkin :9411          ────────────────────────────────▶ Tempo
 Filebeat :5044, Logback :5000,
 Fluentd :24224                       ────▶ Logstash ─────────────────▶ Loki

 Tempo (Metrics Generator) ──▶ Prometheus ──▶ Alertmanager ◀── Loki (Ruler)
 Grafana liest aus Prometheus, Loki, Tempo, Pyroscope und Alertmanager.
```

Auf dem Host nimmt Alloy OTLP an den Ports 4317 (gRPC) und 4318 (HTTP) an und verteilt nach Signal. Traces gehen an Tempo, Metriken an Prometheus, Logs an Loki. Jaeger und Zipkin gehen weiterhin direkt an Tempo.

---

## Komponenten

| Service | Image | Beschreibung |
|---|---|---|
| **Grafana** | `grafana/grafana` | Visualisierung, Dashboards, Explore |
| **Loki** | `grafana/loki` | Log-Aggregation und -Abfrage |
| **Tempo** | `grafana/tempo` | Distributed Tracing Backend |
| **Prometheus** | `prom/prometheus` | Metriken-Scraping und -Speicherung |
| **Alloy** | `grafana/alloy` | Collector: OTLP-Eingang für alle Signale, Host-Logs, Journal und Docker-Logs an Loki, Host- und Container-Metriken an Prometheus, Profile an Pyroscope |
| **Pyroscope** | `grafana/pyroscope` | Speicher für Profile (CPU, Speicher, Goroutinen) |
| **Alertmanager** | `prom/alertmanager` | Alert-Routing und -Benachrichtigung |
| **Logstash** | `grafana/logstash-output-loki` | nimmt Logs von Filebeat, Logback und Fluentd/Fluent Bit an und schreibt sie nach Loki |
| **Logstash-Exporter** | `kuskoman/logstash-exporter` | übersetzt die Monitoring-API von Logstash in Prometheus-Metriken |
| **Memcached** | `memcached` | Cache für Tempo Frontend-Search |
| **init** | `busybox` | setzt vor dem Start von Tempo den Besitzer des Volumes `tempo-data` auf `10001:10001` und beendet sich dann |
| **k6-tracing** | `xk6-client-tracing` | Synthetischer Trace-Generator für Demos, startet mit dem Stack |

Die Image-Versionen stehen in [docker-compose.yaml](docker-compose.yaml). Tempo läuft als User `10001`, Docker legt das Volume aber als `root` an. Ohne den Container `init` kann Tempo nicht in sein Volume schreiben. `docker compose ps -a` zeigt `init` deshalb mit dem Status `Exited (0)`, das ist kein Fehler. Memcached und der Logstash-Exporter sind nur im Compose-Netz erreichbar, Compose veröffentlicht für sie keinen Port.

Alle Dienste außer `init` haben `restart: unless-stopped` und starten nach einem Neustart des Hosts wieder. Prometheus, Alertmanager, Grafana, Alloy, Logstash und Memcached haben einen Healthcheck, `docker compose ps` zeigt dann `(healthy)`. Die Images von Loki, Tempo, Pyroscope und dem Logstash-Exporter enthalten weder Shell noch `wget` oder `curl`, deshalb fehlt dort der Healthcheck. Tempo, Alloy und Grafana starten erst, wenn der Healthcheck von Prometheus grün ist.

### k6-tracing

`k6-tracing` sendet kontinuierlich synthetische Traces an Tempo und ist nur für Demo- und Testzwecke gedacht. Damit sind sofort Traces in Grafana sichtbar, ohne eine eigene Anwendung instrumentieren zu müssen. Der Dienst hat kein Compose-Profil, `docker compose up -d` startet ihn also immer mit.

**Eigene Anwendungen senden Traces?** Dann `k6-tracing` aus `docker-compose.yaml` entfernen, sonst mischen sich synthetische Traces unter die eigenen. Für einen kurzen Test reicht `docker compose stop k6-tracing`. Das nächste `docker compose up -d` startet den Dienst wieder.

### Alloy als zentraler Collector

Alloy übernimmt mehrere Aufgaben und ersetzt Promtail:

- **OTLP**: nimmt Traces, Metriken und Logs auf dem Host an Port 4317 (gRPC) und 4318 (HTTP) an, im Compose-Netz unter `alloy:4317` und `alloy:4318`. Traces gehen an Tempo, Metriken an den OTLP-Eingang von Prometheus, Logs an den OTLP-Eingang von Loki.
- **Logs**: liest `/var/log/*log` und das systemd-Journal des Hosts sowie die Logs aller Docker-Container über den Docker-Socket. Aus Docker-Logs im JSON- oder logfmt-Format übernimmt Alloy `level`, `trace_id` und `span_id` als Structured Metadata.
- **Host-Metriken**: erfasst Node-Metriken (entspricht node_exporter).
- **Container-Metriken**: erfasst CPU, Speicher, Netz und Datenträger aller Docker-Container (entspricht cAdvisor).
- **Profile**: holt die pprof-Profile von Alloy, Loki, Tempo und Prometheus und schreibt sie nach Pyroscope.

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
| `pyroscope-data` | Pyroscope | Profile |

**Achtung:** `docker compose down -v` löscht alle Volumes unwiderruflich.

Die Speicher löschen alte Daten selbst: Tempo nach 24 Stunden, Loki nach 7 Tagen, Prometheus nach 15 Tagen (`--storage.tsdb.retention.time=15d`). Details und die zugehörigen Einstellungen stehen in [config/config.md](config/config.md#aufbewahrung).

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
| **Pyroscope** | http://localhost:4040 | Profile, API für SDKs |
| **OTLP** | localhost:4317 (gRPC), http://localhost:4318 (HTTP) | Eingang von Alloy für Traces, Metriken und Logs |

---

## Voraussetzungen

- Linux-Host mit Docker Engine und dem Compose-Plugin (`docker compose`, nicht `docker-compose`).
- Freie Ports auf dem Host: 3000, 3100, 3200, 4040, 4317, 4318, 5000, 5044, 9090, 9093, 9095, 9411, 9600, 12345, 14268, 24224.
- Alloy bindet `/proc`, `/sys`, `/`, `/var/log`, `/etc/machine-id`, `/var/lib/docker`, `/var/run/docker.sock` und `/run/containerd/containerd.sock` des Hosts read-only ein und läuft im PID-Namespace des Hosts (`pid: host`). Fehlt einer der Pfade, startet der Container nicht. Unter Docker Desktop (macOS, Windows) gehören diese Pfade zur Linux-VM von Docker Desktop. Host-Metriken und Logs beschreiben dann diese VM und nicht den Rechner.
- Das Journal liest Alloy aus `/var/log/journal`. Ohne persistentes Journal (nur `/run/log/journal`) bleibt `{job="journal"}` leer.
- Für die Kubernetes-Anbindung müssen die Cluster-Nodes die Ports 3100, 4317 und 9090 des Hosts erreichen (siehe [kubernetes.md](kubernetes.md)).

---

## Sicherheit

Der Stack ist für ein lokales Netz oder einen Entwicklungsrechner gebaut und hat keine Zugangskontrolle:

- Grafana läuft mit anonymem Zugang in der Rolle `Admin` und ohne Login-Formular (`GF_AUTH_ANONYMOUS_ENABLED`, `GF_AUTH_ANONYMOUS_ORG_ROLE=Admin`, `GF_AUTH_DISABLE_LOGIN_FORM`). Wer Port 3000 erreicht, kann Datenquellen abfragen und Einstellungen ändern.
- Prometheus, Loki (`auth_enabled: false`), Tempo, Alertmanager, Alloy und Logstash prüfen keine Anmeldung. Jeder mit Netzzugang kann Daten lesen und, über Remote Write, Loki-Push, OTLP und die Logstash-Eingänge, auch Daten schreiben. Die Eingänge von Logstash nehmen Daten unverschlüsselt an.
- Docker veröffentlicht die Ports auf allen Netzwerkschnittstellen des Hosts. Docker trägt dafür eigene iptables-Regeln ein, die Regeln von `ufw` oder `firewalld` greifen für diese Ports nicht.
- Alloy hat Zugriff auf den Docker- und den containerd-Socket. Das `:ro` im Mount verhindert keine API-Aufrufe, Zugriff auf die Sockets entspricht Root-Rechten auf dem Host. Alloy läuft im Container außerdem als `root` und mit `pid: host`, sieht also alle Prozesse des Hosts. Beides braucht cAdvisor für die Container-Metriken.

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

### OTLP: Traces, Metriken und Logs

Anwendungen auf dem Host senden alle drei Signale an Alloy:

```
OTLP gRPC:    localhost:4317
OTLP HTTP:    localhost:4318
```

Alloy schickt Traces an Tempo, Metriken an Prometheus (`/api/v1/otlp`) und Logs an Loki (`/otlp`). Das Resource-Attribut `service.name` wird in Prometheus zum Label `job`, in Loki zum Label `service_name`. Trace-ID und Span-ID eines Log-Eintrags speichert Loki als Structured Metadata `trace_id` und `span_id`, Grafana verlinkt darüber auf den Trace.

Jaeger und Zipkin nimmt Tempo direkt an:

```
Jaeger HTTP:  localhost:14268
Zipkin:       localhost:9411
```

Container im Compose-Netz nutzen `alloy:4317` (gRPC) oder `alloy:4318` (HTTP).

### Eigene Anwendung anbinden

Die OpenTelemetry-SDKs und -Agents lesen ihre Einstellungen aus Umgebungsvariablen. Für eine Anwendung auf dem Host:

```bash
export OTEL_SERVICE_NAME=my-app
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
export OTEL_EXPORTER_OTLP_PROTOCOL=grpc
export OTEL_TRACES_EXPORTER=otlp
export OTEL_METRICS_EXPORTER=otlp
export OTEL_LOGS_EXPORTER=otlp
```

Läuft die Anwendung in einem Container und schreibt ihre Logs zusätzlich nach stdout, sammelt Alloy sie auch über den Docker-Socket ein. Jede Zeile steht dann zweimal in Loki. In dem Fall `OTEL_LOGS_EXPORTER=none` setzen oder die Konsolenausgabe abschalten. Dasselbe gilt für Metriken, wenn Prometheus die Anwendung zusätzlich über einen eigenen Job scrapt.

Für einen Container, der im selben Compose-Netz laufen soll, als eigener Service in `docker-compose.yaml` oder in einer zweiten Compose-Datei:

```yaml
services:
  my-app:
    image: my-app:latest
    environment:
      - OTEL_SERVICE_NAME=my-app
      - OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317
      - OTEL_EXPORTER_OTLP_PROTOCOL=grpc
      - OTEL_METRICS_EXPORTER=otlp
      - OTEL_LOGS_EXPORTER=none   # Logs kommen über stdout und den Docker-Socket
    networks:
      - lgtm

networks:
  lgtm:
    name: lgtm_default
    external: true
```

Der Block `networks` ist nur bei einer separaten Compose-Datei nötig. `lgtm_default` ist das Default-Netz dieses Stacks, der Name setzt sich aus dem Projektnamen (Verzeichnisname `lgtm`) und `_default` zusammen. `docker network ls` zeigt den tatsächlichen Namen.

Die Logs eines solchen Containers sammelt Alloy automatisch über den Docker-Socket ein, in Grafana unter `{container="<containername>"}` oder `{compose_service="my-app"}`.

### Metriken einer Anwendung

Metriken per OTLP brauchen keine Konfiguration, siehe oben. Daneben scrapt Prometheus die Jobs aus [shared/prometheus.yaml](shared/prometheus.yaml). Für eine Anwendung mit `/metrics`-Endpunkt im Compose-Netz einen Job ergänzen und Prometheus neu starten:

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

Alloy sammelt diese Logs ohne weitere Konfiguration ein:

| Quelle | Labels in Loki | Hinweis |
|---|---|---|
| Dateien in `/var/log`, deren Name auf `log` endet | `job="varlogs"`, `filename` | keine Unterverzeichnisse wie `/var/log/nginx/` |
| systemd-Journal des Hosts | `job="journal"`, `unit`, `host_name`, `level` | beim ersten Start höchstens die letzten 12 Stunden |
| alle Docker-Container | `container`, `compose_service`, `compose_project` | `level`, `trace_id` und `span_id` aus JSON- und logfmt-Zeilen als Structured Metadata |
| OTLP | `service_name` und weitere Resource-Attribute | siehe [OTLP](#otlp-traces-metriken-und-logs) |

Bei Docker-Logs erkennt Alloy JSON an einer öffnenden geschweiften Klammer am Zeilenanfang und logfmt an `level=` oder `lvl=`. Gesucht werden die Felder `level`, `lvl`, `severity` und `log.level` sowie `trace_id`, `traceId`, `traceID` und `trace.id`. Zeilen in anderen Formaten gehen unverändert durch.

Für eigene Log-Pfade [shared/config.alloy](shared/config.alloy) anpassen:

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

Grafana provisioniert beim Start diese Dashboards aus [shared/dashboards/](shared/dashboards/):

| Dashboard | Inhalt |
|---|---|
| LGTM Stack | Zustand aller Scrape-Targets, aktive Alerts, Eingang von Loki, Tempo, Prometheus und Logstash, Remote Write von Alloy, CPU und Speicher der Stack-Container |
| Services (RED) | Rate, Fehlerquote und p95-Latenz pro Service und Operation aus Tempos Span-Metriken, dazu Logs und langsame oder fehlerhafte Traces |
| Docker-Container | CPU, Speicher, Netz und Datenträger pro Container aus cAdvisor, dazu die Container-Logs |
| Node Exporter Full | Host-Metriken |
| Alertmanager | Zustand des Alertmanagers |

Die ersten drei erzeugt [scripts/build_dashboards.py](scripts/build_dashboards.py). Änderungen gehören in das Skript, danach `uv run scripts/build_dashboards.py` aufrufen. „Node Exporter Full“ und „Alertmanager“ sind importierte Community-Dashboards.

### Traces erkunden

1. http://localhost:3000 öffnen (kein Login erforderlich)
2. **Explore** → Datenquelle **Tempo** → Tab **Search** → **Run query**
3. Einen Trace auswählen um das Trace-Diagramm zu sehen
4. Tab **Service graph** für automatisch generierte Service-Maps (nach ~2 Minuten verfügbar)

### Logs erkunden

1. **Explore** → Datenquelle **Loki**
2. Label-Filter: `{job="varlogs"}` für Logdateien, `{job="journal"}` für das Journal, `{compose_service="alloy"}` für Docker-Logs
3. Mit LogQL filtern, z.B.: `{job="journal"} |= "error"` oder `{compose_service=~".+"} | level="error"`

### Metriken erkunden

1. **Explore** → Datenquelle **Prometheus**
2. Tempo-generierte Metriken z.B.: `rate(traces_spanmetrics_calls_total[5m])`
3. Host-Metriken von Alloy z.B.: `rate(node_cpu_seconds_total{mode!="idle"}[5m])`
4. Container-Metriken z.B.: `sum by (name) (rate(container_cpu_usage_seconds_total{name!=""}[5m]))`
5. Status aller Scrape-Targets: `up`

### Metrik Targets überprüfen
1. http://localhost:9090/targets öffnen

### Profile erkunden

**Drilldown → Profiles** in Grafana oder **Explore** → Datenquelle **Pyroscope**. Von Anfang an sind dort Alloy, Loki, Tempo, Prometheus und Pyroscope selbst zu sehen. Alloy holt die pprof-Profile der ersten vier, Pyroscope profiliert sich selbst.

Eigene Anwendungen schicken Profile mit einem Pyroscope-SDK oder dem Pyroscope-Java-Agent an `http://localhost:4040`, aus dem Compose-Netz an `http://pyroscope:4040`. Der Name der Anwendung muss zum `service.name` der Traces passen, damit Grafana vom Span zum Profil springen kann.

### Verknüpfungen zwischen den Signalen

[shared/grafana-datasources.yaml](shared/grafana-datasources.yaml) verbindet die Datenquellen miteinander:

| Von | Nach | Weg |
|---|---|---|
| Span (Tempo) | Logs (Loki) | gleicher `service_name`, Zeitfenster um den Span, Zeilen mit der Trace-ID |
| Span (Tempo) | Metriken (Prometheus) | Request-Rate, Fehlerrate und p95-Latenz des Service aus den Span-Metriken |
| Span (Tempo) | Profil (Pyroscope) | CPU-Profil desselben `service_name` |
| Logzeile (Loki) | Trace (Tempo) | Structured Metadata `trace_id` oder eine Trace-ID im Text der Zeile |
| Exemplar (Prometheus) | Trace (Tempo) | Label `traceID` in den Exemplars von Tempos Span-Metriken |

Exemplars erscheinen unter **Explore → Prometheus** als Punkte im Graph, wenn in den Query-Optionen **Exemplars** eingeschaltet ist. Prometheus speichert sie, weil es mit `--enable-feature=exemplar-storage` startet und Tempo sie mitschickt (`send_exemplars: true`).

Der Sprung von Span zu Logs findet nur Zeilen, deren `service_name` in Loki zum `service.name` des Traces passt. Bei OTLP-Logs ist das immer so. Für Docker-Logs setzt Loki `service_name` aus dem Containernamen, dann muss der Container so heißen wie der Service.

---

## Alerting

Prometheus und der Ruler von Loki werten Regeln aus und schicken ausgelöste Alerts an den Alertmanager.

### Mitgelieferte Regeln

[shared/prometheus-rules.yaml](shared/prometheus-rules.yaml) (Prometheus, PromQL):

| Alert | Bedingung |
|---|---|
| `TargetDown` | ein Scrape-Target ist seit 2 Minuten nicht erreichbar |
| `AlloyRemoteWriteFailing` | Alloy kann seit 5 Minuten keine Metriken an Prometheus schreiben |
| `LokiDiscardingSamples` | Loki verwirft seit 5 Minuten Logzeilen, etwa wegen Rate-Limits |
| `LogstashDown` | der Logstash-Exporter erreicht die Monitoring-API von Logstash nicht |
| `HostDiskSpaceLow` | weniger als 10 % frei auf einem beschreibbaren Dateisystem des Hosts |
| `HostMemoryLow` | weniger als 10 % Arbeitsspeicher verfügbar |
| `HostHighCpuLoad` | CPU seit 15 Minuten über 90 % |
| `ContainerHighMemory` | ein Container nutzt über 90 % seines Speicherlimits |
| `SpanErrorRateHigh` | mehr als 5 % fehlerhafte Spans bei einem Service |

[config/loki-rules/alerts.yaml](config/loki-rules/alerts.yaml) (Loki-Ruler, LogQL):

| Alert | Bedingung |
|---|---|
| `HighErrorLogRate` | mehr als 50 Fehlerzeilen in 5 Minuten bei einem `service_name` |
| `HostOomKill` | der Kernel meldet im Journal einen OOM-Kill |

Die Schwellwerte sind Startwerte für einen einzelnen Host.

### Eigene Regeln

Neue Prometheus-Regeln kommen als weitere Gruppe in `shared/prometheus-rules.yaml`, Loki-Regeln als weitere Datei in `config/loki-rules/`. Vorher prüfen:

```bash
uv run scripts/tests.py --only static
```

Geänderte Regeln wirken nach `docker compose restart prometheus` bzw. `docker compose restart loki`. Ein Beispiel für eine Prometheus-Regel:

```yaml
  - name: my-app
    rules:
      - alert: MyAppSlow
        expr: histogram_quantile(0.95, sum by (le) (rate(traces_spanmetrics_latency_bucket{service="my-app"}[5m]))) > 1
        for: 10m
        labels:
          severity: warning
        annotations:
          summary: "my-app antwortet langsam (p95 {{ $value | humanizeDuration }})"
```

### Alertmanager konfigurieren

[config/alertmanager.yaml](config/alertmanager.yaml) schickt alle Alerts an den Receiver `null` ohne Ziel. Alertmanager zeigt sie dann nur an und verschickt nichts. In der Datei stehen auskommentiert ein Webhook- und ein E-Mail-Receiver sowie eine Route für `severity="critical"`. Zum Einschalten die Kommentarzeichen entfernen, die Adressen eintragen, den Receiver unter `route.receiver` oder in der Route setzen und Alertmanager neu starten:

```bash
docker compose exec alertmanager amtool check-config /etc/alertmanager/alertmanager.yaml
docker compose restart alertmanager
```

Die übrigen Einstellungen beschreibt [config/config.md](config/config.md#alertmanageryaml).

### Alert-Status prüfen

- Regeln und aktive Alerts von Prometheus: http://localhost:9090/alerts
- Regeln von Loki: http://localhost:3100/prometheus/api/v1/rules
- Routing und Silences: http://localhost:9093, in Grafana unter **Alerting** mit der Datenquelle **Alertmanager**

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
│   ├── loki-config.yaml        # Loki Storage, Schema, Pattern Ingester, Ruler
│   ├── loki-rules/alerts.yaml  # Alert-Regeln für den Loki-Ruler (LogQL)
│   ├── logstash.conf           # Logstash-Pipeline: Filebeat, Logback, Fluentd → Loki
│   ├── logstash-exporter.yml   # Ziel und Port des Logstash-Exporters
│   └── tempo.yaml              # Tempo Distributor, Ingester, Metrics Generator
├── shared/                     # Erklärung: shared/shared.md
│   ├── config.alloy            # Alloy Pipeline (OTLP, Logs, Journal, Docker, Host- und Container-Metriken, Profile)
│   ├── dashboards/             # Grafana Dashboard-Provisioning (dashboards.yaml) + Dashboard JSONs
│   ├── grafana-datasources.yaml# Grafana Datasource-Provisioning mit Verknüpfungen
│   ├── prometheus.yaml         # Prometheus Scrape-Config, OTLP-Eingang
│   └── prometheus-rules.yaml   # Alert-Regeln für Prometheus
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
│   ├── build_dashboards.py     # erzeugt die Dashboards LGTM Stack, Services und Docker-Container
│   ├── logstash_pipelines.py   # zeigt geladene und genutzte Logstash-Pipelines
│   ├── testdata.py             # schickt Test-Logs an alle Logstash-Eingänge
│   └── tests.py                # prüft Konfiguration, Erreichbarkeit und Datenfluss des Stacks
├── ca/
│   └── ca.pem                  # Homelab-Root-CA für Prometheus per TLS
├── kubernetes.md               # Anbindung eines Kubernetes-Clusters
├── troubleshooting-*.md        # Runbooks für Alloy, Grafana, Loki, Prometheus, Tempo
├── update.sh                   # sucht neue Image-Versionen für docker-compose.yaml
└── docker-compose.yaml
```

---

## Updates

Alle Images sind in [docker-compose.yaml](docker-compose.yaml) auf eine feste Version gesetzt. Neue Versionen findet [update.sh](update.sh):

```bash
./update.sh            # neue Tags anzeigen
./update.sh --apply    # neue Tags in docker-compose.yaml eintragen
```

Das Skript fragt Docker Hub und ghcr.io ab und berücksichtigt nur Tags mit demselben Präfix (`v`), gleich vielen Versionsteilen und demselben Suffix wie der aktuelle Tag. Auf `1.38.0-glibc` folgt also `1.39.0-glibc`, nicht `1.39.0` oder `latest`.

So hebt man eine Version an:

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

## Tests

[scripts/tests.py](scripts/tests.py) prüft den Stack in drei Stufen:

| Stufe | Prüfungen |
|---|---|
| `static` | `docker compose config`, `promtool check config` mit Regeln, `amtool check-config`, `loki -verify-config` mit Regeln, `alloy fmt`, Dashboard-JSON. Die Werkzeuge laufen in den Images aus `docker-compose.yaml`, es läuft nichts dauerhaft. |
| `availability` | Ready-Endpunkte, alle Scrape-Targets `up`, Auswertung der Alert-Regeln in Prometheus und Loki, Datenquellen und Verknüpfungen in Grafana, alle PromQL-Abfragen der Dashboards |
| `dataflow` | Traces, Metriken und Logs per OTLP an Alloy und zurück aus Tempo, Prometheus und Loki, Span-Metriken, Test-Logs über alle Logstash-Eingänge, Logstash-Exporter, Docker-Logs mit `level`, Journal, Host- und Container-Metriken, Profile in Pyroscope |

```bash
uv run scripts/tests.py                       # laufenden Stack prüfen
uv run scripts/tests.py --only static         # nur die Konfiguration prüfen, ohne laufenden Stack
uv run scripts/tests.py --isolated            # eigenen Test-Stack starten, prüfen und löschen
uv run scripts/tests.py --isolated --keep     # Test-Stack danach laufen lassen
```

`--isolated` startet das Compose-Projekt `lgtm-test`. Alle Host-Ports liegen dort auf `127.0.0.1` und sind um 20000 verschoben (Grafana unter http://localhost:23000), feste Containernamen entfallen. Der eigentliche Stack kann also gleichzeitig laufen. Am Ende löscht das Skript die Container und Volumes von `lgtm-test`. `--port-offset` prüft einen Stack mit anderer Verschiebung.

Bei der Prüfung des laufenden Stacks schreibt das Skript Testdaten hinein, nämlich einen Trace, eine Metrik `lgtm_tests_checks_total` und eine Logzeile unter `service.name=lgtm-tests-<zufall>` sowie je fünf Events der erfundenen Services aus `testdata.py` über Logstash. Der Exit-Code ist 1, wenn eine Prüfung fehlschlägt. Fehlt das Journal, gibt es nur eine Warnung.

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
