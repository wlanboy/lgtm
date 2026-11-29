# JMX-Exporter für Hadoop

`jmx_config.yml` ist eine Regeldatei für den [Prometheus JMX Exporter](https://github.com/prometheus/jmx_exporter). Der Exporter läuft als Java-Agent in der JVM eines Hadoop-Dienstes, liest dessen MBeans und stellt sie als Prometheus-Metriken über HTTP bereit. Die Regeln decken HDFS (NameNode, DataNode, JournalNode) und YARN (ResourceManager, NodeManager) ab.

Der Compose-Stack nutzt die Datei nicht. Sie ist eine Vorlage für Hadoop-Dienste, die außerhalb des Stacks laufen und deren Metriken Prometheus scrapen soll.

## Einbinden

1. Das Agent-JAR `jmx_prometheus_javaagent-<version>.jar` von der [Release-Seite](https://github.com/prometheus/jmx_exporter/releases) laden und zusammen mit `jmx_config.yml` auf jeden Hadoop-Host kopieren.
2. Den Agent in die JVM-Optionen jedes Dienstes eintragen. Das Format ist `-javaagent:<jar>=<port>:<config>`, jeder Dienst auf einem Host braucht einen eigenen freien Port. Für Hadoop 3 stehen die Variablen in `hadoop-env.sh` bzw. `yarn-env.sh`:

   ```bash
   # hadoop-env.sh
   export HDFS_NAMENODE_OPTS="$HDFS_NAMENODE_OPTS -javaagent:/opt/jmx/jmx_prometheus_javaagent.jar=<PORT-NN>:/opt/jmx/jmx_config.yml"
   export HDFS_DATANODE_OPTS="$HDFS_DATANODE_OPTS -javaagent:/opt/jmx/jmx_prometheus_javaagent.jar=<PORT-DN>:/opt/jmx/jmx_config.yml"
   export HDFS_JOURNALNODE_OPTS="$HDFS_JOURNALNODE_OPTS -javaagent:/opt/jmx/jmx_prometheus_javaagent.jar=<PORT-JN>:/opt/jmx/jmx_config.yml"

   # yarn-env.sh
   export YARN_RESOURCEMANAGER_OPTS="$YARN_RESOURCEMANAGER_OPTS -javaagent:/opt/jmx/jmx_prometheus_javaagent.jar=<PORT-RM>:/opt/jmx/jmx_config.yml"
   export YARN_NODEMANAGER_OPTS="$YARN_NODEMANAGER_OPTS -javaagent:/opt/jmx/jmx_prometheus_javaagent.jar=<PORT-NM>:/opt/jmx/jmx_config.yml"
   ```

   Die Pfade unter `/opt/jmx` sind ein Beispiel.
3. Die Dienste neu starten und prüfen, ob der Exporter antwortet: `curl http://<HADOOP-HOST>:<PORT-NN>/metrics | grep ^hadoop_`.
4. In [shared/prometheus.yaml](../shared/prometheus.yaml) einen Scrape-Job ergänzen und Prometheus neu starten (`docker compose restart prometheus`):

   ```yaml
   scrape_configs:
     # ... bestehende Jobs ...
     - job_name: hadoop
       static_configs:
         - targets:
             - <HADOOP-HOST>:<PORT-NN>
             - <HADOOP-HOST>:<PORT-DN>
   ```

   Danach muss das Target unter http://localhost:9090/targets als `UP` erscheinen. Der Prometheus-Container muss die Hadoop-Hosts über das Netz erreichen können.

## Exportierte Metriken

Die Datei hat nur spezifische Regeln und keine Auffangregel am Ende. MBeans, auf die keine Regel passt, exportiert der Agent nicht.

| Präfix | Quelle (MBean `name=`) | Zusätzliche Labels |
|---|---|---|
| `hadoop_datanode_` | `DataNodeActivity-<host>-<port>`, `DataNodeInfo`, `FSDatasetState` | `Hostname` (nur bei `DataNodeActivity`) |
| `hadoop_fsvolume_` | `DataNodeVolume-<pfad>` | `Volume` mit dem Datenpfad |
| `hadoop_namenode_` | `NameNodeActivity` | |
| `hadoop_namenode_ha_active` | `NameNodeStatus`, `1` für aktiv, `0` für Standby | |
| `hadoop_fsnamesystem_` | `FSNamesystemState`, aus `FSNamesystem` nur eine feste Liste von Attributen | |
| `hadoop_retrycache_` | `RetryCache.*` | |
| `hadoop_journalnode_` | `Journal-<namespace>` | |
| `hadoop_yarn_clustermetrics_` | `ClusterMetrics` (ResourceManager) | |
| `hadoop_yarn_queue_` | `QueueMetrics` | `q0`, `q1` mit den Queue-Ebenen |
| `hadoop_nodemanager_` | `NodeManagerMetrics` | |
| `hadoop_jvm_` | `JvmMetrics` (alle Dienste) | |
| `hadoop_rpc_`, `hadoop_rpcdetailed_` | `RpcActivityForPort<n>`, `RpcDetailedActivityForPort<n>` | `port` |

`FSNamesystem` und `FSNamesystemState` haben einige gleichnamige Attribute. Damit keine doppelten Zeitreihen entstehen, übernimmt die Regel für `FSNamesystem` nur Attribute, die es in `FSNamesystemState` nicht gibt, etwa `MissingBlocks`, `CorruptBlocks` und `TransactionsSinceLastCheckpoint`.

## Eigenschaften der Regeln

- `lowercaseOutputName: false`: Der Attributname bleibt im Metriknamen so, wie Hadoop ihn liefert, zum Beispiel `hadoop_fsnamesystem_CapacityTotal`.
- Alle Regeln setzen `type: GAUGE`, auch für Zähler. `rate()` und `increase()` funktionieren auf diesen Serien, Prometheus und Grafana kennzeichnen sie aber nicht als Counter.
- `ssl: false`: Der Agent liefert `/metrics` über HTTP ohne TLS.
