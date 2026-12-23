# proxy (10.10.10.2)

The single entry point: Proxmox forwards public ports 80/443 here.

## Traefik (docker compose)

| Repo | Host |
|---|---|
| `traefik/docker-compose.yml` | `/root/traefik/docker-compose.yml` |
| `traefik/dynamic/*.yml` | `/root/traefik/dynamic/` (watched, hot reload) |
| `traefik/.env.example` | `/root/traefik/.env` (ACME email) |
| - | `/root/traefik/auth/*.htpasswd` (basicAuth users, not in git - `kubernetes/SECRETS.md`) |
| - | `/root/traefik/acme.json` (Let's Encrypt certs, not in git) |

One file in `dynamic/` per domain: router(s) + service pointing at a VM
or at Kubernetes NodePorts. Adding a domain = new file there + DNS record in
`terraform/live/cloudflare/zones/swasilewski.pl/zones.tf`.

## Alloy + blackbox probes (systemd)

| Repo | Host |
|---|---|
| `alloy/config.d/config.alloy` | `/etc/alloy/config.d/config.alloy` |
| `alloy/config.d/probes-homelab.alloy` | `/etc/alloy/config.d/probes-homelab.alloy` |
| `alloy/blackbox.yml` | `/etc/alloy/blackbox.yml` |

`probes-homelab.alloy` is the list of monitored endpoints (HTTP/TCP probes);
`blackbox.yml` defines the probe modules (`http_2xx`, `http_s3`,
`http_basicauth`, `tcp_connect`, ...).

## Headscale + subnet router

Self-hosted Tailscale control server at `https://headscale.swasilewski.pl`
(DNS record not proxied: Cloudflare breaks the Tailscale control protocol).

| Repo | Host |
|---|---|
| `headscale/docker-compose.yml` | `/root/headscale/docker-compose.yml` |
| `headscale/config/config.yaml` | `/root/headscale/config/config.yaml` |
| - | `/root/headscale/data/` (sqlite db + noise key, not in git) |

- Joins the `traefik_default` network; Traefik routes to `headscale:8080`.
- This VM is also the tailnet's subnet router (`tailscaled`, hostname
  `proxy-router`) for `10.10.10.0/24`. Proxmox forwards UDP 41641 here for
  direct connections.
- `/etc/hosts` here has `127.0.0.1 headscale.swasilewski.pl`, because the VM
  cannot reach the public IP (no NAT hairpin).
- MagicDNS `extra_records` in `config.yaml` resolve the homelab domains to
  `10.10.10.2` for tailnet clients (split horizon). New domain in Traefik =
  also add it there.

CLI: `docker exec headscale headscale nodes list` (`users`, `preauthkeys`,
`nodes list-routes`, `nodes approve-routes`).

Join a device:

```
docker exec headscale headscale preauthkeys create --user 1 --expiration 15m
tailscale login --login-server https://headscale.swasilewski.pl --auth-key <key> --accept-routes --accept-dns
```
