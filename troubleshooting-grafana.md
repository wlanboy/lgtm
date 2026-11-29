# Troubleshooting: Grafana

Runbook für Grafana im Compose-Stack. Die Image-Version steht in [docker-compose.yaml](docker-compose.yaml). Ergänzt die Kurzsektion in [readme.md](readme.md#troubleshooting).

Relevante Endpunkte in diesem Setup:

| Zweck | URL/Port |
|---|---|
| UI | http://localhost:3000 |
| Health-Check | http://localhost:3000/api/health |
| Datenquellen (API) | http://localhost:3000/api/datasources |
| Dashboard-Suche (API) | http://localhost:3000/api/search |

Grafana läuft mit anonymem Zugang in der Rolle `Admin`, ohne Login-Formular. Die API-Aufrufe in diesem Runbook brauchen deshalb keine Anmeldedaten. Provisioning-Dateien: [shared/grafana-datasources.yaml](shared/grafana-datasources.yaml) und [shared/dashboards/](shared/dashboards/), beschrieben in [shared/shared.md](shared/shared.md).

---

## 1. Sofort-Diagnose (erste 5 Minuten)

- [ ] `curl -s http://localhost:3000/api/health` liefert `"database": "ok"`.
- [ ] `docker compose logs --tail=200 grafana | grep -i -E "error|provision"` zeigt keine Fehler beim Provisioning.
- [ ] Unter **Connections → Data sources** liefert bei Prometheus, Tempo und Loki der Button **Test** eine Erfolgsmeldung.
- [ ] Die Backends antworten: `curl -s localhost:9090/-/ready`, `curl -s localhost:3200/ready`, `curl -s localhost:3100/ready`.

---

## 2. „No data“ in Panels oder Explore

Grafana zeigt „No data“, wenn die Abfrage ohne Fehler ein leeres Ergebnis liefert. Ursache ist dann fast immer die Datenquelle oder die Abfrage, nicht Grafana.

1. Dieselbe Abfrage direkt im Backend ausführen, zum Beispiel PromQL unter http://localhost:9090. Ist das Ergebnis dort auch leer, kommen die Daten nicht an. Dann helfen die Runbooks für [Prometheus](troubleshooting-prometheus.md), [Loki](troubleshooting-loki.md), [Tempo](troubleshooting-tempo.md) und [Alloy](troubleshooting-alloy.md).
2. Den Zeitbereich prüfen. Traces hält Tempo nur 24 Stunden, Logs hält Loki 7 Tage (siehe [config/config.md](config/config.md#aufbewahrung)).
3. Bei Dashboards die Variablen oben im Dashboard prüfen. „Node Exporter Full“ liest `job`, `nodename` und `node` aus `node_uname_info`. Liefert `node_uname_info` in Prometheus nichts, bleiben die Variablen leer und alle Panels zeigen „No data“.

### Service Graph bleibt leer

Der Service Graph in Grafana braucht die Metriken `traces_service_graph_request_total` und verwandte Serien, die Tempos Metrics Generator in Prometheus schreibt.

- In Prometheus prüfen: `traces_service_graph_request_total`. Ist das Ergebnis leer, schreibt Tempo nicht per Remote Write. Die Tempo-Logs auf Fehler bei `remote_write` durchsuchen.
- Tempo erzeugt eine Kante erst, wenn ein Trace einen Client-Span und den passenden Server-Span eines anderen Service enthält. Traces mit nur einem Service ergeben keinen Graphen.
- Nach dem Start dauert es etwa 2 Minuten, bis die ersten Serien da sind.

### Exemplars springen nicht zum Trace

Exemplars erscheinen in Prometheus-Panels als Punkte, wenn in den Query-Optionen **Exemplars** eingeschaltet ist. Für den Sprung zum Trace braucht die Prometheus-Datenquelle zusätzlich eine Zuordnung zur Tempo-Datenquelle. Diese fehlt in `shared/grafana-datasources.yaml` bisher, siehe [README](readme.md#traces-mit-metriken-verknüpfen-exemplars).

---

## 3. Datenquelle oder Dashboard lässt sich nicht ändern

Das ist so konfiguriert:

- Alle drei Datenquellen haben `editable: false`. Änderungen gehören in `shared/grafana-datasources.yaml`, danach `docker compose restart grafana`.
- Der Dashboard-Provider hat `allowUiUpdates: false`. Änderungen an provisionierten Dashboards lassen sich in der UI nicht speichern. Den Stand über **Export → Export as JSON** herunterladen, die Datei in `shared/dashboards/` ersetzen und höchstens 30 Sekunden warten, bis Grafana sie neu liest.

Eigene Dashboards, die in der UI neu angelegt werden, speichert Grafana normal in seiner Datenbank im Volume `grafana-data`.

---

## 4. Provisioning schlägt fehl

Fehler in den Provisioning-Dateien stehen beim Start im Log:

```bash
docker compose logs grafana | grep -i provision
```

- **Datenquelle fehlt.** YAML-Fehler in `grafana-datasources.yaml`. Die Einrückung unter `datasources:` und `jsonData:` prüfen.
- **Dashboard fehlt.** Die JSON-Datei ist ungültig oder hat dieselbe `uid` wie ein anderes Dashboard. Gültigkeit prüfen mit `jq empty shared/dashboards/<datei>.json`.
- **Dashboard zeigt „Datasource not found“.** Das JSON verweist auf eine Datenquelle, die es nicht gibt. Die provisionierten Datenquellen haben die UIDs `prometheus`, `tempo` und `loki`.

---

## 5. Grafana zurücksetzen

Die Grafana-Datenbank liegt im Volume `grafana-data`. Ein Zurücksetzen löscht alle in der UI angelegten Dashboards, Einstellungen und Plugins. Provisionierte Datenquellen und Dashboards legt Grafana beim nächsten Start wieder an.

```bash
docker compose rm -sf grafana
docker volume rm lgtm_grafana-data
docker compose up -d grafana
```

Der Volume-Name setzt sich aus dem Compose-Projektnamen und `grafana-data` zusammen. `docker volume ls | grep grafana` zeigt den tatsächlichen Namen.

---

## Links

- [Grafana Troubleshooting (offizielle Doku)](https://grafana.com/docs/grafana/latest/troubleshooting/)
- [Provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/)
- [Exemplars in Grafana](https://grafana.com/docs/grafana/latest/fundamentals/exemplars/)
- [Service Graph und Tempo](https://grafana.com/docs/tempo/latest/metrics-generator/service_graphs/)
