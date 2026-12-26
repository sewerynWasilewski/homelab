#!/usr/bin/env bash
# Install a pinned Trivy binary to /usr/local/bin, verified against the
# release's published sha256. Same version as Trivy Operator / the Docker
# scanner so all three report against the same scanner logic.
set -euo pipefail

VERSION="${TRIVY_VERSION:-0.77.0}"
SHA256="${TRIVY_SHA256:-c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6}"
TARBALL="trivy_${VERSION}_Linux-64bit.tar.gz"

if command -v trivy >/dev/null && trivy --version 2>/dev/null | grep -q "Version: ${VERSION}$"; then
  echo "trivy ${VERSION} already installed"; exit 0
fi

tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/$TARBALL" "https://github.com/aquasecurity/trivy/releases/download/v${VERSION}/${TARBALL}"
echo "${SHA256}  $tmp/$TARBALL" | sha256sum -c --quiet -
tar -xzf "$tmp/$TARBALL" -C "$tmp" trivy
install -m 0755 "$tmp/trivy" /usr/local/bin/trivy
trivy --version | head -1
