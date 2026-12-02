# Konfiguration in config/

Diese Datei erklärt die Konfiguration von Loki, Tempo, Alertmanager und Logstash im Verzeichnis `config/`. Die Dateien für Prometheus, Alloy und Grafana liegen in `shared/` und sind in [shared/shared.md](../shared/shared.md) beschrieben.

## Inhalt

| Datei | Dienst | Eingebunden in `docker-compose.yaml` als |
|---|---|---|
| `loki-config.yaml` | Loki | ganzes Verzeichnis `config/` als `/mnt/config`, Loki startet mit `-config.file=/mnt/config/loki-config.yaml` |
| `tempo.yaml` | Tempo | `/etc/tempo.yaml` |
| `alertmanager.yaml` | Alertmanager | `/etc/alertmanager/alertmanager.yaml` |
| `logstash.conf` | Logstash | `/usr/share/logstash/pipeline/logstash.conf` (read-only) |

Loki sieht durch den Verzeichnis-Mount auch `tempo.yaml`, `alertmanager.yaml` und `logstash.conf`, liest aber nur seine eigene Datei. Änderungen wirken nach einem Neustart des Containers, zum Beispiel mit `docker compose restart loki`.

## Aufbewahrung

Die drei Speicher halten Daten unterschiedlich lange:

| Daten | Dauer | Einstellung |
|---|---|---|
| Logs (Loki) | 7 Tage | `limits_config.retention_period: 7d`, der Compactor löscht (`compactor.retention_enabled: true`) |
| Traces (Tempo) | 24 Stunden | `compactor.compaction.block_retention: 24h` |
| Metriken (Prometheus) | 15 Tage | keine Einstellung, Prometheus nutzt seinen Default |

Die Metriken, die Tempo aus Traces erzeugt (Span Metrics, Service Graphs), liegen in Prometheus und bleiben deshalb 15 Tage erhalten, auch wenn die Traces selbst nach 24 Stunden weg sind. Wer die Prometheus-Aufbewahrung ändern will, ergänzt in `docker-compose.yaml` beim Service `prometheus` das Flag `--storage.tsdb.retention.time`, zum Beispiel `--storage.tsdb.retention.time=30d`.

## loki-config.yaml

Loki läuft als einzelner Prozess mit allen Komponenten und speichert alles im Volume `loki-data` unter `/loki`.

| Bereich | Einstellung | Wirkung |
|---|---|---|
| `auth_enabled` | `false` | keine Mandanten, kein `X-Scope-OrgID`-Header nötig, jeder Client mit Netzzugang kann schreiben und lesen |
| `server` | HTTP `3100`, gRPC `9096` | nur Port 3100 ist auf dem Host veröffentlicht |
| `common.storage` | `filesystem` unter `/loki/chunks` und `/loki/rules` | keine Objektspeicher-Anbindung |
| `common.replication_factor`, `ring.kvstore` | `1`, `inmemory` | eine Instanz, kein Cluster |
| `query_range.results_cache` | eingebetteter Cache, 100 MB | Loki cached Abfrageergebnisse im Prozess |
| `schema_config` | `tsdb`, Schema `v13`, Index-Periode 24 h, gültig ab 2020-10-24 | aktuelles Schema für Loki 3.x |
| `limits_config.retention_period` | `7d` | siehe [Aufbewahrung](#aufbewahrung) |
| `limits_config.metric_aggregation_enabled` | `true` | Voraussetzung für die Metrik-Aggregation des Pattern Ingesters |
| `pattern_ingester` | aktiviert, schreibt Aggregationen an `localhost:3100` | erkennt Log-Muster, Grafana zeigt sie in der App „Logs Drilldown“ an |
| `ruler.alertmanager_url` | `http://alertmanager:9093` | Ziel für Alerts aus Loki-Regeln, Regeldateien gibt es bisher nicht |
| `frontend.encoding` | `protobuf` | Loki kodiert Abfrageergebnisse intern als Protobuf statt JSON |

Die Limits für Ingestion-Rate und Streams stehen nicht in der Datei, Loki nutzt dort seine Defaults. Welche Limits bei Fehlern greifen, beschreibt [troubleshooting-loki.md](../troubleshooting-loki.md).

Der Abschnitt `analytics` ist auskommentiert. Loki schickt deshalb anonyme Nutzungsstatistiken an `stats.grafana.org`. Wer das nicht will, entfernt die Kommentarzeichen vor `analytics:` und `reporting_enabled: false`.

## tempo.yaml

Tempo speichert Traces lokal im Volume `tempo-data` unter `/var/tempo`. Der Hilfscontainer `init` setzt vor dem Start den Besitzer des Volumes auf `10001:10001`, weil Tempo als dieser User läuft und Docker das Volume als `root` anlegt.

### Empfänger

Der Distributor nimmt Traces über mehrere Protokolle an. `docker-compose.yaml` veröffentlicht davon nur einen Teil auf dem Host.

| Protokoll | Port im Container | auf dem Host veröffentlicht |
|---|---|---|
| OTLP gRPC | 4317 | ja |
| OTLP HTTP | 4318 | ja |
| Jaeger Thrift HTTP | 14268 | ja |
| Jaeger gRPC | 14250 | nein |
| Jaeger Thrift binary | 6832 | nein |
| Jaeger Thrift compact | 6831 | nein |
| Zipkin | 9411 | ja |

Die nicht veröffentlichten Ports erreichen nur Container im selben Compose-Netz. Daneben veröffentlicht Compose die HTTP-API auf 3200 und den gRPC-Port 9095.

### Weitere Einstellungen

| Bereich | Einstellung | Wirkung |
|---|---|---|
| `ingester.max_block_duration` | `5m` | Tempo schließt einen Block spätestens nach 5 Minuten, damit Traces schnell durchsuchbar sind |
| `compactor.compaction.block_retention` | `24h` | siehe [Aufbewahrung](#aufbewahrung) |
| `cache` | Memcached unter `memcached:11211` für die Rolle `frontend-search` | Ergebnisse der Trace-Suche liegen im Container `memcached` (64 MB, 4 Threads) |
| `query_frontend.search` | `duration_slo: 5s`, `throughput_bytes_slo` ca. 1 GB | Grenzwerte, nach denen Tempo eine Suche in der Metrik `tempo_query_frontend_queries_within_slo_total` als innerhalb des SLO zählt |
| `query_frontend.trace_by_id.duration_slo` | `100ms` | derselbe Grenzwert für die Abfrage eines einzelnen Traces |
| `query_frontend.metrics.max_duration` | `120h` | TraceQL-Metrik-Abfragen dürfen 5 Tage umfassen, Traces gibt es aber nur für 24 Stunden |
| `query_frontend.metrics.query_backend_after` | `5m` | Daten, die älter als 5 Minuten sind, liest Tempo aus den gespeicherten Blöcken, neuere aus dem Metrics Generator |
| `stream_over_http_enabled` | `true` | Grafana kann Suchergebnisse streamen (`streamingEnabled.search` in `shared/grafana-datasources.yaml`) |

### Metrics Generator

Der Metrics Generator erzeugt aus den Spans Metriken und schreibt sie per Remote Write an `http://prometheus:9090/api/v1/write`, mit Exemplars (`send_exemplars: true`). Alle erzeugten Serien tragen die Labels `source="tempo"` und `cluster="docker-compose"`.

Unter `overrides.defaults.metrics_generator` sind drei Prozessoren eingeschaltet:

| Prozessor | Ergebnis |
|---|---|
| `service-graphs` | Metriken `traces_service_graph_*` für den Service Graph in Grafana |
| `span-metrics` | Metriken `traces_spanmetrics_*` mit Rate, Fehlern und Dauer pro Span |
| `local-blocks` | lokale Blöcke unter `/var/tempo/generator/traces` für TraceQL-Metrik-Abfragen |

`generate_native_histograms: both` schreibt Histogramme sowohl klassisch als auch als native Histogramme. Prometheus 3.16 speichert native Histogramme aus Remote Write ohne eigenes Flag. Das frühere `--enable-feature=native-histograms` ist in dieser Version wirkungslos und erzeugt nur eine Warnung beim Start. `local_blocks.filter_server_spans: false` nimmt alle Spans in die lokalen Blöcke auf, nicht nur Server-Spans.

## alertmanager.yaml

Die Datei enthält nur eine Minimalkonfiguration:

| Einstellung | Wert |
|---|---|
| `resolve_timeout` | `5m` |
| `route.group_by` | `alertname` |
| `route.group_wait` | `30s` |
| `route.group_interval` | `5m` |
| `route.repeat_interval` | `1h` |
| `route.receiver` | `null` |

Der einzige Receiver `null` hat kein Ziel. Alertmanager nimmt Alerts an und zeigt sie unter http://localhost:9093 an, verschickt aber keine Benachrichtigungen. Ein Beispiel mit E-Mail- und Webhook-Receivern steht in der [README](../readme.md#alertmanager-konfigurieren).

Prometheus hat außerdem keine Alert-Regeln (`rule_files` fehlt in `shared/prometheus.yaml`). Ohne eigene Regeln kommen beim Alertmanager also keine Alerts an.

## logstash.conf

Eine Pipeline (`main`) mit drei Eingängen und einem Ausgang nach Loki. Die Plugins haben feste IDs, damit die Monitoring-API und das Skript `scripts/logstash_pipelines.py` sie lesbar anzeigen statt mit generierten Hashes.

| ID | Plugin | Port | Quelle |
|---|---|---|---|
| `in_beats` | `beats` | 5044 | Filebeat |
| `in_logback` | `tcp`, Codec `json_lines` | 5000 | Logback mit `LogstashTcpSocketAppender` |
| `in_fluentd` | `tcp`, Codec `fluent` | 24224 | Fluentd und Fluent Bit mit Output `forward` |
| `out_loki` | `loki` | | schreibt nach `http://loki:3100/loki/api/v1/push` |

Jeder Eingang setzt das Feld `logstash_input` (`beats`, `logback`, `fluentd`). Der Name `input` scheidet aus, weil Filebeat schon ein Feld `[input][type]` mitschickt.

### Labels und Structured Metadata

Das Loki-Plugin übernimmt nur Felder auf oberster Ebene, verschachtelte Felder wie `[host][name]` ignoriert es. Der Filter kopiert deshalb die gewünschten Werte nach oben:

| Feld in Loki | Art | Quelle |
|---|---|---|
| `job` | Label | fest `logstash` |
| `logstash_input` | Label | gesetzt vom Eingang |
| `service_name` | Label | `service_name`, sonst `[service][name]` (ECS), sonst `[fields][service_name]` (Filebeat) |
| `host_name` | Label | `[host][name]` (Filebeat), sonst `HOSTNAME` (Logback) |
| `level` | Structured Metadata | `level` (Logback), sonst `[log][level]` (ECS) |
| `trace_id`, `span_id` | Structured Metadata | gleichnamige Felder, `trace_id` auch aus `[trace][id]` |
| `logger_name`, `thread_name` | Structured Metadata | Logback |
| `log_file` | Structured Metadata | `[log][file][path]` (Filebeat) |
| `fluent_tag` | Structured Metadata | Tag des Fluent-Records |

Welche Felder Labels werden, legt `include_fields` im Output fest, welche Structured Metadata werden, `metadata_fields`. Alle übrigen Felder verwirft das Plugin. Felder mit vielen verschiedenen Werten wie Request-IDs oder User-IDs gehören in `metadata_fields` und nicht in `include_fields`. Als Label würde jeder neue Wert einen eigenen Stream in Loki anlegen.

Die Logzeile kommt aus `message`. Fluentd und Fluent Bit liefern sie oft im Feld `log`, das der Filter dann nach `message` verschiebt. Fehlt beides, schreibt Logstash das ganze Event als JSON in die Zeile.

Logstash liest die Pipeline nur beim Start. Eine Änderung wirkt erst nach `docker compose restart logstash`.
