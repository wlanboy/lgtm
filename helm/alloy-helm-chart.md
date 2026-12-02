# Alloy Helm Chart

Helm-Chart-Äquivalent zu den Raw-Manifests unter [kubernetes/](../kubernetes/): deployed Grafana Alloy als DaemonSet in einem Kubernetes-Cluster. Die Adresse des externen LGTM-Stacks kommt aus dem Wert `lgtmHost` statt per `sed` in die Manifests, die optionale Istio-Integration schaltet `istio.enabled` ein. Der Chart liegt unter [alloy-lgtm/](alloy-lgtm/) mit dem Unterordner [templates/](alloy-lgtm/templates/) für die eigentlichen Kubernetes-Manifest-Templates.

```
helm/alloy-lgtm/
├── Chart.yaml             # Chart-Metadaten (Name, Version, App-Version)
├── values.yaml            # Konfigurierbare Werte (Namespace, LGTM-Host, Istio-Optionen)
└── templates/
    ├── namespace.yaml     # Namespace + optionales istio-injection Label
    ├── rbac.yaml           # ServiceAccount, ClusterRole, ClusterRoleBinding
    ├── configmap.yaml      # Alloy-Pipeline-Konfiguration (Logs, Metriken, Traces)
    ├── daemonset.yaml      # Alloy DaemonSet mit Config-Checksum-Annotation
    ├── service.yaml        # Service alloy-otlp (OTLP-Endpunkt, immer aktiv)
    ├── events.yaml         # Optional: Deployment alloy-events (Kubernetes-Events nach Loki)
    └── istio.yaml          # Optionale Istio-Ressourcen (Telemetry, TLS-Origination)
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
| `version` | `0.2.1` | Chart-Version (SemVer, für `helm package`/Repo) |
| `appVersion` | `1.22.0` | Alloy-Version, bestimmt das Image `grafana/alloy:v<appVersion>` |

### values.yaml

Zentrale Konfiguration, die die Templates parametrisiert:

| Key | Default | Bedeutung |
|---|---|---|
| `namespace` | `monitoring` | Ziel-Namespace für alle Ressourcen |
| `lgtmHost` | `192.168.178.91` | Host des externen LGTM-Stacks (ersetzt `<LGTM-HOST>` aus den Raw-Manifesten) |
| `alloy.image` | `""` | Optionaler Image-Override, leer = `grafana/alloy:v<appVersion>` |
| `alloy.resources` | Requests `100m`/`128Mi`, Limit `512Mi` | Ressourcen des Alloy-Containers |
| `istio.enabled` | `true` | Schaltet `istio-injection`-Label, Envoy-Metrik-Scraping und die Istio-Ressourcen aus `istio.yaml` frei |
| `istio.samplingPercentage` | `10` | Trace-Sampling-Rate für die `Telemetry`-Ressource |
| `istio.prometheusTls.enabled` | `false` | Aktiviert TLS-Origination für einen HTTPS-sprechenden externen Prometheus |
| `istio.prometheusTls.secretName` | `prometheus-ca-cert` | Name des Secrets mit dem CA-Zertifikat (Key `ca.crt`) |
| `events.enabled` | `true` | Legt `events.yaml` und die RBAC-Regel für `events` an. Fehlt der Key, ist es aus |
| `events.resources` | Requests `50m`/`64Mi`, Limit `256Mi` | Ressourcen von `alloy-events` |

---

## templates/

### namespace.yaml

Erzeugt den `Namespace` aus `.Values.namespace`. Setzt das Label `istio-injection: enabled` nur, wenn `.Values.istio.enabled` gesetzt ist.

### rbac.yaml

Legt `ServiceAccount` `alloy`, eine `ClusterRole` mit reinen Leserechten und die zugehörige `ClusterRoleBinding` an: `get`, `list`, `watch` auf Nodes, Pods, Services und Endpoints, `get` auf `pods/log` und `nodes/metrics`. `nodes/metrics` deckt beim Kubelet `/metrics` und `/metrics/cadvisor` ab, `nodes/proxy` ist nicht vergeben. Mit `events.enabled` kommt `get`, `list`, `watch` auf `events` (Core-API) dazu. Sonst identisch zu [kubernetes/rbac.yaml](../kubernetes/rbac.yaml), nur mit `.Values.namespace` statt hartem `monitoring`.

### configmap.yaml

Rendert die Alloy-Pipeline-Konfiguration (`config.alloy`) als ConfigMap-Daten:

- **Pod-Logs → Loki**: `discovery.kubernetes` + `discovery.relabel` (Labels `namespace`, `pod`, `container`, `app`) → `loki.source.kubernetes` → `loki.write` an `http://{{ .Values.lgtmHost }}:3100`
- **Pod-Metriken → Prometheus**: Scrape nur für Pods mit Annotation `prometheus.io/scrape: "true"` → `prometheus.remote_write` an `http://{{ .Values.lgtmHost }}:9090`
- **Istio-Envoy-Metriken** (nur wenn `istio.enabled`): Scrape der `istio-proxy`-Container auf Port `15090`
- **Node-Metriken**: `kubelet`- und `cadvisor`-Scrape über `NODE_IP:10250` (HTTPS, ServiceAccount-Token)
- **Traces**: `otelcol.receiver.otlp` (gRPC `:4317`, HTTP `:4318`) → `otelcol.exporter.otlp` an Tempo

Alle `discovery.kubernetes`-Blöcke filtern per Field-Selector `spec.nodeName` auf `sys.env("NODE_NAME")`, damit jeder Alloy-Pod nur die Pods seines Nodes erfasst.

Entspricht inhaltlich [kubernetes/configmap.yaml](../kubernetes/configmap.yaml) bzw. [kubernetes/configmap-with-istio.yaml](../kubernetes/configmap-with-istio.yaml), aber als ein Template mit `{{ if .Values.istio.enabled }}`-Block statt zwei separaten Dateien.

### daemonset.yaml

`DaemonSet` `alloy` mit einer Pod-Instanz pro Node (`tolerations: operator: Exists`). Mountet die ConfigMap unter `/etc/alloy` und ein `emptyDir` unter `/tmp` für `--storage.path=/tmp/alloy`. Der Container läuft als UID/GID 473 mit `readOnlyRootFilesystem`, ohne Capabilities und mit `seccompProfile: RuntimeDefault`. Readiness- und Liveness-Probe prüfen `/-/ready` auf Port 12345, Ressourcen kommen aus `alloy.resources`. `NODE_IP` und `NODE_NAME` werden per Downward API gesetzt. Die Annotation `checksum/config` hasht das `configmap.yaml`-Template — ändert sich die Config über `--set`, ändert sich der Hash und Kubernetes rollt die Pods automatisch neu (kein manueller `rollout restart` nötig, anders als bei den Raw-Manifesten).

### service.yaml

`Service/alloy-otlp` mit den Ports `grpc-otlp` (4317) und `http-otlp` (4318), unabhängig von `istio.enabled`. `internalTrafficPolicy: Local` leitet jeden Aufruf an den Alloy-Pod auf demselben Node. Apps senden an `alloy-otlp.<namespace>.svc:4317`, Istio nutzt denselben Service als Tracing-Provider.

### events.yaml

Nur mit `events.enabled`: ConfigMap `alloy-events-config` und Deployment `alloy-events` mit `loki.source.kubernetes_events` (Label `job="integrations/kubernetes/eventhandler"`, Format `logfmt`). Ein Replica und Strategie `Recreate`, weil die Komponente nur einmal im Cluster laufen darf. Image, ServiceAccount, Security-Context und Probes wie beim DaemonSet, Ressourcen aus `events.resources`. Die Annotation `checksum/config` hasht die Events-Config. Gegenstück in den Raw-Manifesten ist [kubernetes/events.yaml](../kubernetes/events.yaml).

### istio.yaml

Bündelt alle optionalen Istio-Ressourcen hinter `{{- if .Values.istio.enabled }}`:

| Ressource | Bedingung | Zweck |
|---|---|---|
| `Telemetry/tracing` | `istio.enabled` | Aktiviert mesh-weites Tracing mit `istio.samplingPercentage` |
| `Telemetry/access-logs` | `istio.enabled` | Aktiviert Envoy-Access-Logs (JSON nach stdout, landen automatisch in Loki) |
| `Role`/`RoleBinding alloy-tls-secrets` | `istio.prometheusTls.enabled` | Erlaubt dem istio-proxy-Sidecar Lesezugriff auf das CA-Secret |
| `ServiceEntry/external-prometheus` | `istio.prometheusTls.enabled` | Registriert den externen Prometheus als Mesh-externes Ziel (`resolution: NONE`) |
| `DestinationRule/prometheus-tls-origination` | `istio.prometheusTls.enabled` | Lässt Envoy TLS zum externen Prometheus originieren und das Zertifikat prüfen |

`Telemetry`, `ServiceEntry` und `DestinationRule` sind Istio-CRDs — Voraussetzung ist eine installierte Istio-Control-Plane im Cluster (siehe [kubernetes-crds.md](../kubernetes/kubernetes-crds.md)).

Den extensionProvider `alloy-otlp` für `Telemetry/tracing` legt der Chart nicht an. Er gehört in die MeshConfig der Istio-Installation (`istioctl install` bzw. Values des `istiod`-Releases), siehe [kubernetes.md](../kubernetes.md#istio-optional).

---

## Siehe auch

Installations- und Upgrade-Befehle (`helm install`/`helm upgrade`), Werte-Overrides und Verifikationsschritte sind ausführlich im Kapitel [Helm-Chart](../kubernetes.md#helm-chart) von [kubernetes.md](../kubernetes.md) beschrieben.
