# Software inventory

One place to answer "which hosts still run version X of package Y" and
"what is waiting to be patched", without ssh-ing into every machine.

`node-inventory.sh` runs hourly (systemd timer) on every host and writes
Prometheus metrics to `/var/lib/node_exporter/textfile/inventory.prom`.
Alloy's `prometheus.exporter.unix` reads that directory (`textfile` block)
and ships the metrics to Mimir with the host's usual labels.

| Metric | Meaning |
|---|---|
| `inventory_package_info{package,version,arch}` | every installed dpkg package |
| `inventory_package_upgradable_info{package,installed,candidate,security}` | packages with a newer candidate |
| `inventory_packages_upgradable{kind="all"\|"security"}` | counts of the above |
| `inventory_kernel_info{running,latest}` | running vs newest installed kernel |
| `inventory_reboot_required` | `/var/run/reboot-required` exists or a newer kernel is installed |
| `inventory_container_info{container,image,image_id,state}` | Docker containers (hosts with Docker) |
| `inventory_apt_lists_age_seconds` | how fresh the apt lists are (the script runs `apt-get update`) |
| `inventory_last_run_timestamp_seconds` | liveness of the timer |

Kubernetes images come from kube-state-metrics (`kube_pod_container_info`),
nothing extra is needed for them.

- Dashboard: Grafana -> **Software inventory** (`kubernetes/helm_charts/monitoring/grafana/dashboards/inventory.json`).
- Alerts: `kubernetes/helm_charts/monitoring/mimir/rules/inventory-alerts.yml`
  (security updates or reboot pending > 7 days, stale inventory, stale apt lists).

## Where it runs

Proxmox host, proxy, services, all k8s nodes. On the k8s nodes the
in-cluster Alloy DaemonSet reads `/host/var/lib/node_exporter/textfile`.

Immich (10.10.10.11) and wordpress-01 (10.10.10.12) have no Alloy yet, so
they are not covered.

## Install / update on a host

```sh
cd hosts/common/inventory
tar cf - node-inventory.sh node-inventory.service node-inventory.timer | ssh root@<host> '
  d=$(mktemp -d); tar xf - -C $d
  install -m 0755 $d/node-inventory.sh /usr/local/bin/node-inventory
  install -m 0644 $d/node-inventory.service $d/node-inventory.timer /etc/systemd/system/
  rm -rf $d; systemctl daemon-reload
  systemctl enable --now node-inventory.timer; systemctl start node-inventory.service'
```

The host's Alloy config needs the `textfile { directory = "/var/lib/node_exporter/textfile" }`
block inside `prometheus.exporter.unix` (already in every config in this repo).
