# Monitoring stack

Logs, metrics, traces and alerts for an OpenCRVS Kubernetes environment. It replaces the ELK based monitoring
(Filebeat, Metricbeat, APM Server, Kibana alerting, ElastAlert) of the dependencies chart. Background and the decision
are in [opencrvs-core#6499](https://github.com/opencrvs/opencrvs-core/issues/6499).

| Need | Component | Chart |
| --- | --- | --- |
| Receive OTLP from OpenCRVS services, route and enrich telemetry | OpenTelemetry Collector, gateway (Deployment) | `opentelemetry-collector` |
| Collect container logs, `/var/log/auth.log` and `/var/log/syslog` of every node | OpenTelemetry Collector, agent (DaemonSet) | `opentelemetry-collector` |
| Metrics, alert rules on metrics | Prometheus, kube-state-metrics, node-exporter | `prometheus` |
| Alert routing, e-mail, silences | Alertmanager | `prometheus` |
| Logs, alert rules on logs | Loki (single binary) with its ruler | `loki` |
| Traces | Jaeger v2 (Badger storage) | `jaeger` |
| Dashboards, one place to look at everything | Grafana | `grafana` |

Everything runs in the namespace `monitoring` and is installed by one Ansible playbook:
[`infrastructure/server-setup/monitoring.yml`](../../infrastructure/server-setup/monitoring.yml).

Other documents: [adding or changing alerts](adding-alerts.md), [runbook](runbook.md) (linked from every alert e-mail).

```
 OpenCRVS services ──OTLP 4317/4318──▶ otel-gateway ──traces──▶ Jaeger
                                           │  └─ span metrics ─┐
                                           │                   ▼
 kubelet / cAdvisor / node-exporter / ─────┼────metrics───▶ Prometheus ──alerts──▶ Alertmanager ──▶ e-mail
 kube-state-metrics                        │                   ▲                        ▲            or countryconfig /email
                                           └──logs, events──▶ Loki ──ruler alerts──────┘
 every node: otel-agent (container logs, auth.log, syslog) ───────▲
                                  Grafana reads Prometheus, Loki, Jaeger, Alertmanager
```

## 1. What you need

- A Kubernetes cluster created with this repository (or any cluster) and the `master` host of the inventory with a
  kubeconfig. The playbook runs on the master, like the other playbooks.
- **Helm 3** on the master. The Ansible module `kubernetes.core.helm` rejects Helm 4. `helm_version` in
  `group_vars/all.yml` already installs Helm 3, see `monitoring_helm_binary` below if your machine has another one.
- Ansible with the `kubernetes.core` collection (already required by the other playbooks) and the Python `kubernetes`
  package on the master.
- About 2 CPU and 4 GB of memory for the monitoring pods, and disk for the data (defaults: 20 GiB metrics, 30 GiB logs,
  10 GiB traces).
- For alert e-mails either an SMTP server (the same one as `login-alert`, see `smtp_*` in the inventory variables)
  or a countryconfig service that serves `POST /email`.

## 2. Try it locally first (30 minutes)

The playbook can run against a local cluster, such as minikube, OrbStack or kind. Everything stays on your machine,
alerts are caught by Mailpit (a test SMTP server with a web UI).

```bash
# 1. a cluster, with its own kubeconfig so you cannot touch another one by accident
export KUBECONFIG=$PWD/poc-kubeconfig
minikube start -p ocrvs-obs-poc --cpus 4 --memory 6144 --kubernetes-version v1.34.0
kubectl config current-context        # must print ocrvs-obs-poc

# 2. Helm 3 must be the helm of your shell (check: helm version --short)
cd infrastructure/server-setup

# 3. deploy
ansible-playbook -i files/monitoring/poc/inventory.yml monitoring.yml \
  -e @files/monitoring/poc/vars.yml -e monitoring_kubeconfig=$KUBECONFIG

# 4. look at it
kubectl -n monitoring get pods
kubectl -n monitoring port-forward svc/grafana 3000:80 &              # http://localhost:3000  admin / password of poc/vars.yml
kubectl -n monitoring port-forward svc/prometheus-server 9090:80 &    # http://localhost:9090/alerts
kubectl -n monitoring port-forward svc/prometheus-alertmanager 9093:9093 &
kubectl -n monitoring port-forward svc/mailpit 8025:8025 &            # http://localhost:8025  alert e-mails
```

`files/monitoring/poc/inventory.yml` runs the playbook on your own machine (`ansible_connection: local`).
`files/monitoring/poc/vars.yml` holds PoC values: weak password, small volumes, Mailpit as SMTP server.
**Never use them outside a local test.**

Local clusters have no `/data` partition and (minikube, OrbStack) an overlay root file system, so
`RootFilesystemNoData` and `DataPartitionNoData` fire after 10 minutes. That is the alert working, not a failure.

Try the alerts: the Watchdog alert is always firing (open `http://localhost:9093`). To see a real e-mail, start a
failing job whose name contains `backup`:

```bash
kubectl create job postgres-backup-test --image=busybox -- sh -c 'echo error; exit 1'
```

`BackupJobFailed` fires after about 1.5 minutes and the e-mail appears in Mailpit.
Delete the job again, the alert resolves and a "RESOLVED" e-mail follows.

Remove everything: `minikube delete -p ocrvs-obs-poc`.

## 3. Deploy to an environment

### 3.1 Variables

Defaults are in the block "Monitoring stack" of
[`group_vars/all.yml`](../../infrastructure/server-setup/group_vars/all.yml). Set your values where you set the other
playbook variables of the environment (`alert_email`, `smtp_*`, `kube_cluster_env`: inventory variables or `-e @file`)
and keep secrets in an `ansible-vault` file.

| Variable | Default | Meaning |
| --- | --- | --- |
| `monitoring_domain` | `""` (required) | Name of the environment, used in e-mail subjects, for example `farajaland.opencrvs.org` |
| `monitoring_grafana_admin_password` | `""` (required, 12+ characters) | Password of the Grafana user `admin`. Put it in the vault |
| `monitoring_grafana_host` | `""` | When set, an Ingress for Grafana is created (`grafana.<domain>`). Empty: reach Grafana with `kubectl port-forward` |
| `monitoring_grafana_ingress_class`, `monitoring_grafana_ingress_tls_secret` | `traefik`, `""` | Ingress settings |
| `monitoring_alert_delivery` | `smtp` | `smtp` or `countryconfig`, see 3.2 |
| `alert_email`, `smtp_from`, `smtp_host`, `smtp_port`, `smtp_user`, `smtp_password`, `smtp_secure` | from `login-alert` | Receiver and SMTP server for `smtp` delivery |
| `monitoring_countryconfig_email_url` | `""` | URL of `POST /email` for `countryconfig` delivery |
| `monitoring_alert_repeat_interval` | `12h` | How often a still-firing alert is sent again |
| `monitoring_watchdog_url` | `""` | URL that is called every few minutes while the pipeline is healthy (healthchecks.io, Uptime Kuma). A missing call tells you that monitoring itself is down |
| `monitoring_runbook_url` | this repository | Base URL of the runbook linked in e-mails |
| `monitoring_prometheus_retention`, `monitoring_loki_retention`, `monitoring_jaeger_trace_ttl` | `30d`, `744h`, `168h` | Retention |
| `monitoring_*_storage_size` | see file | Volume sizes |
| `monitoring_storage_class` | `""` | StorageClass of all volumes (empty = cluster default) |
| `monitoring_host_path_base`, `monitoring_storage_node` | `""` | Store data in hostPath volumes below this directory on this node, see 3.3 |
| `monitoring_otlp_cors_origins` | `[]` | Browser origins that may send OTLP over HTTP |
| `monitoring_helm_binary` | unset | Path of a Helm 3 binary when the default `helm` is not Helm 3 |
| `monitoring_*_chart_version` | pinned | Chart versions. Change them in a pull request, run the tests, then deploy |

### 3.2 Alert delivery

- `smtp` (default): Alertmanager sends the e-mail itself. The SMTP password is stored in the Secret
  `alertmanager-smtp` and read from a file, it is not part of the Helm values.
- `countryconfig`: Alertmanager calls a small adapter pod (`alert-adapter`, a Python script from a ConfigMap) that
  posts `{subject, html, from, to}` to `monitoring_countryconfig_email_url`. This is what ElastAlert did with
  `NOTIFICATION_TYPE=post2`, so countryconfig needs no change. The adapter is needed because the Alertmanager webhook
  payload has another shape. Alertmanager retries when the adapter returns an error.

Both delivery modes send one e-mail per alert, with the subject
`<domain>: FIRING: <summary> 🚨` and a link to the runbook.

### 3.3 Where the data is stored

Logs and traces can contain personal data. Store them on the encrypted partition:

```yaml
monitoring_host_path_base: /data/monitoring
monitoring_storage_node: <name of the node that has /data>
```

The playbook then creates one hostPath PersistentVolume per component, pinned to that node, and runs a short Job
that sets the owners (65534, 10001, 472). Alternatively set `monitoring_storage_class` to a StorageClass of your
cluster. Do not store monitoring data on an unencrypted disk.

### 3.4 Run

```bash
cd infrastructure/server-setup
ansible-playbook -i <inventory> monitoring.yml -e @<vars> --ask-vault-pass
```

The run ends with a verification step (all pods ready, the Prometheus rules are loaded). It is safe to run again:
the second run changes nothing but the permissions Job.

Tags: `monitoring-alerts` only updates the alert rules and the Alertmanager configuration (20 seconds, no restarts,
the rules are hot reloaded), `monitoring-dashboards` only the Grafana dashboards, `monitoring-verify` only the check.

### 3.5 Send telemetry from OpenCRVS

In the opencrvs-services values of the environment set:

```yaml
otel:
  enabled: true
  deployment_environment: <env>
  exporter_otlp_endpoint: "otel-gateway.monitoring.svc.cluster.local:4317"
```

Previously this pointed to `opentelemetry-collector.opencrvs-deps-<env>.svc.cluster.local:4317`. If your cluster uses
NetworkPolicies, allow egress from the OpenCRVS namespace to the namespace `monitoring`, port 4317 (4318 for HTTP).
After the change: Jaeger lists the services (`Services (APM)` dashboard in Grafana), and `Application logs` shows their
logs with the `trace_id` link to Jaeger.

The services log as JSON (pino). The agent parses `level`, `trace_id` and `span_id`, so a log line links to its trace
and a trace links to the logs of its time window.

When the ELK dependencies are switched off, remove `elasticsearch`, `kibana`, `filebeat`, `metricbeat`, `apm-server`
and `elastalert` from the dependencies values only after the new stack has run for some days next to them.

## 4. What is monitored and how it is alerted

Grafana folder **OpenCRVS** has three dashboards:

- **Infrastructure**: alerts firing, node and pod health, CPU, memory, disks (with the 50 % and 70 % lines), network,
  backup and restore jobs, volumes of the monitoring stack.
- **Services (APM)**: rate, errors and latency per service from traces, same expression as `ErrorInService`.
- **Logs and security**: errors, application logs, backup and restore logs, SSH logins, Kubernetes events.

### 4.1 The ported alerts

All 10 alerts of the ELK setup exist. The ninth rule of the Kibana export and the tenth (`Reboot required`, added in
2.1.5) are included. Files are in `files/monitoring/rules/`.

| Kibana rule | New alert (file) | Condition | Difference |
| --- | --- | --- | --- |
| CPU under heavy load | `CPUUnderHeavyLoad` (`opencrvs-host.rules.yaml`) | node CPU used above 70 % for 1 minute, per node | Same threshold, uses node-exporter |
| Available disk space in root file system | `RootFilesystemSpaceLow` (warning), `RootFilesystemSpaceCritical` (critical), `RootFilesystemNoData` | used 50 to 70 %, used 70 % or more, no data for 10 minutes | Kibana had one rule at 50 %; the split adds severity. "Used" is calculated like `df` (reserved blocks count as used) |
| Low on available disk space in data partition | `DataPartitionSpaceLow`, `DataPartitionSpaceCritical`, `DataPartitionNoData` | same, for the mount point `/data` | A missing `/data` partition is now an alert (critical). A cluster without a `/data` partition has to replace the file `opencrvs-host.rules.yaml` in `environments/<env>/monitoring/rules/prometheus/` with a copy that lacks the `DataPartition*` rules |
| Backup job failed | `BackupJobFailed` (`opencrvs-backup.rules.yaml`) | Job with `backup` in its name has failed pods, or its pod is in CrashLoopBackOff, ImagePullBackOff and similar | Uses Kubernetes state instead of searching events |
| Restore job failed | `RestoreJobFailed` | same, name contains `restore` | |
| Errors in backup logs | `ErrorsInBackupLogs` (`opencrvs-logs.rules.yaml`, Loki) | container `backup` logged `error` (case insensitive) in the last day, checked hourly | Stays firing until the line is 1 day old |
| Errors in restore logs | `ErrorsInRestoreLogs` (Loki) | same, container `restore` | |
| Error in service | `ErrorInService` (`opencrvs-services.rules.yaml`) | at least one failed server-side span of a service in 5 minutes | Based on traces (span metrics) instead of the APM index |
| Successful SSH login | `SuccessfulSSHLogin` (Loki) | `Accepted ... for <user> from <ip>` in `auth.log`, checked every minute | Sent immediately, user and source IP are in the e-mail |
| Reboot required | `RebootRequired` (Loki) | marker `opencrvs-reboot-required` in syslog during the last 30 minutes, per node | Same marker written by `tasks/all/reboot-alert.yml` |

Added: `Watchdog` (heartbeat), `MonitoringTargetDown`, `KubernetesNodeNotReady` (inhibits the node alerts),
`MonitoringStorageFilling`, `OtelCollectorDroppingData`.

Routing (in `files/monitoring/alertmanager-config.yaml`): one notification per alert; SSH logins and reboot notices are
sent without delay; a node that is not ready silences the disk, CPU and target alerts of that node.

## 5. Operating

Common commands and what to do when an alert fires: [runbook](runbook.md). The most important ones:

```bash
kubectl -n monitoring get pods                         # everything Running?
kubectl -n monitoring port-forward svc/grafana 3000:80  # open http://localhost:3000
kubectl -n monitoring port-forward svc/prometheus-server 9090:80   # Status > Rules, Alerts, Targets
```

**Upgrades**: change the chart versions in `group_vars/all.yml`, read the release notes of the charts, test on the local
PoC, run the playbook. Chart repositories: Prometheus, Jaeger and OpenTelemetry in their own repositories; the OSS
charts of **Loki and Grafana are in the community repository** `https://grafana-community.github.io/helm-charts`
(the old `grafana.github.io` entries are deprecated or enterprise only).

**Backups**: dashboards and alert rules are files in this repository. The data (metrics, logs, traces) is not backed up
by the stack; with `monitoring_host_path_base` the directory below `/data/monitoring` can be added to the server backup.
Losing it loses history, not the configuration.

## 6. Security

- The namespace `monitoring` is labelled `pod-security.kubernetes.io/enforce: privileged`. The log agent runs as root
  and mounts `/var/log` of the node read only, because it needs `/var/log/pods`, `auth.log` and `syslog`. node-exporter
  needs host access as well. Nothing else is privileged.
- Grafana has the user `admin` only. Put the Ingress behind the same access rules as your other admin tools. The
  password is read from a Secret created by the playbook.
- Alertmanager, Prometheus, Loki and Jaeger have no authentication of their own and are only reachable inside the
  cluster. Do not expose them with an Ingress.
- Logs and traces may contain personal data of citizens. Use the encrypted partition (3.3) and the retention values.
- NetworkPolicies for the namespace are **not** part of this change and were not tested (minikube does not enforce
  them). With Calico a sensible policy allows ingress to the gateway (4317, 4318) from the OpenCRVS namespaces and to
  Grafana from the ingress controller, and denies the rest.

## 7. Known limits

- Single replica of everything, Jaeger with local Badger storage. This is sized for the OpenCRVS single-site
  deployment. Larger installations need Loki object storage and Jaeger with Elasticsearch or OpenSearch.
- Servers outside the Kubernetes cluster (dedicated backup or database hosts) are not scraped. Their auth log is not
  collected either; the SSH login alert covers the nodes of the cluster.
- `ErrorsInBackupLogs` and `ErrorsInRestoreLogs` use a one day window, so they stay firing for a day after one error line.
- Node alert labels: Prometheus uses `instance` (the node name), Loki uses `k8s_node_name`. They show the same names.
- Kubernetes events are stored as logs of the service `kubernetes-events`.
- Verified on a local test cluster (minikube, Kubernetes 1.34): full deployment, hostPath storage, both delivery modes,
  idempotent second run, rule unit tests, live firing of BackupJobFailed, RestoreJobFailed, ErrorsInBackupLogs,
  ErrorsInRestoreLogs, ErrorInService, SuccessfulSSHLogin, RebootRequired, RootFilesystemNoData,
  DataPartitionSpaceCritical, the CPU expression (with a lower threshold) and all dashboard queries. Not verified:
  a multi-node cluster, an Ingress with TLS, NetworkPolicies, real SMTP servers and a real countryconfig.

## 8. Test the rules without a cluster

```bash
infrastructure/server-setup/files/monitoring/run-rule-tests.sh
```

Needs only Docker. It checks the syntax of all Prometheus rules and runs the unit tests in
`files/monitoring/tests/`. Rules in Loki (LogQL) cannot be checked offline; test them in Grafana Explore first,
see [adding alerts](adding-alerts.md).
