#!/usr/bin/env bash
# Installs a .deb on clean Ubuntu systems (in Docker), old and new, and opens the app: bash scripts/check-deb.sh release/*.deb
set -euo pipefail
deb=$(realpath "$1")

check='
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -qq -y --no-install-recommends /tmp/app.deb >/dev/null
# Before xvfb, which brings libraries that the package itself may have forgotten.
libraries=$(ldd /opt/DataMyna/datamyna)
if grep "not found" <<<"$libraries"; then echo "The package does not ask for these libraries."; exit 1; fi

apt-get install -qq -y --no-install-recommends xvfb xauth procps >/dev/null
useradd --create-home person
su person -c "xvfb-run -a /opt/DataMyna/datamyna" >/tmp/app.log 2>&1 &
sleep 20
for name in datamyna datamyna-engine; do
  pgrep -x "$name" >/dev/null || { echo "$name is not running."; cat /tmp/app.log; exit 1; }
done
echo "It opens."
'

for version in 20.04 22.04 24.04; do
  echo "Ubuntu $version"
  # Docker blocks the namespaces that the sandbox of Chromium needs; a real system has them.
  docker run --rm --security-opt seccomp=unconfined -v "$deb:/tmp/app.deb:ro" "ubuntu:$version" bash -euo pipefail -c "$check"
done
