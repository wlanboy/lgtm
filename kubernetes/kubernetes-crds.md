# Kubernetes CRDs

Alle Dateien liegen direkt unter [kubernetes/](.) (keine Unterordner). Die meisten Manifeste definieren native Kubernetes-Ressourcen für das Alloy-DaemonSet-Deployment; [istio.yaml](istio.yaml) und [istio-prometheus-tls.yaml](istio-prometheus-tls.yaml) registrieren zusätzlich echte **Custom Resource Definitions (CRDs)** von Istio (`Telemetry`, `ServiceEntry`, `DestinationRule`) — diese Kinds sind nicht Teil der Kubernetes-Core-API und setzen eine installierte Istio-Control-Plane im Cluster voraus.

---

## namespace.yaml

Native Ressource: `Namespace` `monitoring` mit dem Label `istio-injection: enabled` (aktiviert automatische Sidecar-Injection für alle Pods in diesem Namespace, inkl. Alloy selbst — siehe Hinweis in [kubernetes.md](../kubernetes.md#3-istio-check)).

## rbac.yaml

Native Ressourcen: `ServiceAccount` `alloy`, `ClusterRole` `alloy` (nur `get`/`list`/`watch` auf Nodes, Pods, Services, Endpoints, Pod-Logs sowie die nicht-ressourcenbezogenen Pfade `/metrics` und `/metrics/cadvisor`) und die verbindende `ClusterRoleBinding`. Grundlage für Kubernetes-API-Zugriff von Alloy (Service-Discovery, Pod-Log-Streaming, kubelet-Metriken).

## configmap.yaml

Native Ressource: `ConfigMap` `alloy-config` mit der Alloy-Pipeline (`config.alloy`) ohne Istio-Anteil — Pod-Logs → Loki, Pod-/Node-Metriken → Prometheus, Traces (OTLP) → Tempo. Enthält den Platzhalter `<LGTM-HOST>` (2x, für Loki- und Prometheus-Endpunkt).

## configmap-with-istio.yaml

Wie `configmap.yaml`, zusätzlich ein Block `prometheus.scrape "istio_envoy"`, der alle Pods mit Container `istio-proxy` auf Port `15090` (`/stats/prometheus`) scraped. Alternative ConfigMap für Cluster mit Istio — wird anstelle von `configmap.yaml` angewendet, nicht zusätzlich.

## daemonset.yaml

Native Ressource: `DaemonSet` `alloy` — ein Alloy-Pod pro Node (`tolerations: operator: Exists` für Master-/Taint-Nodes). Mountet die ConfigMap unter `/etc/alloy` sowie `/var/log` des Hosts read-only; `NODE_IP` wird per `status.hostIP` injiziert, damit Apps den lokalen OTLP-Endpunkt adressieren können.

## istio.yaml

Optionale Istio-Integration. Enthält eine native Ressource und drei CRD-Instanzen:

| Kind | apiVersion | CRD? | Namespace | Zweck |
|---|---|---|---|---|
| `Service` `alloy-otlp` | `v1` | nein | `monitoring` | Macht den Alloy-OTLP-Port (`4317`/`4318`) clusterweit unter einem stabilen DNS-Namen erreichbar |
| `ConfigMap` `istio` | `v1` | nein | `istio-system` | Patch der Istio-MeshConfig: registriert `alloy-otlp` als OpenTelemetry-Tracing-Provider — **überschreibt bestehende `extensionProviders`** |
| `Telemetry` `tracing` | `telemetry.istio.io/v1` | **ja** | `istio-system` | Aktiviert mesh-weites Tracing über den Provider `alloy-otlp`, `randomSamplingPercentage: 100` |
| `Telemetry` `access-logs` | `telemetry.istio.io/v1` | **ja** | `istio-system` | Aktiviert Envoy-Access-Logs (JSON nach stdout) für alle Sidecars — landen automatisch in Loki |

## istio-prometheus-tls.yaml

Optional, nur relevant wenn der externe Prometheus HTTPS spricht. Enthält native RBAC-Ressourcen sowie zwei weitere Istio-CRDs:

| Kind | apiVersion | CRD? | Namespace | Zweck |
|---|---|---|---|---|
| `Role`/`RoleBinding` `alloy-tls-secrets` | `rbac.authorization.k8s.io/v1` | nein | `monitoring` | Erlaubt dem istio-proxy-Sidecar (ServiceAccount `alloy`) per SDS Lesezugriff auf genau das CA-Secret `prometheus-ca-cert` |
| `ServiceEntry` `external-prometheus` | `networking.istio.io/v1` | **ja** | `monitoring` | Registriert `<LGTM-HOST>:9090` als Mesh-externes Ziel (`resolution: NONE`, IP-basiert statt DNS) |
| `DestinationRule` `prometheus-tls-origination` | `networking.istio.io/v1` | **ja** | `monitoring` | Lässt Envoy TLS zum externen Prometheus originieren und dessen Zertifikat gegen die CA aus dem Secret prüfen (`mode: SIMPLE`) |

Enthält ebenfalls den Platzhalter `<LGTM-HOST>` (in `addresses`).

---

## CRD-Übersicht

Alle in diesem Verzeichnis verwendeten Custom Resources stammen aus Istio (`telemetry.istio.io`, `networking.istio.io`) — es werden keine eigenen CRDs definiert oder installiert, nur Instanzen bereits vorhandener Istio-CRDs angelegt:

| CRD-Kind | apiGroup | Definiert in | Voraussetzung |
|---|---|---|---|
| `Telemetry` | `telemetry.istio.io` | [istio.yaml](istio.yaml) | Istio-Control-Plane installiert |
| `ServiceEntry` | `networking.istio.io` | [istio-prometheus-tls.yaml](istio-prometheus-tls.yaml) | Istio-Control-Plane installiert |
| `DestinationRule` | `networking.istio.io` | [istio-prometheus-tls.yaml](istio-prometheus-tls.yaml) | Istio-Control-Plane installiert |

Das Helm-Chart-Äquivalent dieser Ressourcen (inkl. der CRD-Instanzen) liegt unter [helm/alloy-lgtm/templates/istio.yaml](../helm/alloy-lgtm/templates/istio.yaml), beschrieben in [alloy-helm-chart.md](../helm/alloy-helm-chart.md).
