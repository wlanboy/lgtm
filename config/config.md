# Konfiguration in config/

Diese Datei erklärt die Konfiguration von Loki, Tempo, Alertmanager, Logstash und dem Logstash-Exporter im Verzeichnis `config/`. Die Dateien für Prometheus, Alloy und Grafana liegen in `shared/` und sind in [shared/shared.md](../shared/shared.md) beschrieben.

## Inhalt

| Datei | Dienst | Eingebunden in `docker-compose.yaml` als |
|---|---|---|
| `loki-config.yaml` | Loki | `/etc/loki/config.yaml`, Loki startet mit `-config.file=/etc/loki/config.yaml` |
| `loki-rules/` | Loki (Ruler) | Verzeichnis `/etc/loki/rules/fake` |
| `tempo.yaml` | Tempo | `/etc/tempo.yaml` |
| `alertmanager.yaml` | Alertmanager | `/etc/alertmanager/alertmanager.yaml` |
| `logstash.conf` | Logstash | `/usr/share/logstash/pipeline/logstash.conf` |
| `logstash-exporter.yml` | Logstash-Exporter | `/app/config.yml` |

Alle Dateien sind read-only eingebunden. Änderungen wirken nach einem Neustart des Containers, zum Beispiel mit `docker compose restart loki`. `uv run scripts/tests.py --only static` prüft die Dateien vorher mit den Werkzeugen der Images.

## Aufbewahrung

Die drei Speicher halten Daten unterschiedlich lange:

| Daten | Dauer | Einstellung |
|---|---|---|
| Logs (Loki) | 7 Tage | `limits_config.retention_period: 7d`, der Compactor löscht (`compactor.retention_enabled: true`) |
| Traces (Tempo) | 24 Stunden | `compactor.compaction.block_retention: 24h` |
| Metriken (Prometheus) | 15 Tage | `--storage.tsdb.retention.time=15d` beim Service `prometheus` in `docker-compose.yaml` |

Die Metriken, die Tempo aus Traces erzeugt (Span Metrics, Service Graphs), liegen in Prometheus und bleiben deshalb 15 Tage erhalten, auch wenn die Traces selbst nach 24 Stunden weg sind. Wer die Prometheus-Aufbewahrung ändern will, passt dieses Flag an, zum Beispiel auf `--storage.tsdb.retention.time=30d`.

## loki-config.yaml

Loki läuft als einzelner Prozess mit allen Komponenten und speichert alles im Volume `loki-data` unter `/loki`.

| Bereich | Einstellung | Wirkung |
|---|---|---|
| `auth_enabled` | `false` | keine Mandanten, kein `X-Scope-OrgID`-Header nötig, jeder Client mit Netzzugang kann schreiben und lesen |
| `server` | HTTP `3100`, gRPC `9096` | nur Port 3100 ist auf dem Host veröffentlicht |
| `server.grpc_server_max_recv_msg_size`, `..._send_msg_size` | 32 MB statt 4 MB | Loki reicht Logs intern per gRPC an den Pattern Ingester weiter. Liest Alloy beim ersten Start Journal und Docker-Logs nach, werden diese Nachrichten über 20 MB groß. |
| `common.storage` | `filesystem` unter `/loki/chunks` | keine Objektspeicher-Anbindung |
| `common.replication_factor`, `ring.kvstore` | `1`, `inmemory` | eine Instanz, kein Cluster |
| `query_range.results_cache` | eingebetteter Cache, 100 MB | Loki cached Abfrageergebnisse im Prozess |
| `schema_config` | `tsdb`, Schema `v13`, Index-Periode 24 h, gültig ab 2020-10-24 | aktuelles Schema für Loki 3.x |
| `limits_config.retention_period` | `7d` | siehe [Aufbewahrung](#aufbewahrung) |
| `limits_config.metric_aggregation_enabled` | `true` | Voraussetzung für die Metrik-Aggregation des Pattern Ingesters |
| `limits_config.ingestion_rate_mb`, `ingestion_burst_size_mb` | 16 MB/s, Burst 32 MB | Der Default von 4 MB/s reicht beim ersten Start nicht, wenn Alloy bis zu 12 Stunden Journal und die Logs aller Container nachliest. Loki lehnt dann Zeilen mit `ingestion rate limit exceeded` ab. |
| `pattern_ingester` | aktiviert, schreibt Aggregationen an `localhost:3100` | erkennt Log-Muster, Grafana zeigt sie in der App „Logs Drilldown“ an |
| `ruler.alertmanager_url` | `http://alertmanager:9093` | Ziel für Alerts aus Loki-Regeln |
| `ruler.storage.local.directory` | `/etc/loki/rules` | Regeln liegen unter `/etc/loki/rules/<Mandant>/`. Bei `auth_enabled: false` heißt der Mandant `fake`, deshalb bindet Compose `config/loki-rules/` als `/etc/loki/rules/fake` ein. |
| `ruler.rule_path`, `ruler.wal.dir` | `/loki/ruler-scratch`, `/loki/ruler-wal` | Arbeitsverzeichnisse des Rulers im Volume `loki-data` |
| `ruler.enable_api` | `true` | Regeln und ihr Zustand unter http://localhost:3100/prometheus/api/v1/rules |
| `frontend.encoding` | `protobuf` | Loki kodiert Abfrageergebnisse intern als Protobuf statt JSON |
| `analytics.reporting_enabled` | `false` | Loki schickt keine anonymen Nutzungsstatistiken an `stats.grafana.org` |

Die Limits für Ingestion-Rate und Streams stehen nicht in der Datei, Loki nutzt dort seine Defaults. Welche Limits bei Fehlern greifen, beschreibt [troubleshooting-loki.md](../troubleshooting-loki.md).

Daten per OTLP nimmt Loki unter `/otlp/v1/logs` ohne eigene Einstellung an. Alloy schickt OTLP-Logs dorthin. Loki macht `service.name` und einige weitere Resource-Attribute zu Labels, Trace-ID und Span-ID speichert es als Structured Metadata.

### loki-rules/

`alerts.yaml` enthält die Gruppe `logs` mit den Alerts `HighErrorLogRate` und `HostOomKill` (siehe [README](../readme.md#mitgelieferte-regeln)). Weitere Dateien im Verzeichnis lädt der Ruler ebenfalls.

## tempo.yaml

Tempo speichert Traces lokal im Volume `tempo-data` unter `/var/tempo`. Der Hilfscontainer `init` setzt vor dem Start den Besitzer des Volumes auf `10001:10001`, weil Tempo als dieser User läuft und Docker das Volume als `root` anlegt.

### Empfänger

Der Distributor nimmt Traces über diese Protokolle an:

| Protokoll | Port im Container | auf dem Host veröffentlicht |
|---|---|---|
| OTLP gRPC | 4317 | nein, Host-Port 4317 gehört Alloy |
| OTLP HTTP | 4318 | nein, Host-Port 4318 gehört Alloy |
| Jaeger Thrift HTTP | 14268 | ja |
| Zipkin | 9411 | ja |

OTLP kommt von Alloy, das auf dem Host an 4317 und 4318 annimmt, und von `k6-tracing` im Compose-Netz. Die übrigen Jaeger-Protokolle (gRPC 14250, Thrift binary 6832, Thrift compact 6831) sind abgeschaltet, weil Compose ihre Ports nie veröffentlicht hat. Daneben veröffentlicht Compose die HTTP-API auf 3200 und den gRPC-Port 9095.

### Weitere Einstellungen

| Bereich | Einstellung | Wirkung |
|---|---|---|
| `ingester.max_block_duration` | `5m` | Tempo schließt einen Block spätestens nach 5 Minuten, damit Traces schnell durchsuchbar sind |
| `compactor.compaction.block_retention` | `24h` | siehe [Aufbewahrung](#aufbewahrung) |
| `cache` | Memcached unter `memcached:11211` für die Rolle `frontend-search` | Ergebnisse der Trace-Suche liegen im Container `memcached`. Speicher (64 MB) und Threads (4) setzt `command: ["memcached", "-m", "64", "-t", "4"]`, das offizielle Image liest keine Umgebungsvariablen. |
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

Die aktive Konfiguration ist minimal:

| Einstellung | Wert |
|---|---|
| `resolve_timeout` | `5m` |
| `route.group_by` | `alertname` |
| `route.group_wait` | `30s` |
| `route.group_interval` | `5m` |
| `route.repeat_interval` | `1h` |
| `route.receiver` | `null` |

Der aktive Receiver `null` hat kein Ziel. Alertmanager nimmt Alerts an und zeigt sie unter http://localhost:9093 an, verschickt aber keine Benachrichtigungen. Auskommentiert stehen in der Datei ein Webhook-Receiver, ein E-Mail-Receiver und eine Route für `severity="critical"`, siehe [README](../readme.md#alertmanager-konfigurieren).

Alerts kommen von Prometheus (`shared/prometheus-rules.yaml`) und vom Loki-Ruler (`config/loki-rules/`).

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

## logstash-exporter.yml

Konfiguration für [kuskoman/logstash-exporter](https://github.com/kuskoman/logstash-exporter) in Version 2. Der Exporter fragt die Monitoring-API unter `http://logstash:9600` ab und stellt die Werte unter `logstash-exporter:9198/metrics` bereit. Prometheus scrapt sie im Job `logstash`.

| Metrik | Inhalt |
|---|---|
| `logstash_info_up` | 1, wenn der Exporter Logstash erreicht. Darauf prüft der Alert `LogstashDown`. |
| `logstash_stats_pipeline_plugin_events_in`, `..._out` | Events pro Plugin. `plugin_id` ist die feste ID aus `logstash.conf`, `plugin_type` ist `input`, `filter`, `output` oder `codec:*`. |
| `logstash_stats_pipeline_up`, `logstash_stats_jvm_*`, `logstash_stats_process_*` | Zustand der Pipeline, JVM und Prozess |

Version 2 liest keine Umgebungsvariablen mehr, alle Einstellungen stehen in der Datei.
