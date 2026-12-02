# Gemeinsame Konfiguration in shared/

Diese Datei erklärt die Dateien im Verzeichnis `shared/`, also die Prometheus-Konfiguration, die Alloy-Pipeline, die Grafana-Datenquellen und die provisionierten Dashboards. Sie beschreibt außerdem, welche Teile des Repos (Docker Compose, Kubernetes-Manifeste, Helm-Chart) diese Dateien nutzen.

## Inhalt

| Datei | Inhalt | Eingebunden in `docker-compose.yaml` als |
|---|---|---|
| `prometheus.yaml` | Scrape-Jobs und Alertmanager-Ziel für Prometheus | `/etc/prometheus.yaml` im Service `prometheus` |
| `config.alloy` | Alloy-Pipeline für Traces, Host-Metriken, Host-Logs und Docker-Logs | `/etc/alloy/config.alloy` im Service `alloy` |
| `grafana-datasources.yaml` | Datenquellen Prometheus, Tempo und Loki | `/etc/grafana/provisioning/datasources/datasources.yaml` im Service `grafana` |
| `dashboards/dashboards.yaml` | Dashboard-Provider für Grafana | Verzeichnis `dashboards/` als `/etc/grafana/provisioning/dashboards` im Service `grafana` |
| `dashboards/node-exporter.json` | Dashboard „Node Exporter Full“ | wie oben |
| `dashboards/alertmanager.json` | Dashboard „Alertmanager“ | wie oben |

Alle Bind-Mounts sind beschreibbar eingebunden, nicht read-only. Eine Änderung an einer Datei in `shared/` wirkt nach einem Neustart des jeweiligen Containers, zum Beispiel mit `docker compose restart alloy`. Grafana liest geänderte Dashboard-Dateien auch ohne Neustart (siehe unten).

## Wer die Dateien nutzt

Nur Docker Compose bindet die Dateien aus `shared/` ein. Die Kubernetes-Manifeste unter `kubernetes/` und das Helm-Chart unter `helm/alloy-lgtm/` verweisen nicht auf `shared/`.

| Teil des Repos | Nutzung von `shared/` |
|---|---|
| `docker-compose.yaml` | bindet alle vier Einträge direkt ein |
| `kubernetes/` | eigene Alloy-Pipeline in `configmap.yaml` und `configmap-with-istio.yaml`, kein Bezug auf `shared/` |
| `helm/alloy-lgtm/` | eigene Alloy-Pipeline in `templates/configmap.yaml`, kein Bezug auf `shared/` |

Kubernetes und Helm hängen trotzdem vom Compose-Stack ab. Die Alloy-Pods im Cluster schicken Logs an Loki auf Port 3100, Metriken per Remote Write an Prometheus auf Port 9090 und Traces per OTLP an Tempo auf Port 4317 des LGTM-Hosts. Im Manifest steht dafür der Platzhalter `<LGTM-HOST>`, im Helm-Chart der Value `lgtmHost`. In Grafana erscheinen diese Daten über dieselben Datenquellen aus `grafana-datasources.yaml`. Die Kubernetes-Targets tauchen nicht unter `/targets` in Prometheus auf, weil sie per Remote Write ankommen und nicht über einen Job aus `prometheus.yaml`.

Die Alloy-Pipeline für Kubernetes ist eine eigene Datei mit eigenem Aufbau. Sie liest Pod-Logs über die Kubernetes-API und scrapt kubelet und cAdvisor. Eine Änderung an `shared/config.alloy` ändert am Cluster nichts.

## prometheus.yaml

Prometheus scrapt alle 15 Sekunden und wertet Regeln alle 15 Sekunden aus. Alerts schickt es an `alertmanager:9093`. Regeldateien (`rule_files`) sind nicht eingetragen, der Abschnitt „Alerting“ in der README zeigt, wie man eine Datei `config/alerts.yaml` ergänzt.

| Job | Target | Metriken |
|---|---|---|
| `prometheus` | `localhost:9090` | Prometheus selbst |
| `tempo` | `tempo:3200` | interne Metriken von Tempo |
| `loki` | `loki:3100` | interne Metriken von Loki |
| `alloy` | `alloy:12345` | interne Metriken von Alloy |
| `alertmanager` | `alertmanager:9093` | interne Metriken des Alertmanagers |

Die Startparameter stehen nicht in dieser Datei, sondern in `docker-compose.yaml`. `--web.enable-remote-write-receiver` nimmt Remote Write von Tempo (Metrics Generator), von Alloy (Host-Metriken) und von den Alloy-Pods im Cluster an. `--enable-feature=exemplar-storage` schaltet die Speicherung von Exemplars ein. Native Histogramme, die per Remote Write ankommen, speichert Prometheus 3.16 ohne eigenes Flag.

## config.alloy

Die Pipeline hat vier Teile:

| Teil | Komponenten | Ziel |
|---|---|---|
| Traces | `otelcol.receiver.otlp` auf `0.0.0.0:4317` (gRPC) und `0.0.0.0:4318` (HTTP), `otelcol.exporter.otlp` | Tempo auf `tempo:4317` ohne TLS |
| Host-Metriken | `prometheus.exporter.unix "host"`, `prometheus.scrape "host_metrics"`, `prometheus.remote_write` | Prometheus auf `http://prometheus:9090/api/v1/write` |
| Host-Logs | `local.file_match` für `/var/log/*log` mit dem Label `job="varlogs"`, `loki.source.file` | Loki auf `http://loki:3100/loki/api/v1/push` |
| Docker-Logs | `discovery.docker` und `loki.source.docker` über `/var/run/docker.sock`, Label `container` aus dem Containernamen ohne führenden `/` | Loki wie oben |

Der Unix-Exporter liest `/host/proc`, `/host/sys` und `/host/root`. `docker-compose.yaml` bindet dafür `/proc`, `/sys` und `/` des Hosts read-only ein, damit die Metriken den Host beschreiben und nicht den Alloy-Container. Dazu kommen `/var/log` und der Docker-Socket, ebenfalls read-only.

In `docker-compose.yaml` veröffentlicht der Service `alloy` nur Port 12345 für die Alloy-Oberfläche. Die Ports 4317 und 4318 auf dem Host gehören zum Service `tempo`. OTLP-Daten, die von außen an `localhost:4317` gehen, landen deshalb direkt bei Tempo. Der OTLP-Empfänger in `config.alloy` ist nur innerhalb des Compose-Netzes unter `alloy:4317` und `alloy:4318` erreichbar.

## grafana-datasources.yaml

| Name | Typ | UID | URL | Standard |
|---|---|---|---|---|
| Prometheus | `prometheus` | `prometheus` | `http://prometheus:9090` | nein |
| Tempo | `tempo` | `tempo` | `http://tempo:3200` | ja |
| Loki | `loki` | `loki` | `http://loki:3100` | nein |

Alle drei Datenquellen nutzen `access: proxy`, also stellt der Grafana-Server die Anfragen, und lassen sich in der Oberfläche nicht bearbeiten (`editable: false`). Tempo verweist mit `serviceMap.datasourceUid: prometheus` auf Prometheus. Daraus baut Grafana den Service Graph aus den Metriken, die der Metrics Generator von Tempo schreibt. `streamingEnabled.search: true` schaltet Streaming für die Trace-Suche ein.

## dashboards/

`dashboards.yaml` definiert den Provider `default` vom Typ `file`. Er liest alle Dashboards aus `/etc/grafana/provisioning/dashboards`, also aus dem Verzeichnis, in dem auch `dashboards.yaml` selbst liegt.

| Einstellung | Wert | Wirkung |
|---|---|---|
| `updateIntervalSeconds` | `30` | Grafana prüft alle 30 Sekunden, ob sich eine Datei geändert hat |
| `allowUiUpdates` | `false` | Änderungen in der Oberfläche lassen sich nicht speichern |
| `disableDeletion` | `false` | provisionierte Dashboards lassen sich in der Oberfläche löschen |
| `foldersFromFilesStructure` | `false` | Unterverzeichnisse werden nicht zu Grafana-Ordnern |

Änderungen gehören deshalb in die JSON-Dateien. Ein neues Dashboard legt man als JSON-Datei in `shared/dashboards/` ab, Grafana lädt es spätestens nach 30 Sekunden.

| Datei | Titel | UID | Variablen | Datenquelle der Metriken |
|---|---|---|---|---|
| `node-exporter.json` | Node Exporter Full | `rYdddlPWk` | `ds_prometheus`, `job`, `nodename`, `node` | Host-Metriken des Unix-Exporters aus `config.alloy` |
| `alertmanager.json` | Alertmanager | `eea-9_sik` | `datasource`, `instance` | Job `alertmanager` aus `prometheus.yaml` |

„Node Exporter Full“ hat 31 Panels, die Variablen `job`, `nodename` und `node` lesen ihre Werte aus `node_uname_info`. „Alertmanager“ hat 18 Panels, die Variable `instance` liest ihre Werte aus `alertmanager_build_info`.
