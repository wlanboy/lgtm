# Alloy Helm Chart

Helm-Chart-Äquivalent zu den Raw-Manifests unter [kubernetes/](../kubernetes/): deployed Grafana Alloy als DaemonSet in einem Kubernetes-Cluster und macht `<LGTM-HOST>` sowie die optionale Istio-Integration über Werte statt per `sed` konfigurierbar. Der Chart liegt unter [alloy-lgtm/](alloy-lgtm/) mit dem Unterordner [templates/](alloy-lgtm/templates/) für die eigentlichen Kubernetes-Manifest-Templates.

```
helm/alloy-lgtm/
├── Chart.yaml             # Chart-Metadaten (Name, Version, App-Version)
├── values.yaml            # Konfigurierbare Werte (Namespace, LGTM-Host, Istio-Optionen)
└── templates/
    ├── namespace.yaml     # Namespace + optionales istio-injection Label
    ├── rbac.yaml           # ServiceAccount, ClusterRole, ClusterRoleBinding
    ├── configmap.yaml      # Alloy-Pipeline-Konfiguration (Logs, Metriken, Traces)
    ├── daemonset.yaml      # Alloy DaemonSet mit Config-Checksum-Annotation
    └── istio.yaml          # Optionale Istio-Ressourcen (Service, Telemetry, TLS-Origination)
```

---

## alloy-lgtm/ (Chart-Root)

### Chart.yaml

Chart-Metadaten nach Helm-Konvention:

| Feld | Wert | Bedeutung |
|---|---|---|
| `apiVersion` | `v2` | Helm-3-Chart-Format |
| `name` | `alloy-lgtm` | Chart-Name |
| `type` | `application` | Deploybarer Chart (kein Library-Chart) |
| `version` | `0.1.0` | Chart-Version (SemVer, für `helm package`/Repo) |
| `appVersion` | `1.15.1` | Version der deployten Alloy-Anwendung |

### values.yaml

Zentrale Konfiguration, die die Templates parametrisiert:

| Key | Default | Bedeutung |
|---|---|---|
| `namespace` | `monitoring` | Ziel-Namespace für alle Ressourcen |
| `lgtmHost` | `192.168.178.91` | Host des externen LGTM-Stacks (ersetzt `<LGTM-HOST>` aus den Raw-Manifesten) |
| `alloy.image` | `grafana/alloy:v1.15.1` | Container-Image für den DaemonSet-Pod |
| `istio.enabled` | `true` | Schaltet `istio-injection`-Label, Envoy-Metrik-Scraping und die Istio-Ressourcen aus `istio.yaml` frei |
| `istio.samplingPercentage` | `10` | Trace-Sampling-Rate für die `Telemetry`-Ressource |
| `istio.installMeshConfigPatch` | `false` | Deployt die ConfigMap `istio` in `istio-system` mit — überschreibt bestehende `extensionProviders` |
| `istio.prometheusTls.enabled` | `false` | Aktiviert TLS-Origination für einen HTTPS-sprechenden externen Prometheus |
| `istio.prometheusTls.secretName` | `prometheus-ca-cert` | Name des Secrets mit dem CA-Zertifikat (Key `ca.crt`) |

---

## templates/

### namespace.yaml

Erzeugt den `Namespace` aus `.Values.namespace`. Setzt das Label `istio-injection: enabled` nur, wenn `.Values.istio.enabled` gesetzt ist.

### rbac.yaml

Legt `ServiceAccount` `alloy`, eine `ClusterRole` mit reinen Leserechten (`get`, `list`, `watch` auf Nodes, Pods, Services, Endpoints, Pod-Logs sowie die `/metrics`-Endpunkte) und die zugehörige `ClusterRoleBinding` an. Identisch zu [kubernetes/rbac.yaml](../kubernetes/rbac.yaml), nur mit `.Values.namespace` statt hartem `monitoring`.

### configmap.yaml

Rendert die Alloy-Pipeline-Konfiguration (`config.alloy`) als ConfigMap-Daten:

- **Pod-Logs → Loki**: `discovery.kubernetes` + `discovery.relabel` (Labels `namespace`, `pod`, `container`, `app`) → `loki.source.kubernetes` → `loki.write` an `http://{{ .Values.lgtmHost }}:3100`
- **Pod-Metriken → Prometheus**: Scrape nur für Pods mit Annotation `prometheus.io/scrape: "true"` → `prometheus.remote_write` an `http://{{ .Values.lgtmHost }}:9090`
- **Istio-Envoy-Metriken** (nur wenn `istio.enabled`): Scrape der `istio-proxy`-Container auf Port `15090`
- **Node-Metriken**: `kubelet`- und `cadvisor`-Scrape über `NODE_IP:10250` (HTTPS, ServiceAccount-Token)
- **Traces**: `otelcol.receiver.otlp` (gRPC `:4317`, HTTP `:4318`) → `otelcol.exporter.otlp` an Tempo

Entspricht inhaltlich [kubernetes/configmap.yaml](../kubernetes/configmap.yaml) bzw. [kubernetes/configmap-with-istio.yaml](../kubernetes/configmap-with-istio.yaml), aber als ein Template mit `{{ if .Values.istio.enabled }}`-Block statt zwei separaten Dateien.

### daemonset.yaml

`DaemonSet` `alloy` mit einer Pod-Instanz pro Node (`tolerations: operator: Exists`). Mountet die ConfigMap unter `/etc/alloy` und `/var/log` des Hosts read-only. Die Annotation `checksum/config` hasht das `configmap.yaml`-Template — ändert sich die Config über `--set`, ändert sich der Hash und Kubernetes rollt die Pods automatisch neu (kein manueller `rollout restart` nötig, anders als bei den Raw-Manifesten).

### istio.yaml

Bündelt alle optionalen Istio-Ressourcen hinter `{{- if .Values.istio.enabled }}`:

| Ressource | Bedingung | Zweck |
|---|---|---|
| `Service/alloy-otlp` | `istio.enabled` | Macht den Alloy-OTLP-Endpunkt clusterweit erreichbar |
| `ConfigMap/istio` (istio-system) | `istio.installMeshConfigPatch` | Registriert Alloy als OpenTelemetry-Tracing-Provider in der Istio-MeshConfig |
| `Telemetry/tracing` | `istio.enabled` | Aktiviert mesh-weites Tracing mit `istio.samplingPercentage` |
| `Telemetry/access-logs` | `istio.enabled` | Aktiviert Envoy-Access-Logs (JSON nach stdout, landen automatisch in Loki) |
| `Role`/`RoleBinding alloy-tls-secrets` | `istio.prometheusTls.enabled` | Erlaubt dem istio-proxy-Sidecar Lesezugriff auf das CA-Secret |
| `ServiceEntry/external-prometheus` | `istio.prometheusTls.enabled` | Registriert den externen Prometheus als Mesh-externes Ziel (`resolution: NONE`) |
| `DestinationRule/prometheus-tls-origination` | `istio.prometheusTls.enabled` | Lässt Envoy TLS zum externen Prometheus originieren und das Zertifikat prüfen |

`Telemetry`, `ServiceEntry` und `DestinationRule` sind Istio-CRDs — Voraussetzung ist eine installierte Istio-Control-Plane im Cluster (siehe [kubernetes-crds.md](../kubernetes/kubernetes-crds.md)).

---

## Siehe auch

Installations- und Upgrade-Befehle (`helm install`/`helm upgrade`), Werte-Overrides und Verifikationsschritte sind ausführlich im Kapitel [Helm-Chart](../kubernetes.md#helm-chart) von [kubernetes.md](../kubernetes.md) beschrieben.
