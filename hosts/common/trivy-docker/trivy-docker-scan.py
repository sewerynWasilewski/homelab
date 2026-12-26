#!/usr/bin/env python3
"""Scan the images of running Docker containers with Trivy and write the
results for the node_exporter textfile collector (Alloy).

Metric names and labels match what Trivy Operator exports in Kubernetes
(trivy_image_vulnerabilities, trivy_vulnerability_id,
trivy_image_exposedsecrets), plus runtime="docker", so the same Grafana
dashboard and alerts cover both. Trivy itself runs as a container - nothing
to install on the host; its DB cache is /var/cache/trivy, shared with trivy-host-scan.

Run daily by trivy-docker-scan.timer.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

TRIVY_IMAGE = os.environ.get("TRIVY_IMAGE", "mirror.gcr.io/aquasec/trivy:0.77.0")
OUT_DIR = os.environ.get("OUT_DIR", "/var/lib/node_exporter/textfile")
OUT = os.path.join(OUT_DIR, "trivy.prom")
SCAN_TIMEOUT = int(os.environ.get("SCAN_TIMEOUT", "900"))
CACHE_DIR = os.environ.get("CACHE_DIR", "/var/cache/trivy")
# Client mode (see trivy-host-scan): central server does the DB matching.
SERVER = os.environ.get("TRIVY_SERVER", "")
AUTH_HEADER = os.environ.get("TRIVY_AUTH_HEADER", "")
SEVERITIES = ["Critical", "High", "Medium", "Low", "Unknown"]
# Known false positives for the secret scanner: Debian's ssl-cert package
# generates a self-signed "snakeoil" key at image build time (e.g. in the
# official postgres image). It is public to anyone pulling the image - not
# a leaked secret. Comma-separated, passed to --skip-files.
SKIP_FILES = os.environ.get("SKIP_FILES", "/etc/ssl/private/ssl-cert-snakeoil.key")


def esc(value, limit=None):
    s = str(value or "")
    if limit and len(s) > limit:
        s = s[: limit - 1] + "…"
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def labels(d):
    return ",".join(f'{k}="{esc(v)}"' for k, v in d.items())


def split_ref(ref):
    """minio/minio:latest -> (index.docker.io, minio/minio, latest)."""
    name, digest = (ref.split("@", 1) + [""])[:2]
    first, _, rest = name.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        registry, path = first, rest
    else:
        registry, path = "index.docker.io", name
    tag = ""
    if ":" in path.rsplit("/", 1)[-1]:
        path, tag = path.rsplit(":", 1)
    if not tag:
        tag = digest[:19] if digest else "latest"
    if registry == "index.docker.io" and "/" not in path:
        path = "library/" + path
    return registry, path, tag


def running_images():
    out = subprocess.run(["docker", "ps", "--format", "{{.Image}}"],
                         check=True, capture_output=True, text=True).stdout.split()
    counts = {}
    for img in out:
        counts[img] = counts.get(img, 0) + 1
    return counts


def scan(image):
    cmd = ["docker", "run", "--rm",
           "-v", "/var/run/docker.sock:/var/run/docker.sock:ro",
           # Shared with trivy-host-scan (same Trivy version) - one 1.9 GB DB per host, not two.
           "-v", f"{CACHE_DIR}:/root/.cache/trivy",
           TRIVY_IMAGE, "image", "--quiet", "--format", "json",
           "--scanners", "vuln,secret", "--image-src", "docker"]
    for f in filter(None, SKIP_FILES.split(",")):
        cmd += ["--skip-files", f]
    if SERVER:
        cmd += ["--server", SERVER]
        if AUTH_HEADER:
            cmd += ["--custom-headers", AUTH_HEADER]
    cmd.append(image)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=SCAN_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-500:])
    return json.loads(r.stdout)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    start = time.time()
    images = running_images()
    lines = {"vulns": [], "ids": [], "secrets": [], "containers": [], "status": []}
    for image, ncont in sorted(images.items()):
        reg, repo, tag = split_ref(image)
        base = {"runtime": "docker", "image_registry": reg, "image_repository": repo, "image_tag": tag}
        lines["containers"].append(f"trivy_image_containers{{{labels(base)}}} {ncont}")
        try:
            report = scan(image)
        except Exception as e:  # keep going - one bad image must not hide the rest
            print(f"scan failed for {image}: {e}", file=sys.stderr)
            lines["status"].append(f"trivy_docker_scan_success{{{labels(base)}}} 0")
            continue
        lines["status"].append(f"trivy_docker_scan_success{{{labels(base)}}} 1")
        sev_count = dict.fromkeys(SEVERITIES, 0)
        sec_count = dict.fromkeys(SEVERITIES, 0)
        seen = set()
        for res in report.get("Results") or []:
            for v in res.get("Vulnerabilities") or []:
                sev = (v.get("Severity") or "UNKNOWN").title()
                sev = sev if sev in sev_count else "Unknown"
                key = (v.get("VulnerabilityID"), v.get("PkgName"), v.get("InstalledVersion"))
                if key in seen:
                    continue
                seen.add(key)
                sev_count[sev] += 1
                lines["ids"].append("trivy_vulnerability_id{%s} 1" % labels({
                    **base,
                    "vuln_id": v.get("VulnerabilityID"),
                    "severity": sev,
                    "resource": v.get("PkgName"),
                    "installed_version": v.get("InstalledVersion"),
                    "fixed_version": v.get("FixedVersion", ""),
                    "vuln_title": (v.get("Title") or "")[:120],
                }))
            for s in res.get("Secrets") or []:
                sev = (s.get("Severity") or "UNKNOWN").title()
                sec_count[sev if sev in sec_count else "Unknown"] += 1
        for sev in SEVERITIES:
            lines["vulns"].append(f'trivy_image_vulnerabilities{{{labels({**base, "severity": sev})}}} {sev_count[sev]}')
            lines["secrets"].append(f'trivy_image_exposedsecrets{{{labels({**base, "severity": sev})}}} {sec_count[sev]}')

    out = []
    for name, kind, help_ in [
        ("trivy_image_vulnerabilities", "vulns", "Vulnerabilities per image and severity (Docker host)."),
        ("trivy_vulnerability_id", "ids", "One series per vulnerability found (Docker host)."),
        ("trivy_image_exposedsecrets", "secrets", "Secrets found in the image (Docker host)."),
        ("trivy_image_containers", "containers", "Running containers using the image."),
        ("trivy_docker_scan_success", "status", "1 if the last scan of the image succeeded."),
    ]:
        out += [f"# HELP {name} {help_}", f"# TYPE {name} gauge", *lines[kind]]
    out += ["# HELP trivy_docker_last_run_timestamp_seconds When the Docker image scan last finished.",
            "# TYPE trivy_docker_last_run_timestamp_seconds gauge",
            f"trivy_docker_last_run_timestamp_seconds {int(time.time())}",
            "# HELP trivy_docker_run_duration_seconds How long the scan run took.",
            "# TYPE trivy_docker_run_duration_seconds gauge",
            f"trivy_docker_run_duration_seconds {int(time.time() - start)}"]

    fd, tmp = tempfile.mkstemp(dir=OUT_DIR, prefix=".trivy.")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT)


if __name__ == "__main__":
    main()
