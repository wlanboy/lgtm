# Troubleshooting: Alloy (Collector)

Runbook für Grafana Alloy im Compose-Stack. Die Image-Version steht in [docker-compose.yaml](docker-compose.yaml). Ergänzt die Kurzsektion in [readme.md](readme.md#troubleshooting). Für Alloy im Kubernetes-Cluster gelten die Kubernetes-Abschnitte in den Runbooks für [Loki](troubleshooting-loki.md), [Prometheus](troubleshooting-prometheus.md) und [Tempo](troubleshooting-tempo.md).

Relevante Endpunkte in diesem Setup:

| Zweck | URL/Port |
|---|---|
| UI mit Pipeline-Graph | http://localhost:12345 |
| Ready-Check | http://localhost:12345/-/ready |
| Health-Check | http://localhost:12345/-/healthy |
| Konfiguration neu laden | `POST` http://localhost:12345/-/reload |
| Interne Metriken | http://localhost:12345/metrics (Prometheus-Job `alloy`) |
| OTLP-Empfänger | `alloy:4317` (gRPC), `alloy:4318` (HTTP), nur im Compose-Netz |

Konfiguration: [shared/config.alloy](shared/config.alloy), beschrieben in [shared/shared.md](shared/shared.md#configalloy).

---

## 1. Sofort-Diagnose (erste 5 Minuten)

- [ ] `docker compose ps alloy` zeigt `running`? Der Service hat keine `restart`-Policy, nach einem Konfigurationsfehler bleibt der Container gestoppt.
- [ ] `curl -s http://localhost:12345/-/ready` liefert eine positive Antwort.
- [ ] `docker compose logs --tail=200 alloy` nach `level=error` und `level=warn` durchsuchen.
- [ ] In der UI unter http://localhost:12345 hat jede Komponente den Status `healthy`.
- [ ] Prometheus: `up{job="alloy"}` ist `1`.

---

## 2. Alloy startet nicht

Ursache ist fast immer ein Fehler in `config.alloy`. Die Logs nennen Datei, Zeile und Komponente.

```bash
docker compose logs alloy | grep -i error

# Syntax prüfen, ohne den laufenden Container anzufassen
docker compose run --rm --no-deps alloy fmt /etc/alloy/config.alloy
```

`alloy fmt` prüft nur die Syntax. Falsche Referenzen zwischen Komponenten (etwa ein Tippfehler in `forward_to`) meldet erst `alloy run` beim Start.

Nach einer Korrektur reicht `docker compose restart alloy`. Bei laufendem Container lädt `curl -X POST http://localhost:12345/-/reload` die Datei neu. Ist die neue Konfiguration fehlerhaft, behält Alloy die alte und meldet den Fehler in der Antwort.

---

## 3. Host-Metriken fehlen oder zeigen falsche Werte

- **Keine Serien `node_*` in Prometheus.** In der UI die Komponenten `prometheus.scrape.host_metrics` und `prometheus.remote_write.prometheus` prüfen. Remote Write scheitert mit HTTP 404, wenn Prometheus ohne `--web.enable-remote-write-receiver` läuft.
- **Werte passen zum Container statt zum Host**, zum Beispiel nur ein Dateisystem oder sehr wenig Speicher. Dann fehlen die Mounts `/proc:/host/proc`, `/sys:/host/sys` und `/:/host/root`, oder `prometheus.exporter.unix` nutzt die `*_path`-Einstellungen nicht. Prüfen mit:

  ```bash
  docker compose exec alloy ls /host/proc /host/sys /host/root
  ```

- **Docker Desktop (macOS, Windows).** Die gemounteten Pfade gehören zur Linux-VM von Docker Desktop. Die Metriken beschreiben dann diese VM.

---

## 4. Host-Logs aus /var/log fehlen

- `local.file_match` sucht nur nach `/var/log/*log`, also nach Dateien direkt in `/var/log`. Dateien in Unterverzeichnissen wie `/var/log/nginx/access.log` erfasst das Muster nicht. Dafür ein eigenes `local.file_match` anlegen (Beispiel in der [README](readme.md#logs)).
- Viele Distributionen schreiben Systemlogs nur ins systemd-Journal und legen kaum noch Dateien in `/var/log` ab. Das Journal liest diese Pipeline nicht. Dafür bräuchte es die Komponente `loki.source.journal` und einen Mount von `/var/log/journal` bzw. `/run/log/journal`.
- Welche Dateien Alloy sieht, zeigt die UI. Dort die Komponente `local.file_match.system_logs` öffnen und die exportierten `targets` ansehen.

### Doppelte oder alte Log-Zeilen nach Neuerstellen des Containers

Alloy merkt sich in seinem Storage-Verzeichnis, bis zu welcher Stelle es jede Datei gelesen hat. `docker-compose.yaml` überschreibt das Kommando des Images ohne `--storage.path`, damit gilt der Default `data-alloy/` im Dateisystem des Containers. Dafür gibt es kein Volume.

Ein `docker compose restart alloy` behält das Verzeichnis. Nach `docker compose down` und `up` oder nach einem Image-Update fehlt es, und Alloy liest alle Dateien unter `/var/log` von vorn. Loki speichert die Zeilen dann ein zweites Mal oder lehnt zu alte Einträge ab (`entry too far behind`, siehe [troubleshooting-loki.md](troubleshooting-loki.md)). Abhilfe schafft ein benanntes Volume für das Storage-Verzeichnis zusammen mit `--storage.path` im Kommando.

---

## 5. Docker-Container-Logs fehlen

```bash
# Ist der Socket im Container vorhanden?
docker compose exec alloy ls -la /var/run/docker.sock

# Findet die Discovery Container?
curl -s http://localhost:12345/metrics | grep -i docker
```

- In der UI zeigt `discovery.docker.containers` die gefundenen Container. Ist die Liste leer, erreicht Alloy den Docker-Daemon nicht. Rootless Docker und Podman legen den Socket an einem anderen Pfad ab, zum Beispiel `/run/user/<uid>/docker.sock`. Dann den Pfad im Volume-Mount anpassen.
- Abfrage in Grafana: `{container="<name>"}`. Das Label enthält den Containernamen ohne führenden `/`, im Compose-Stack also zum Beispiel `loki` oder `lgtm-tempo-1`.

---

## 6. Traces kommen nicht durch Alloy

Die Ports 4317 und 4318 auf dem Host gehören zu Tempo, nicht zu Alloy. Anwendungen auf dem Host senden an `localhost:4317` direkt an Tempo. Durch die Alloy-Pipeline laufen nur Traces von Containern im Compose-Netz, die `alloy:4317` bzw. `alloy:4318` als Ziel nutzen. Fehlen Traces, hilft deshalb zuerst [troubleshooting-tempo.md](troubleshooting-tempo.md).

Kommen Traces über Alloy, zeigt die UI an `otelcol.receiver.otlp.otlp_receiver` und `otelcol.exporter.otlp.tempo`, ob Daten ankommen und ob der Export an `tempo:4317` scheitert.

---

## Links

- [Alloy Troubleshooting (offizielle Doku)](https://grafana.com/docs/alloy/latest/troubleshoot/)
- [Alloy UI debuggen](https://grafana.com/docs/alloy/latest/troubleshoot/debug/)
- [Kommandozeile `alloy run`](https://grafana.com/docs/alloy/latest/reference/cli/run/)
- [Komponente `loki.source.journal`](https://grafana.com/docs/alloy/latest/reference/components/loki/loki.source.journal/)
