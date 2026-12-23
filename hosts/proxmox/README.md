# proxmox (46.62.184.91)

Bare-metal Proxmox VE host. All VMs sit on the internal bridge `vmbr1`
(10.10.10.0/24); `vmbr0` holds the public IP.

## Networking (iptables NAT)

- `PREROUTING -i vmbr0 --dport 80,443 -> 10.10.10.2` (Traefik on the proxy VM)
- `PREROUTING -i vmbr0 --dport 6443 -> 10.10.10.81` (Kubernetes API)
- `POSTROUTING -s 10.10.10.0/24 -o vmbr0 MASQUERADE` (internet for VMs)

DNAT only matches traffic arriving on `vmbr0`, so VMs calling the public IP
directly hit Proxmox itself (no NAT hairpin) - see `issues.md`.

## Alloy (systemd)

| Repo | Host |
|---|---|
| `alloy/config.alloy` | `/etc/alloy/config.alloy` |
| - | `/etc/default/alloy` (`MIMIR_PASSWORD`, not in git) |

Host metrics (node exporter), prometheus-pve-exporter, pushed to Mimir.

## NAT (iptables, `/etc/iptables/rules.v4`, netfilter-persistent)

- Public 80/443 → Traefik on the proxy VM (`10.10.10.2`), UDP 41641 →
  Tailscale subnet router / exit node on the same VM.
- **Hairpin** (rules tagged `-m comment --comment hairpin`): traffic from
  `10.10.10.0/24` to the public IP is DNAT-ed the same way (80/443 → proxy,
  6443 → k8s API `10.10.10.81`) and masqueraded, so VMs and VPN clients on the
  exit node can use the public domain names. Without it those connections hit
  the host itself. Remove all of them with
  `iptables-save | grep -v hairpin | iptables-restore && netfilter-persistent save`.
