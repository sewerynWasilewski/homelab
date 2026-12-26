# Trivy for the hosts themselves (`trivy rootfs`)

Containers are covered by Trivy Operator (k8s) and `../trivy-docker/`.
This scans the **host's own filesystem**: OS packages (dpkg/rpm/apk) and
language packages found on disk (Go binaries, Python, Node...).

`trivy-host-scan` runs daily (systemd timer) with a pinned Trivy binary
(`install-trivy.sh`, sha256-verified, same version as the operator) and
writes `/var/lib/node_exporter/textfile/trivy-host.prom`, read by Alloy.

## Client mode (central server) - the default here

The vulnerability DB is ~1.9 GB on disk. Instead of one copy per host, the
hosts run Trivy in **client mode**: they only collect the package list,
and the central server - the Trivy Operator's built-in `trivy-server` in
k8s - matches it against its single DB copy and returns the result.

```
host: trivy rootfs --server https://trivy.swasilewski.pl --custom-headers "Authorization:Basic ..."
  -> Traefik on the proxy (per-client basicAuth, rate limit; DNS not Cloudflare-proxied)
  -> NodePort 30954 on the k8s workers -> trivy-server (DB on its PVC, 2Gi memory)
```

- Server URL and auth header come from `/etc/trivy-client.env` (mode 600,
  not in git), loaded by the systemd units:
  ```
  TRIVY_SERVER=https://trivy.swasilewski.pl
  TRIVY_AUTH_HEADER=Authorization:Basic <base64 of homelab:$TRIVY_CLIENT_HOMELAB_PASSWORD>
  ```
  **No space after `Authorization:`** - Trivy splits `--custom-headers` on
  the colon and does not trim, so `Authorization: Basic ...` arrives with a
  leading space and Traefik answers 401.
- One basicAuth user per client ("tenant") in `/root/traefik/auth/trivy.htpasswd`
  on the proxy - see `kubernetes/SECRETS.md`.
- Without `/etc/trivy-client.env` the script falls back to a local DB in
  `/var/cache/trivy` (for a client with no server).
- `trivy_host_scan_success{mode="server"|"local"}` shows which mode ran;
  if the cluster is down, scans fail and `TrivyHostScanFailed` fires.
- Host-side cache is now a few KB/MB; memory for matching moved to the server.
- Proxmox reaches the server via `/etc/hosts` (10.10.10.2) - no hairpin for
  traffic originating on the host itself.

Dashboard: Grafana -> **Host security (Trivy rootfs)**. Alerts: failed /
stale scans in `mimir/rules/trivy-alerts.yml`.

## What we learned (and why the script looks like this)

- **Kernel CVEs dominate.** Ubuntu tracks thousands of kernel CVEs and
  Trivy reports each one per kernel package (headers, modules, tools...)
  and per installed kernel - 68k findings on one k8s worker, 99.5% kernel.
  So kernel findings are only *counted* per kernel version
  (`trivy_host_kernel_vulnerabilities{kernel_version,running,...}`); every
  other package gets one series per CVE (`trivy_host_vulnerability_id`).
  Most of those 68k came from an **old kernel still installed** -
  `apt autoremove --purge` removes them.
- **Memory follows the number of findings**: 3.6 GB for all severities,
  1.2 GB for CRITICAL,HIGH (Ubuntu k8s node), ~200 MB on Debian. Only
  Critical/High are collected; the unit has `MemoryMax=2G`.
- **Java DB**: any `.jar`/`.pom` on disk makes Trivy download a 1.6 GB Java
  DB, and `--skip-files` does not prevent it - only `--skip-dirs` does. The
  script finds such directories itself and skips them.
- **Source packages**: vulnerabilities only carry the binary package; the
  source package (perl-base, libperl5.36 -> perl) comes from
  `--list-all-pkgs`. The dashboard groups by source package.
- **Gaps**: Proxmox kernels (`proxmox-kernel-*`) and other PVE packages are
  not in Trivy's data; Debian's kernel is not reported either. Trivy sees
  files, not the running system - pending reboots are not visible.

## Install / update

```sh
cd hosts/common/trivy-host
tar cf - install-trivy.sh trivy-host-scan.py trivy-host-scan.service trivy-host-scan.timer | ssh root@<host> '
  d=$(mktemp -d); tar xf - -C $d; bash $d/install-trivy.sh
  install -m 0755 $d/trivy-host-scan.py /usr/local/bin/trivy-host-scan
  install -m 0644 $d/trivy-host-scan.service $d/trivy-host-scan.timer /etc/systemd/system/
  rm -rf $d; systemctl daemon-reload
  systemctl enable --now trivy-host-scan.timer; systemctl start trivy-host-scan.service'
```

Then put `/etc/trivy-client.env` on the host (see above). Without it the
host needs ~2 GB free disk for a local DB. Runs on: Proxmox, proxy,
services, all k8s nodes (all in client mode).
