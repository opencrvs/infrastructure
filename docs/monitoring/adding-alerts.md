# Adding and changing alerts

An alert is a file. Prometheus evaluates rules on **metrics**, the Loki ruler evaluates rules on **logs**. Both send
firing alerts to Alertmanager, which sends the e-mail. No pod is restarted when you change a rule: the rule files are
ConfigMaps that Prometheus and Loki reload within a minute.

| Where the signal is | Rule type | Folder |
| --- | --- | --- |
| Metric (CPU, disk, pod state, job state, request errors from traces) | PromQL | `files/monitoring/rules/prometheus/` |
| Log line (error text, login, notice in syslog) | LogQL | `files/monitoring/rules/loki/` |

Both folders are below `infrastructure/server-setup/`. Rules for one environment only go to
`environments/<kube_cluster_env>/monitoring/rules/prometheus/` or `.../loki/` in the root of this repository. A file
there is added to the default rules; **a file with the same name replaces the default file**.

## 1. Add an alert on a metric (PromQL)

1. Find the metric. Open Grafana, **Explore**, data source **Prometheus**, type the name of what you care about
   (for example `kube_deployment_status_replicas_unavailable`) and look at the labels.
2. Write the rule in a new file, for example `files/monitoring/rules/prometheus/opencrvs-deployments.rules.yaml`:

   ```yaml
   groups:
     - name: opencrvs-deployments
       interval: 1m
       rules:
         - alert: DeploymentUnavailable
           expr: kube_deployment_status_replicas_unavailable{namespace=~"opencrvs.*"} > 0
           for: 10m                      # how long it must be true before the e-mail is sent
           labels:
             severity: warning           # warning or critical
           annotations:
             summary: "Deployment {{ $labels.deployment }} has unavailable replicas"
             description: "{{ $value }} replicas of {{ $labels.deployment }} in {{ $labels.namespace }} are unavailable."
             runbook: "deployment-unavailable"   # heading in runbook.md, lower case with dashes
   ```

3. Add a unit test (next section), then run the tests.
4. Add a section `## Deployment unavailable` to [runbook.md](runbook.md): what it means, how to check, how to fix.
5. Deploy: `ansible-playbook -i <inventory> monitoring.yml -e @<vars> --tags monitoring-alerts`
6. Check: Prometheus **Alerts** page (`kubectl -n monitoring port-forward svc/prometheus-server 9090:80`), the rule is
   listed and healthy.

Rules of thumb:

- The **subject** of the e-mail is the `summary`, so put the name of the thing in it with `{{ $labels.x }}`.
- Every alert needs `severity` and a `runbook` annotation.
- Use `for:` so that a short spike does not send an e-mail. Use 0 only for events.
- One notification is sent per alert (per label set). Keep labels that change all the time, such as pod names of a
  crash looping pod, out of `sum by (...)`, or you get a new e-mail for each new pod.
- Always also think about "no data": a disk alert is blind when the metric is missing. See `RootFilesystemNoData`.

## 2. Unit test a metric rule

Tests live in `files/monitoring/tests/opencrvs.rules.test.yaml`. A test feeds a made-up time series and says which
alerts must exist at which minute:

```yaml
tests:
  - name: Deployment with unavailable replicas fires after 10 minutes
    interval: 1m
    input_series:
      - series: 'kube_deployment_status_replicas_unavailable{namespace="opencrvs-prod", deployment="gateway"}'
        values: '0 0 1x20'            # 0, 0, then 1 for twenty minutes
    alert_rule_test:
      - eval_time: 5m                 # not yet: 10 minutes `for` is not over
        alertname: DeploymentUnavailable
        exp_alerts: []
      - eval_time: 15m
        alertname: DeploymentUnavailable
        exp_alerts:
          - exp_labels: {severity: warning, namespace: opencrvs-prod, deployment: gateway}
            exp_annotations:
              summary: "Deployment gateway has unavailable replicas"
              description: "1 replicas of gateway in opencrvs-prod are unavailable."
              runbook: "deployment-unavailable"
```

Add your rule file to `rule_files:` at the top of the test file, then run (needs Docker):

```bash
infrastructure/server-setup/files/monitoring/run-rule-tests.sh
```

`values: '0+5x10'` means "start at 0, add 5, ten times". `_` is a missing sample, `stale` ends a series.

## 3. Add an alert on a log line (LogQL)

1. Open Grafana, **Explore**, data source **Loki**. Build a query until it shows exactly the lines you want:
   `{k8s_container_name="gateway"} |= "payment failed"`. Useful labels: `k8s_namespace_name`, `k8s_container_name`,
   `k8s_pod_name`, `k8s_node_name`, `service_name` (`host-auth` for `/var/log/auth.log`, `host-syslog` for
   `/var/log/syslog`, `kubernetes-events` for Kubernetes events). JSON fields of the services (`level`,
   `trace_id`) are available as structured metadata: `{service_name="gateway"} | level="error"`.
2. Turn it into a count and compare:

   ```yaml
   # files/monitoring/rules/loki/opencrvs-payments.rules.yaml
   groups:
     - name: opencrvs-payments
       interval: 5m
       rules:
         - alert: PaymentFailures
           expr: |
             sum by (k8s_namespace_name) (
               count_over_time({k8s_container_name="gateway"} |= "payment failed" [15m])
             ) >= 5
           for: 0m
           labels:
             severity: warning
           annotations:
             summary: "Payment failures in {{ $labels.k8s_namespace_name }}"
             description: "{{ $value | printf \"%.0f\" }} failed payments in the last 15 minutes."
             runbook: "payment-failures"
   ```

3. Deploy with `--tags monitoring-alerts`. The ruler logs `updating rule file` when it picks the file up
   (`kubectl -n monitoring logs loki-0 | grep -i rule`).
4. Prove it: write a matching line (`kubectl run t --rm -it --image=busybox -- echo "payment failed"` shows the
   pattern; for a real container log into a test namespace) and wait for the evaluation interval.

LogQL rules cannot be unit tested offline. Use Explore with the same expression over a time range that contains
a known event, and test on the local PoC (see the setup guide).

The window `[15m]` and `interval` together decide when you hear about it, and how long the alert keeps firing after
the last matching line: as long as the line is inside the window. A window of 1 day (the backup and restore log
alerts) means an alert for a day.

## 4. Change who is notified and how

Edit `files/monitoring/alertmanager-config.yaml`:

- **Routes**: the first matching route wins. Match on any label, for example send critical alerts at once:

  ```yaml
  routes:
    - receiver: default
      matchers: [severity = "critical"]
      group_wait: 0s
      repeat_interval: 4h
  ```

- **A second e-mail address or another channel**: add a receiver. Receivers `default` and `watchdog` are completed by
  `tasks/monitoring/prometheus.yml`; additional receivers are plain Alertmanager configuration
  (`email_configs`, `webhook_configs`, ...). Secrets must go through a Secret file like the SMTP password, not into
  the file.
- **Inhibit**: `inhibit_rules` silence alerts that are a consequence of another (a node down hides its disk alerts).
- **Text of the e-mail**: `files/monitoring/alertmanager-templates.tmpl`.
- **Temporarily silence an alert** (a planned maintenance): Alertmanager UI, **Silences**
  (`kubectl -n monitoring port-forward svc/prometheus-alertmanager 9093:9093`). Silences are not stored in the
  repository and expire.

Deploy with `--tags monitoring-alerts`. To check a routing change before it is live:

```bash
kubectl -n monitoring exec prometheus-alertmanager-0 -c alertmanager -- \
  amtool config routes test --config.file=/etc/alertmanager/alertmanager.yml severity=critical alertname=Test
```

## 5. Add a dashboard

1. Build it in Grafana (the local PoC is the best place), **Share > Export > Export for sharing externally**, save
   the JSON.
2. Copy it to `files/monitoring/dashboards/<name>.json` (or `environments/<env>/monitoring/dashboards/` for one
   environment). Use the data source uids `prometheus`, `loki`, `jaeger`. Set `"uid"` and `"title"`, and leave
   `"id"` as `null`.
3. `ansible-playbook ... --tags monitoring-dashboards`. The sidecar of Grafana picks it up in a few seconds and
   puts it in the folder **OpenCRVS**.

Dashboards edited in the Grafana UI are not saved. The files in the repository are the truth.

## 6. Add a new source of telemetry

- **A service that already sends OTLP**: nothing to do, it is listed in Jaeger and in the span metrics after the
  first request. `ErrorInService` covers it.
- **Prometheus metrics endpoint** of an application: annotate the Service or Pod with `prometheus.io/scrape: "true"`,
  `prometheus.io/port` and `prometheus.io/path`. Prometheus discovers it (job `kubernetes-pods`, or
  `kubernetes-service-endpoints`).
- **A host log file**: add a `filelog/<name>` receiver to `files/monitoring/otel-agent-values.yaml` with a distinct
  `service.name` resource attribute, add it to the logs pipeline, then write rules on `{service_name="<name>"}`. Mount
  the directory (the agent mounts `/var/log` read only).

## 7. Checklist for a pull request

- [ ] rule file has `severity`, `summary`, `description`, `runbook`
- [ ] unit test added (PromQL) or Explore query described in the PR (LogQL)
- [ ] `run-rule-tests.sh` passes
- [ ] section added to `runbook.md` with the same slug as the `runbook` annotation
- [ ] tried on the local PoC, the e-mail looks right
- [ ] entry in `CHANGELOG.md`
