# Gemeinsame Konfiguration in shared/

Diese Datei erklärt die Dateien im Verzeichnis `shared/`, also die Prometheus-Konfiguration mit ihren Alert-Regeln, die Alloy-Pipeline, die Grafana-Datenquellen und die provisionierten Dashboards. Sie beschreibt außerdem, welche Teile des Repos (Docker Compose, Kubernetes-Manifeste, Helm-Chart) diese Dateien nutzen.

## Inhalt

| Datei | Inhalt | Eingebunden in `docker-compose.yaml` als |
|---|---|---|
| `prometheus.yaml` | Scrape-Jobs, Regeldatei, OTLP-Einstellungen und Alertmanager-Ziel für Prometheus | `/etc/prometheus/prometheus.yaml` im Service `prometheus` |
| `prometheus-rules.yaml` | Alert-Regeln für Prometheus | `/etc/prometheus/rules.yaml` im Service `prometheus` |
| `config.alloy` | Alloy-Pipeline für OTLP, Host- und Container-Metriken, Logdateien, Journal, Docker-Logs und Profile | `/etc/alloy/config.alloy` im Service `alloy` |
| `grafana-datasources.yaml` | Datenquellen Prometheus, Tempo, Loki, Pyroscope und Alertmanager mit ihren Verknüpfungen | `/etc/grafana/provisioning/datasources/datasources.yaml` im Service `grafana` |
| `dashboards/dashboards.yaml` | Dashboard-Provider für Grafana | Verzeichnis `dashboards/` als `/etc/grafana/provisioning/dashboards` im Service `grafana` |
| `dashboards/node-exporter.json` | Dashboard „Node Exporter Full“ | wie oben |
| `dashboards/alertmanager.json` | Dashboard „Alertmanager“ | wie oben |
| `dashboards/lgtm-stack.json`, `services.json`, `containers.json` | Dashboards „LGTM Stack“, „Services (RED)“, „Docker-Container“ | wie oben |

Alle Bind-Mounts sind read-only eingebunden. Eine Änderung an einer Datei in `shared/` wirkt nach einem Neustart des jeweiligen Containers, zum Beispiel mit `docker compose restart alloy`. Grafana liest geänderte Dashboard-Dateien auch ohne Neustart (siehe unten).

## Wer die Dateien nutzt

Nur Docker Compose bindet die Dateien aus `shared/` ein. Die Kubernetes-Manifeste unter `kubernetes/` und das Helm-Chart unter `helm/alloy-lgtm/` verweisen nicht auf `shared/`.

| Teil des Repos | Nutzung von `shared/` |
|---|---|
| `docker-compose.yaml` | bindet alle Einträge direkt ein |
| `kubernetes/` | eigene Alloy-Pipeline in `configmap.yaml` und `configmap-with-istio.yaml`, kein Bezug auf `shared/` |
| `helm/alloy-lgtm/` | eigene Alloy-Pipeline in `templates/configmap.yaml`, kein Bezug auf `shared/` |

Kubernetes und Helm hängen trotzdem vom Compose-Stack ab. Die Alloy-Pods im Cluster schicken Logs an Loki auf Port 3100, Metriken per Remote Write an Prometheus auf Port 9090 und Traces per OTLP an Port 4317 des LGTM-Hosts. Dort nimmt Alloy aus dem Compose-Stack sie an und leitet sie an Tempo weiter. Im Manifest steht dafür der Platzhalter `<LGTM-HOST>`, im Helm-Chart der Value `lgtmHost`. In Grafana erscheinen diese Daten über dieselben Datenquellen aus `grafana-datasources.yaml`. Die Kubernetes-Targets tauchen nicht unter `/targets` in Prometheus auf, weil sie per Remote Write ankommen und nicht über einen Job aus `prometheus.yaml`.

Die Alloy-Pipeline für Kubernetes ist eine eigene Datei mit eigenem Aufbau. Sie liest Pod-Logs über die Kubernetes-API und scrapt kubelet und cAdvisor. Eine Änderung an `shared/config.alloy` ändert am Cluster nichts.

## prometheus.yaml

Prometheus scrapt alle 15 Sekunden und wertet Regeln alle 15 Sekunden aus. Die Regeln stehen in `/etc/prometheus/rules.yaml`, also in `prometheus-rules.yaml`. Alerts schickt Prometheus an `alertmanager:9093`.

| Job | Target | Metriken |
|---|---|---|
| `prometheus` | `localhost:9090` | Prometheus selbst |
| `tempo` | `tempo:3200` | interne Metriken von Tempo |
| `loki` | `loki:3100` | interne Metriken von Loki |
| `alloy` | `alloy:12345` | interne Metriken von Alloy |
| `alertmanager` | `alertmanager:9093` | interne Metriken des Alertmanagers |
| `grafana` | `grafana:3000` | interne Metriken von Grafana |
| `pyroscope` | `pyroscope:4040` | interne Metriken von Pyroscope |
| `logstash` | `logstash-exporter:9198` | Logstash über den Exporter, siehe [config/config.md](../config/config.md#logstash-exporteryml) |

Host- und Container-Metriken stehen nicht in der Liste. Alloy scrapt sie selbst und schreibt sie per Remote Write, unter `up` erscheinen sie als `integrations/unix` und `integrations/cadvisor`.

| Bereich | Einstellung | Wirkung |
|---|---|---|
| `otlp.promote_resource_attributes` | `service.name`, `service.namespace`, `deployment.environment.name` | Diese Resource-Attribute von OTLP-Metriken werden zu Labels (`service_name` usw.). Aus `service.namespace` und `service.name` bildet Prometheus außerdem `job`, aus `service.instance.id` das Label `instance`. Die übrigen Attribute landen in der Serie `target_info`. |
| `storage.tsdb.out_of_order_time_window` | `30m` | OTLP-Sender schicken gebündelt und teils verspätet. Samples, die bis zu 30 Minuten älter als die neuesten sind, nimmt Prometheus noch an. |

Die Startparameter stehen nicht in dieser Datei, sondern in `docker-compose.yaml`:

| Flag | Wirkung |
|---|---|
| `--storage.tsdb.retention.time=15d` | Metriken bleiben 15 Tage |
| `--web.enable-remote-write-receiver` | nimmt Remote Write von Tempo (Metrics Generator), von Alloy und von den Alloy-Pods im Cluster an |
| `--web.enable-otlp-receiver` | nimmt OTLP-Metriken unter `/api/v1/otlp/v1/metrics` an, Alloy schickt sie dorthin |
| `--enable-feature=exemplar-storage` | speichert Exemplars |

Native Histogramme, die per Remote Write ankommen, speichert Prometheus 3.16 ohne eigenes Flag.

## prometheus-rules.yaml

Vier Gruppen: `stack` (Targets, Remote Write von Alloy, verworfene Logzeilen in Loki, Logstash), `host` (Plattenplatz, Speicher, CPU), `container` (Speicherlimit) und `traces` (Fehlerquote aus Span-Metriken). Die einzelnen Alerts listet die [README](../readme.md#mitgelieferte-regeln).

## config.alloy

Die Pipeline hat diese Teile:

| Teil | Komponenten | Ziel |
|---|---|---|
| OTLP | `otelcol.receiver.otlp` auf `0.0.0.0:4317` (gRPC) und `0.0.0.0:4318` (HTTP), `otelcol.processor.batch` | Traces mit `otelcol.exporter.otlp` an `tempo:4317`, Metriken mit `otelcol.exporter.otlphttp` an `http://prometheus:9090/api/v1/otlp`, Logs mit `otelcol.exporter.otlphttp` an `http://loki:3100/otlp` |
| Host-Metriken | `prometheus.exporter.unix "host"`, `prometheus.scrape "host_metrics"` | Prometheus per Remote Write an `http://prometheus:9090/api/v1/write` |
| Container-Metriken | `prometheus.exporter.cadvisor "docker"`, `prometheus.scrape "cadvisor"` | Prometheus wie oben |
| Logdateien | `local.file_match` für `/var/log/*log` mit dem Label `job="varlogs"`, `loki.source.file` | Loki auf `http://loki:3100/loki/api/v1/push` |
| Journal | `loki.source.journal` für `/var/log/journal`, `loki.relabel "journal"` | Loki wie oben |
| Docker-Logs | `discovery.docker`, `discovery.relabel`, `loki.source.docker`, `loki.process "docker_logs"` | Loki wie oben |
| Profile | `pyroscope.scrape "stack"`, `pyroscope.write` | Pyroscope auf `http://pyroscope:4040` |

Der Unix-Exporter liest `/host/proc`, `/sys` und `/host/root`. `docker-compose.yaml` bindet dafür `/proc`, `/sys` und `/` des Hosts read-only ein, damit die Metriken den Host beschreiben und nicht den Alloy-Container.

cAdvisor braucht zusätzlich den Docker-Socket, den containerd-Socket, `/var/lib/docker` und den PID-Namespace des Hosts (`pid: host`). Ohne containerd-Socket findet cAdvisor keine Docker-Container, ohne `/var/lib/docker` fehlen die Dateisystem-Werte, ohne `pid: host` die Netzwerkzähler.

Das Journal liest Alloy beim ersten Start höchstens 12 Stunden zurück (`max_age`). Aus den Journal-Feldern werden die Labels `unit` (systemd-Unit), `host_name` und `level` (Priorität als Wort, etwa `err` oder `info`), dazu kommt `job="journal"`.

Docker-Logs bekommen die Labels `container` (Containername ohne führenden `/`), `compose_service` und `compose_project` aus den Labels, die Docker Compose an seine Container hängt. `loki.process "docker_logs"` liest JSON-Zeilen mit `stage.json` und logfmt-Zeilen mit `stage.logfmt` und schreibt `level`, `trace_id` und `span_id` als Structured Metadata. Welche Feldnamen es erkennt, steht in der [README](../readme.md#logs).

`pyroscope.scrape "stack"` holt die pprof-Endpunkte von Alloy, Loki, Tempo und Prometheus. Pyroscope selbst fehlt in der Liste, weil es sich selbst profiliert. Ein zweiter CPU-Profiler auf demselben Prozess schlägt mit `cpu profiling already in use` fehl.

## grafana-datasources.yaml

| Name | Typ | UID | URL | Standard |
|---|---|---|---|---|
| Prometheus | `prometheus` | `prometheus` | `http://prometheus:9090` | nein |
| Tempo | `tempo` | `tempo` | `http://tempo:3200` | ja |
| Loki | `loki` | `loki` | `http://loki:3100` | nein |
| Pyroscope | `grafana-pyroscope-datasource` | `pyroscope` | `http://pyroscope:4040` | nein |
| Alertmanager | `alertmanager` | `alertmanager` | `http://alertmanager:9093` | nein |

Alle Datenquellen nutzen `access: proxy`, also stellt der Grafana-Server die Anfragen, und lassen sich in der Oberfläche nicht bearbeiten (`editable: false`). Tempo verweist mit `serviceMap.datasourceUid: prometheus` auf Prometheus. Daraus baut Grafana den Service Graph aus den Metriken, die der Metrics Generator von Tempo schreibt. `streamingEnabled.search: true` schaltet Streaming für die Trace-Suche ein.

Die Verknüpfungen zwischen den Signalen stehen unter `jsonData`:

| Datenquelle | Schlüssel | Wirkung |
|---|---|---|
| Prometheus | `exemplarTraceIdDestinations` | Exemplars mit dem Label `traceID` verlinken auf Tempo |
| Tempo | `tracesToLogsV2` | Span → Loki: Stream mit `service_name` = `service.name` des Spans, ±5 Minuten, gefiltert auf die Trace-ID |
| Tempo | `tracesToMetrics` | Span → Prometheus: Request-Rate, Fehlerrate und p95-Latenz aus `traces_spanmetrics_*`, `service` = `service.name` |
| Tempo | `tracesToProfiles` | Span → Pyroscope: CPU-Profil (`process_cpu`) mit `service_name` = `service.name` |
| Tempo | `lokiSearch`, `nodeGraph` | Loki-Suche im Tempo-Editor, Knotengraph in der Trace-Ansicht |
| Loki | `derivedFields` | Logzeile → Tempo: über die Structured Metadata `trace_id` und über eine Trace-ID im Text (`trace_id=…`, `traceID=…`, `"traceId":"…"`) |

Grafana ersetzt in Provisioning-Dateien `$NAME` und `${NAME}` durch Umgebungsvariablen. Grafana-eigene Variablen wie `$__tags` oder `${__value.raw}` stehen deshalb als `$$__tags` und `$${__value.raw}` in der Datei, sonst wären sie nach dem Laden leer. `scripts/tests.py` prüft das.

Die Alertmanager-Datenquelle nutzt `implementation: prometheus`, also die API eines Prometheus-Alertmanagers. In Grafana erscheint sie unter **Alerting** mit Alerts und Silences. `handleGrafanaManagedAlerts: false` heißt, dass Grafana seine eigenen Alerts nicht an diesen Alertmanager schickt.

## dashboards/

`dashboards.yaml` definiert den Provider `default` vom Typ `file`. Er liest alle Dashboards aus `/etc/grafana/provisioning/dashboards`, also aus dem Verzeichnis, in dem auch `dashboards.yaml` selbst liegt.

| Einstellung | Wert | Wirkung |
|---|---|---|
| `updateIntervalSeconds` | `30` | Grafana prüft alle 30 Sekunden, ob sich eine Datei geändert hat |
| `allowUiUpdates` | `false` | Änderungen in der Oberfläche lassen sich nicht speichern |
| `disableDeletion` | `false` | provisionierte Dashboards lassen sich in der Oberfläche löschen |
| `foldersFromFilesStructure` | `false` | Unterverzeichnisse werden nicht zu Grafana-Ordnern |

Änderungen gehören deshalb in die JSON-Dateien, bei den drei erzeugten Dashboards in `scripts/build_dashboards.py`. Ein neues Dashboard legt man als JSON-Datei in `shared/dashboards/` ab, Grafana lädt es spätestens nach 30 Sekunden.

| Datei | Titel | UID | Variablen | Datenquelle der Metriken |
|---|---|---|---|---|
| `node-exporter.json` | Node Exporter Full | `rYdddlPWk` | `ds_prometheus`, `job`, `nodename`, `node` | Host-Metriken des Unix-Exporters aus `config.alloy` |
| `alertmanager.json` | Alertmanager | `eea-9_sik` | `datasource`, `instance` | Job `alertmanager` aus `prometheus.yaml` |
| `lgtm-stack.json` | LGTM Stack | `lgtm-stack` | `project` (Compose-Projekt) | `up`, `ALERTS`, interne Metriken von Loki, Tempo, Prometheus und Alloy, Logstash-Exporter, cAdvisor |
| `services.json` | Services (RED) | `lgtm-services` | `service` | Span-Metriken von Tempo, dazu Loki und Tempo direkt |
| `containers.json` | Docker-Container | `lgtm-containers` | `container` | cAdvisor aus `config.alloy`, dazu Loki |

„Node Exporter Full“ hat 31 Panels, die Variablen `job`, `nodename` und `node` lesen ihre Werte aus `node_uname_info`. „Alertmanager“ hat 18 Panels, die Variable `instance` liest ihre Werte aus `alertmanager_build_info`.

`lgtm-stack.json`, `services.json` und `containers.json` erzeugt `uv run scripts/build_dashboards.py`. Die Datenquellen sind dort fest auf die UIDs `prometheus`, `loki` und `tempo` gesetzt, nicht als Variable.
