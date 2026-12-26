#!/usr/bin/env bash
# Software inventory for the node_exporter textfile collector (Alloy's
# prometheus.exporter.unix "textfile" block). Writes package versions,
# pending upgrades, kernel/reboot state and Docker container images as
# Prometheus metrics, so "which hosts still run openssh X" is one Grafana
# query instead of ssh-ing into every machine.
#
# Run by node-inventory.timer. Output is replaced atomically so Alloy never
# reads a half-written file.
set -uo pipefail

OUT_DIR="${OUT_DIR:-/var/lib/node_exporter/textfile}"
OUT="$OUT_DIR/inventory.prom"
start=$(date +%s)

mkdir -p "$OUT_DIR"
tmp=$(mktemp "$OUT_DIR/.inventory.XXXXXX")
trap 'rm -f "$tmp"' EXIT

esc() { local s=${1//\\/\\\\}; s=${s//\"/\\\"}; printf '%s' "$s"; }

{
  # --- refresh apt lists (non-fatal: stale lists are still reported via age)
  apt-get -qq -o DPkg::Lock::Timeout=120 update >/dev/null 2>&1 || true
  lists_mtime=$(stat -c %Y /var/lib/apt/lists/partial 2>/dev/null || echo 0)
  for f in /var/lib/apt/lists/*_Release /var/lib/apt/lists/*_InRelease; do
    [ -e "$f" ] || continue
    m=$(stat -c %Y "$f"); [ "$m" -gt "$lists_mtime" ] && lists_mtime=$m
  done
  echo "# HELP inventory_apt_lists_age_seconds Age of the newest apt list file."
  echo "# TYPE inventory_apt_lists_age_seconds gauge"
  echo "inventory_apt_lists_age_seconds $(( start - lists_mtime ))"

  # --- installed packages
  echo "# HELP inventory_package_info Installed dpkg package (value always 1)."
  echo "# TYPE inventory_package_info gauge"
  dpkg-query -W -f='${db:Status-Abbrev}\t${Package}\t${Version}\t${Architecture}\n' 2>/dev/null |
    awk -F'\t' '$1 ~ /^ii/ {
      gsub(/\\/, "\\\\", $3); gsub(/"/, "\\\"", $3)
      printf "inventory_package_info{package=\"%s\",version=\"%s\",arch=\"%s\"} 1\n", $2, $3, $4
    }'

  # --- pending upgrades
  # apt list line: openssl/noble-updates,noble-security 3.0.13-0ubuntu3.6 amd64 [upgradable from: 3.0.13-0ubuntu3.5]
  upg=$(apt list --upgradable 2>/dev/null | grep -F '[upgradable from:' || true)
  echo "# HELP inventory_package_upgradable_info Package with a newer candidate version."
  echo "# TYPE inventory_package_upgradable_info gauge"
  total=0; sec=0
  if [ -n "$upg" ]; then
    while read -r name_suite candidate _arch _ _ installed; do
      name=${name_suite%%/*}; suite=${name_suite#*/}
      installed=${installed%]}
      security=false; [[ $suite == *-security* ]] && { security=true; sec=$((sec + 1)); }
      total=$((total + 1))
      printf 'inventory_package_upgradable_info{package="%s",installed="%s",candidate="%s",security="%s"} 1\n' \
        "$name" "$(esc "$installed")" "$(esc "$candidate")" "$security"
    done <<<"$upg"
  fi
  echo "# HELP inventory_packages_upgradable Number of upgradable packages."
  echo "# TYPE inventory_packages_upgradable gauge"
  echo "inventory_packages_upgradable{kind=\"all\"} $total"
  echo "inventory_packages_upgradable{kind=\"security\"} $sec"

  # --- kernel / reboot
  running=$(uname -r)
  latest=$(ls /boot/vmlinuz-* 2>/dev/null | sed 's|^/boot/vmlinuz-||' | sort -V | tail -1)
  latest=${latest:-$running}
  echo "# HELP inventory_kernel_info Running and newest installed kernel."
  echo "# TYPE inventory_kernel_info gauge"
  echo "inventory_kernel_info{running=\"$running\",latest=\"$latest\"} 1"
  reboot=0
  [ -e /var/run/reboot-required ] && reboot=1
  [ "$running" != "$latest" ] && reboot=1
  echo "# HELP inventory_reboot_required 1 if a reboot is pending (reboot-required flag or newer kernel installed)."
  echo "# TYPE inventory_reboot_required gauge"
  echo "inventory_reboot_required $reboot"

  # --- docker containers (hosts running docker compose stacks)
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    echo "# HELP inventory_container_info Docker container and the image it runs."
    echo "# TYPE inventory_container_info gauge"
    docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.State}}' |
      while IFS=$'\t' read -r cname image state; do
        id=$(docker inspect --format '{{.Image}}' "$cname" 2>/dev/null | sed 's/^sha256://' | cut -c1-12)
        printf 'inventory_container_info{container="%s",image="%s",image_id="%s",state="%s"} 1\n' \
          "$(esc "$cname")" "$(esc "$image")" "$id" "$state"
      done
  fi

  echo "# HELP inventory_last_run_timestamp_seconds When the inventory was last collected."
  echo "# TYPE inventory_last_run_timestamp_seconds gauge"
  echo "inventory_last_run_timestamp_seconds $(date +%s)"
  echo "# HELP inventory_run_duration_seconds How long collection took."
  echo "# TYPE inventory_run_duration_seconds gauge"
  echo "inventory_run_duration_seconds $(( $(date +%s) - start ))"
} >"$tmp"

chmod 0644 "$tmp"
mv -f "$tmp" "$OUT"
trap - EXIT
