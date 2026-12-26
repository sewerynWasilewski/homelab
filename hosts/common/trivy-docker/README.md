# Trivy for Docker hosts

Kubernetes images are scanned by Trivy Operator (`kubernetes/argocd/apps/trivy-operator.yaml`).
Containers that run directly in Docker on the VMs are covered by this
daily timer instead.

`trivy-docker-scan` (Python, no dependencies) lists the images of running
containers, scans each with Trivy - itself run as a container
(`mirror.gcr.io/aquasec/trivy`, same version as the operator, DB cached in
`/var/cache/trivy`, shared with the host scanner in `../trivy-host/`;
in client mode - `/etc/trivy-client.env`, see `../trivy-host/README.md` -
only a small analysis cache stays there) - and writes `/var/lib/node_exporter/textfile/trivy.prom`.

The metrics use the **same names and labels as Trivy Operator**
(`trivy_image_vulnerabilities`, `trivy_vulnerability_id`,
`trivy_image_exposedsecrets`) plus `runtime="docker"`; the in-cluster Alloy
adds `runtime="k8s"` to the operator's. So one dashboard (Grafana ->
**Container security (Trivy)**, filter *Runtime*) and one set of alerts
(`mimir/rules/trivy-alerts.yml`) cover both.

Extra metrics: `trivy_image_containers` (containers per image),
`trivy_docker_scan_success`, `trivy_docker_last_run_timestamp_seconds`.

Runs on: proxy, services. (Immich and wordpress-01 run Docker too but have
no Alloy yet.)

## Install / update

```sh
cd hosts/common/trivy-docker
tar cf - trivy-docker-scan.py trivy-docker-scan.service trivy-docker-scan.timer | ssh root@<host> '
  d=$(mktemp -d); tar xf - -C $d
  install -m 0755 $d/trivy-docker-scan.py /usr/local/bin/trivy-docker-scan
  install -m 0644 $d/trivy-docker-scan.service $d/trivy-docker-scan.timer /etc/systemd/system/
  rm -rf $d; systemctl daemon-reload
  systemctl enable --now trivy-docker-scan.timer; systemctl start trivy-docker-scan.service'
```

Requires the `textfile` block in the host's Alloy `prometheus.exporter.unix`
(see `hosts/common/inventory/README.md`).
