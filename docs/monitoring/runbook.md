# Monitoring runbook

Every alert e-mail links to a section of this page. The heading of a section is the `runbook` annotation of the alert
(lower case, spaces become dashes). Start with the checks at the top, then go to the section of the alert.

## Before you start

Commands run on the master node (or anywhere with the kubeconfig of the cluster).

```bash
kubectl -n monitoring get pods                                       # all Running and ready?
kubectl -n monitoring port-forward svc/grafana 3000:80               # http://localhost:3000 (user admin)
kubectl -n monitoring port-forward svc/prometheus-server 9090:80     # http://localhost:9090 /alerts /targets
kubectl -n monitoring port-forward svc/prometheus-alertmanager 9093:9093   # silences, active alerts
```

Grafana dashboards of the folder **OpenCRVS**: *Infrastructure*, *Services (APM)*, *Logs and security*.
In **Explore**, data sources **Prometheus**, **Loki** (logs) and **Jaeger** (traces) answer most questions.
If `monitoring_grafana_host` is set, Grafana is at `https://grafana.<domain>`.

An alert fired and you want to know why: open the Prometheus **Alerts** page, click the alert, the expression is shown;
click the expression to graph it.

Silence an alert during planned work: Alertmanager UI, **Silences**, **New silence**, matcher `alertname=...`,
and a duration. Silences are not stored in the repository.

## CPU under heavy load

**Alert**: `CPUUnderHeavyLoad`. A node used more than 70 % CPU for a minute. Warning.

1. Dashboard *Infrastructure*, panel *CPU usage*: which node, since when, one spike or constant.
2. Which pods use it: `kubectl top pods -A --sort-by=cpu | head` (needs metrics-server) or Explore:
   `topk(10, sum by (namespace, pod) (rate(container_cpu_usage_seconds_total{container!=""}[5m])))`.
3. A planned job (reindex, import, backup)? Wait for it to finish. A pod in a loop? Look at its logs and restarts
   (`kubectl logs`, panel *Pod restarts*).
4. Constant load: the node is too small. Add CPU or move workloads (see the scaling section of the Kubernetes
   documentation of OpenCRVS).

## Disk space

**Alerts**: `RootFilesystemSpaceLow`, `RootFilesystemSpaceCritical`, `DataPartitionSpaceLow`,
`DataPartitionSpaceCritical`. Low: 50 to 70 % used (warning). Critical: 70 % or more. Used is what `df` shows.
The label `mountpoint` says which: `/` is the root file system, `/data` the data partition.

1. Which node and which mount point (the e-mail says).
2. Log in to the node: `df -h`, then find what grew: `sudo du -xh --max-depth=2 / | sort -h | tail -20`
   (use `/data` for the data partition).
3. Typical causes on `/`: container images (`sudo crictl rmi --prune`), journal (`sudo journalctl --vacuum-size=500M`),
   old logs below `/var/log`, core dumps. On `/data`: database volumes, backups kept locally, the monitoring data
   (check the panel *Monitoring volumes used*; reduce `monitoring_*_retention` and run the playbook).
4. Do not delete database files by hand. If the data partition is the problem, extend the volume (cloud disk resize
   then `resize2fs`/`xfs_growfs`; for the encrypted partition grow the LUKS container first).
5. The alert resolves by itself 5 minutes after the usage falls below the threshold.

## Monitoring no data

**Alerts**: `RootFilesystemNoData` (warning), also useful for any "NoData" alert. Prometheus has no value of the root
file system size for 10 minutes. The check is blind.

1. `kubectl -n monitoring get pods -o wide | grep node-exporter`: a node-exporter pod on every node?
2. Prometheus **Status > Targets**: the job `kubernetes-service-endpoints` (node-exporter) is up for that node?
   If not, see *Monitoring target down*.
3. On a local test cluster (minikube, OrbStack) the root file system is an overlay and is not reported. That is
   expected there, silence the alert.

## Data partition missing

**Alert**: `DataPartitionNoData` (critical). There was no `/data` mount reported for 10 minutes. On a production node
this usually means **the partition is not mounted**: the encrypted partition is locked after a reboot, or the disk is
gone. Databases and backups on it are down.

1. Log in to the node: `findmnt /data`, `lsblk`, `sudo systemctl status` for the unlock service.
2. After a reboot the LUKS partition must be unlocked (see the infrastructure documentation on boot unlock,
   `decrypt.sh` / the backup server unlock). Unlock and mount, then `kubectl get pods -A | grep -v Running`.
3. Hardware or cloud disk detached: re-attach in the provider console, then step 2.
4. If the node has no `/data` partition by design, replace the rule file as described in the setup guide.
5. Check also whether node-exporter is running (see *Monitoring no data*).

## Backup job failed

**Alert**: `BackupJobFailed` (critical). A Job with `backup` in its name has failed pods, or its pod cannot start
(CrashLoopBackOff, ImagePullBackOff, ...).

1. `kubectl get jobs,pods -A | grep backup` and `kubectl -n <namespace> describe job <job>`.
2. Logs: `kubectl -n <namespace> logs job/<job>` (or Grafana, *Logs and security*, panel *Backup logs*).
3. Common causes: backup server not reachable (SSH, firewall, host key changed: see the backup SSH host key
   documentation), no space on the backup server, wrong credentials or permissions, a dependency pod (postgres,
   Elasticsearch) not ready, image cannot be pulled.
4. Fix the cause, then run a new backup right away: `kubectl -n <namespace> create job --from=cronjob/<cronjob> backup-manual-$(date +%s)`.
5. Delete the failed job so the alert resolves: `kubectl -n <namespace> delete job <failed job>` (failed jobs are
   kept until the history limit removes them).

Do not leave this alert open: without a backup there is no recovery.

## Restore job failed

**Alert**: `RestoreJobFailed` (critical). Same as the backup alert for Jobs with `restore` in the name.

1. `kubectl get jobs,pods -A | grep restore`, then `describe` and `logs` as above.
2. A restore is run by a person or a workflow: find who started it and tell them. Check that the backup archive
   exists and is complete, that the encryption passphrase is the right one, and that the target is empty or
   expected to be replaced.
3. Do not start a second restore on the same target before the first has been understood.
4. Delete the failed job when the problem is solved.

## Error in service

**Alert**: `ErrorInService` (warning). A service reported at least one failed request in 5 minutes (server side span
with status error). The e-mail names the service.

1. Grafana *Services (APM)*: error rate and the panel *Error logs of the selected services*.
2. Jaeger (Explore, data source **Jaeger**, or the *Logs* panel link on a `trace_id`): search the service, tag
   `error=true`, open a trace. The failing span has the message, and the **Logs for this span** button shows the logs.
3. Loki: `{service_name="<service>"} | level="error"`.
4. One error after a deployment or a user typo is normal and resolves after 5 minutes. Repeated errors: check the
   recent deployments, the dependencies of the service (database, Elasticsearch, other services) and its
   restarts.
5. A service that is down sends no errors at all. The *Infrastructure* dashboard (*Pods not running*) shows that.

## Monitoring target down

**Alert**: `MonitoringTargetDown` (warning). Prometheus cannot scrape a target for 10 minutes. The labels `job` and
`instance` say which.

1. Prometheus **Status > Targets**, filter on the job, read the error.
2. `kubectl -n monitoring get pods`, `describe` and `logs` of the pod behind it (node-exporter,
   kube-state-metrics, the pod of an application with a scrape annotation).
3. Connection refused or timeout between namespaces: a NetworkPolicy or firewall rule blocks Prometheus.
4. A pod that was removed on purpose leaves a target only until Prometheus refreshes discovery.

## Node not ready

**Alert**: `KubernetesNodeNotReady` (critical). The kubelet of a node has not reported Ready for 5 minutes.
The disk, CPU and target alerts of this node are held back while it is active.

1. `kubectl get nodes`, `kubectl describe node <node>` (Conditions, Events).
2. Reach the node over SSH. If it does not answer, check the hosting console: crashed, rebooting, disk full or
   network cut.
3. On the node: `sudo systemctl status kubelet containerd`, `sudo journalctl -u kubelet -n 100`. Restart
   `kubelet` if it is stuck. Full disk: see *Disk space*.
4. After a reboot of a node with an encrypted `/data`, the partition must be unlocked first (see *Data partition missing*).
5. When the node is back and Ready, pods return by themselves. Check `kubectl get pods -A | grep -v Running`.

## Monitoring storage filling

**Alert**: `MonitoringStorageFilling` (warning). A volume of the monitoring stack has been more than 85 % full
for 15 minutes (the PVC name is in the e-mail).

1. Dashboard *Infrastructure*, panel *Monitoring volumes used*: which component.
2. Loki or Jaeger are the usual ones. Either reduce retention (`monitoring_loki_retention`,
   `monitoring_jaeger_trace_ttl`, `monitoring_prometheus_retention`) or grow the volume (`monitoring_*_storage_size`;
   for PVCs the StorageClass must allow expansion, for hostPath volumes the directory is on the node disk).
   Then run the playbook.
3. A sudden jump: one service logs too much. Grafana, *Logs and security*, panel *Log volume by namespace*, then fix
   the service or exclude it in the agent configuration.

## Otel collector dropping data

**Alert**: `OtelCollectorDroppingData` (warning). A collector refused or failed to send telemetry for 10 minutes.
Logs, metrics or traces are missing in that time.

1. `kubectl -n monitoring logs deploy/otel-gateway --tail=100` and the agent
   `kubectl -n monitoring logs ds/otel-agent-agent --tail=100`. Errors name the exporter that fails
   (`otlp/jaeger`, `otlphttp/loki`, `otlphttp/prometheus`).
2. The target pod (Loki, Jaeger, Prometheus) must be Running and ready. A full Loki volume rejects writes (see
   *Monitoring storage filling*). Loki rejecting lines as too old or too many streams is shown in its log.
3. If the collector log says `data refused due to high memory usage`, the collector is over its memory limit: raise
   the limit in `otel-gateway-values.yaml` (or the agent values) and run the playbook. This is not counted by the
   alert itself, the failed exports it follows are.

## Errors in backup logs

**Alert**: `ErrorsInBackupLogs` (warning). A container named `backup` logged the word "error" in the last 24 hours.
The alert is checked every hour and stays until the line is a day old.

1. Grafana *Logs and security*, panel *Backup logs*, or `{k8s_container_name="backup"} |~ "(?i)error"` in Explore.
2. If the job has failed too, follow *Backup job failed*. A job can finish and still log warnings: judge whether
   the backup is complete (the size and date of the newest archive on the backup server).
3. After the cause is fixed and a good backup exists, the alert ends by itself after 24 hours. To end it earlier,
   create a silence in Alertmanager.

## Errors in restore logs

**Alert**: `ErrorsInRestoreLogs` (warning). Same as above for the container `restore`. Follow *Restore job failed*.

## Successful SSH login

**Alert**: `SuccessfulSSHLogin` (event, warning). Someone logged in over SSH. The e-mail gives user, source address and
node. Sent at once.

1. Expected? Compare with the people and automation (the provisioning user `provision`, backup user, support
   sessions) that may log in.
2. Details of the session: Grafana, *Logs and security*, panel *SSH and sudo*, or
   `{service_name="host-auth"} |= "<user>"`.
3. Not expected: treat as a security incident. Lock the account (`sudo usermod -L <user>`), end the session
   (`sudo pkill -KILL -u <user>`), keep the logs, rotate the keys and secrets that the user could read, inform the
   security contact of your organisation.

## Reboot required

**Alert**: `RebootRequired` (warning). The node reported (syslog marker `opencrvs-reboot-required`, written by a cron
job) that updates need a reboot. Sent once, then every 24 hours while the marker is seen.

1. Choose a time. The node is a Kubernetes node: drain it first on multi-node clusters:
   `kubectl drain <node> --ignore-daemonsets --delete-emptydir-data`.
2. Reboot: `sudo reboot`. On nodes with an encrypted `/data` unlock it after the boot (see *Data partition missing*).
3. `kubectl uncordon <node>` and check `kubectl get pods -A | grep -v Running`.
4. The alert ends 30 minutes after the marker line, which the cron job no longer writes after the reboot.

---

## Routine tasks

**Check that alerting works end to end**: the alert `Watchdog` always fires. In Alertmanager (port-forward 9093) it is
listed. If `monitoring_watchdog_url` is set, the external service gets a call every few minutes and warns you
when they stop. To test e-mails: create a failing job whose name contains `backup`
(`kubectl create job backup-test --image=busybox -- sh -c 'exit 1'`), wait two minutes, delete it afterwards.

**Reload rules after a change**: `ansible-playbook ... --tags monitoring-alerts`. Check: Prometheus **Status > Rules**,
and `kubectl -n monitoring logs loki-0 | grep -i rule`.

**Upgrade the stack**: see "Operating" in the [setup guide](README.md#5-operating).

**Restart a component**: `kubectl -n monitoring rollout restart deploy/<name>` (`prometheus-server`, `grafana`, `jaeger`,
`otel-gateway`, `alert-adapter`) or `statefulset/loki`, `statefulset/prometheus-alertmanager`. The agent is a DaemonSet:
`kubectl -n monitoring rollout restart ds/otel-agent-agent`.

**Alerts do not arrive by e-mail**:
1. Alertmanager UI: is the alert listed? If not, Prometheus or Loki do not send it: Prometheus **Status > Alertmanager
   Discovery** shows the Alertmanager it uses; `kubectl -n monitoring logs loki-0 | grep -i alertmanager`.
2. Listed but no mail: `kubectl -n monitoring logs prometheus-alertmanager-0 -c alertmanager | grep -i notify`. SMTP
   errors (authentication, TLS, host) are shown there. With `countryconfig` delivery check
   `kubectl -n monitoring logs deploy/alert-adapter` and the countryconfig `/email` endpoint.
3. The SMTP password is in the Secret `alertmanager-smtp`; after changing it run the playbook.

**Grafana password lost**: the variable `monitoring_grafana_admin_password` only sets the password when Grafana
creates its database, so changing it later does not change a running installation. Reset it in the pod (and set the
variable to the same value): `kubectl -n monitoring exec deploy/grafana -c grafana -- grafana cli admin reset-admin-password '<new>'`.

**Delete the whole stack** (data included): `helm uninstall` the releases `prometheus loki jaeger otel-gateway
otel-agent grafana` in the namespace `monitoring`, then delete the namespace, the hostPath directories on the node
(`monitoring_host_path_base`) and the PersistentVolumes `monitoring-*`.
