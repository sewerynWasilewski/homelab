#!/usr/bin/env python3
"""Scan the host's own filesystem with `trivy rootfs /` and write the
results for the node_exporter textfile collector (Alloy).

Lessons from the first test run (Ubuntu k8s worker):
- 99.5% of findings were kernel CVEs: Ubuntu tracks thousands of them and
  Trivy reports each one per kernel package (headers, modules, tools...)
  and per installed kernel version - 68k findings on one host. One series
  per CVE would blow up Mimir. So kernel findings are only COUNTED per
  kernel version (running or not); every other package keeps one series
  per CVE.
- Trivy's memory follows the number of findings: 3.6 GB for all
  severities, 1.2 GB for CRITICAL,HIGH. Only Critical and High are
  collected.
- jars would pull a 1.6 GB Java DB onto every host; directories with Java
  artifacts are skipped (found at runtime, see java_dirs()).

Metrics are prefixed trivy_host_*, separate from the container metrics.
Run daily by trivy-host-scan.timer.
"""
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time

TRIVY = os.environ.get("TRIVY", "/usr/local/bin/trivy")
OUT_DIR = os.environ.get("OUT_DIR", "/var/lib/node_exporter/textfile")
OUT = os.path.join(OUT_DIR, "trivy-host.prom")
CACHE_DIR = os.environ.get("CACHE_DIR", "/var/cache/trivy")
SCAN_TIMEOUT = int(os.environ.get("SCAN_TIMEOUT", "3600"))
SEVERITIES = ["Critical", "High"]
SKIP_DIRS = [
    "/proc", "/sys", "/dev", "/run", "/tmp", "/var/tmp", "/var/log",
    "/var/cache/trivy", "/var/lib/node_exporter", "/home",
    # containers - scanned by Trivy Operator / trivy-docker-scan
    "/var/lib/docker", "/var/lib/containerd", "/var/lib/kubelet",
    "/opt/local-path-provisioner",
    # Proxmox: VM disks, ISO store, cluster FUSE fs
    "/var/lib/vz", "/etc/pve", "/mnt/pve",
    # Debian maven-repo: only .jar/.pom, would need the 1.6 GB Java DB
    "/usr/share/maven-repo",
]
JAVA_FILES = (".jar", ".war", ".ear", ".pom", "pom.xml", ".gradle", "gradle.lockfile")
KERNEL_VER = re.compile(r"(\d+\.\d+\.\d+-\d+)")
# Client mode: with TRIVY_SERVER set (from /etc/trivy-client.env via the
# systemd unit) the host only collects the package list and the central
# server matches it against the DB - no 1.9 GB DB on the host. Without it,
# Trivy falls back to a local DB in CACHE_DIR.
SERVER = os.environ.get("TRIVY_SERVER", "")
AUTH_HEADER = os.environ.get("TRIVY_AUTH_HEADER", "")


def labels(d):
    def esc(v):
        return str(v or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return ",".join(f'{k}="{esc(v)}"' for k, v in d.items())


def java_dirs():
    """Directories holding Java artifacts. Trivy initialises its 1.6 GB Java
    DB as soon as it sees one, and --skip-files does not stop that (tested
    on 0.77.0) - only --skip-dirs does."""
    found, skip = set(), set(SKIP_DIRS)
    for root, dirs, files in os.walk("/"):
        dirs[:] = [d for d in dirs if os.path.join(root, d) not in skip and not os.path.islink(os.path.join(root, d))]
        if any(f.endswith(JAVA_FILES) for f in files):
            found.add(root)
    return sorted(found)


def trivy(pkg_types, extra_skip):
    cmd = [TRIVY, "rootfs", "--quiet", "--format", "json", "--scanners", "vuln",
           "--pkg-types", pkg_types, "--severity", "CRITICAL,HIGH",
           "--cache-dir", CACHE_DIR, "--parallel", "1", "--skip-java-db-update",
           "--timeout", f"{SCAN_TIMEOUT}s"]
    for d in SKIP_DIRS + extra_skip:
        cmd += ["--skip-dirs", d]
    if SERVER:
        cmd += ["--server", SERVER]
        if AUTH_HEADER:
            cmd += ["--custom-headers", AUTH_HEADER]
    if pkg_types == "os":
        # Vulnerabilities only carry PkgID; the source package name
        # (perl-base, libperl5.36 -> perl) is in the package list.
        cmd.append("--list-all-pkgs")
    cmd.append("/")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=SCAN_TIMEOUT + 60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-800:])
    return json.loads(r.stdout)


def kernel_of(v):
    """Kernel version a finding belongs to, or None if it is not a kernel package."""
    name = v.get("SrcName") or v.get("PkgName") or ""
    if not name.startswith("linux"):
        return None
    m = KERNEL_VER.search(v.get("PkgName", "")) or KERNEL_VER.search(v.get("InstalledVersion", ""))
    return m.group(1) if m else (v.get("InstalledVersion") or "unknown")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    start = time.time()
    running = platform.release()
    status, os_meta = {}, {}
    pkg_ids, pkg_seen = [], set()
    counts = {}        # (pkg_class, severity, fixable) -> n   (non-kernel)
    kernel = {}        # (version, severity, fixable) -> set of CVE ids

    jdirs = java_dirs()
    for pkg_types in ("os", "library"):
        try:
            report = trivy(pkg_types, jdirs if pkg_types == "library" else [])
            status[pkg_types] = 1
        except Exception as e:
            print(f"trivy rootfs --pkg-types {pkg_types} failed: {e}", file=sys.stderr)
            status[pkg_types] = 0
            continue
        os_meta = os_meta or (report.get("Metadata") or {}).get("OS") or {}
        for res in report.get("Results") or []:
            pkg_class = "os" if res.get("Class") == "os-pkgs" else (res.get("Type") or "lang")
            src_of = {p.get("ID"): p.get("SrcName") for p in res.get("Packages") or []}
            for v in res.get("Vulnerabilities") or []:
                v["SrcName"] = src_of.get(v.get("PkgID")) or v.get("PkgName")
                sev = (v.get("Severity") or "").title()
                if sev not in SEVERITIES:
                    continue
                fixable = "true" if v.get("FixedVersion") else "false"
                kv = kernel_of(v) if pkg_class == "os" else None
                if kv:
                    kernel.setdefault((kv, sev, fixable), set()).add(v.get("VulnerabilityID"))
                    continue
                key = (v.get("VulnerabilityID"), v.get("PkgName"), v.get("InstalledVersion"), res.get("Target"))
                if key in pkg_seen:
                    continue
                pkg_seen.add(key)
                counts[(pkg_class, sev, fixable)] = counts.get((pkg_class, sev, fixable), 0) + 1
                pkg_ids.append("trivy_host_vulnerability_id{%s} 1" % labels({
                    "pkg_class": pkg_class,
                    "target": "" if pkg_class == "os" else res.get("Target"),
                    "vuln_id": v.get("VulnerabilityID"),
                    "severity": sev,
                    "resource": v.get("PkgName"),
                    "source": v.get("SrcName") or v.get("PkgName"),
                    "installed_version": v.get("InstalledVersion"),
                    "fixed_version": v.get("FixedVersion", ""),
                    "vuln_title": (v.get("Title") or "")[:120],
                }))

    out = ["# HELP trivy_host_os_info OS detected by Trivy (eosl=true: distro out of support).",
           "# TYPE trivy_host_os_info gauge",
           "trivy_host_os_info{%s} 1" % labels({"family": os_meta.get("Family", ""), "name": os_meta.get("Name", ""),
                                                 "eosl": str(bool(os_meta.get("EOSL", False))).lower()})]

    out += ["# HELP trivy_host_vulnerabilities Critical/High findings in non-kernel packages.",
            "# TYPE trivy_host_vulnerabilities gauge"]
    for c in sorted({k[0] for k in counts} | {"os"}):
        for sev in SEVERITIES:
            for fx in ("true", "false"):
                out.append("trivy_host_vulnerabilities{%s} %d" % (
                    labels({"pkg_class": c, "severity": sev, "fixable": fx}), counts.get((c, sev, fx), 0)))

    out += ["# HELP trivy_host_kernel_vulnerabilities Critical/High kernel CVEs per installed kernel version.",
            "# TYPE trivy_host_kernel_vulnerabilities gauge"]
    for kv in sorted({k[0] for k in kernel}):
        for sev in SEVERITIES:
            for fx in ("true", "false"):
                out.append("trivy_host_kernel_vulnerabilities{%s} %d" % (
                    labels({"kernel_version": kv, "running": str(running.startswith(kv)).lower(),
                            "severity": sev, "fixable": fx}), len(kernel.get((kv, sev, fx), ()))))

    out += ["# HELP trivy_host_vulnerability_id One series per Critical/High finding (kernel excluded).",
            "# TYPE trivy_host_vulnerability_id gauge", *pkg_ids]
    out += ["# HELP trivy_host_scan_success 1 if the last trivy rootfs scan (per package type) succeeded.",
            "# TYPE trivy_host_scan_success gauge"]
    out += [f'trivy_host_scan_success{{pkg_types="{p}",mode="{"server" if SERVER else "local"}"}} {s}' for p, s in status.items()]
    out += ["# HELP trivy_host_last_run_timestamp_seconds When the host scan last finished.",
            "# TYPE trivy_host_last_run_timestamp_seconds gauge", f"trivy_host_last_run_timestamp_seconds {int(time.time())}",
            "# HELP trivy_host_run_duration_seconds How long the scan took.",
            "# TYPE trivy_host_run_duration_seconds gauge", f"trivy_host_run_duration_seconds {int(time.time() - start)}"]

    fd, tmp = tempfile.mkstemp(dir=OUT_DIR, prefix=".trivy-host.")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT)


if __name__ == "__main__":
    main()
