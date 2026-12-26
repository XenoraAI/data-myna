#!/usr/bin/env bash
# Runs the engine's tests as GitHub does (.github/workflows/ci.yml): on Linux, with the same Python, databases and addresses.
# There, localhost is ::1 before it is 127.0.0.1. Needs only Docker, and uses no port of this computer.
#   bash scripts/test-like-ci.sh                          all tests
#   bash scripts/test-like-ci.sh tests/test_terms.py -x   arguments for pytest
set -euo pipefail
cd "$(dirname "$0")/.."
id=dm-ci-$$ ci=.github/workflows/ci.yml

job() { sed -n '/^  engine:/,/^  interface:/p' "$ci"; }
image() { job | sed -n "/^      $1:/,/image:/s/.*image: *//p"; }
start() { # name, what `docker run` needs besides, image and command
  local name=$1; shift
  docker run --detach --rm --network "$id" --name "$id-$name" "$@" >/dev/null
}
stop() {
  docker rm --force --volumes "$id"-{postgres,mysql,mariadb,mssql,mongo,tests} >/dev/null 2>&1 || true
  docker network rm "$id" >/dev/null 2>&1 || true
}
trap stop EXIT

docker network create "$id" >/dev/null
password=Throwaway-$$
start postgres --env POSTGRES_PASSWORD=$password "$(image postgres)"
start mysql --env MYSQL_ROOT_PASSWORD=$password "$(image mysql)"
start mariadb --env MARIADB_ROOT_PASSWORD=$password "$(image mariadb)"
start mssql --platform linux/amd64 --env ACCEPT_EULA=Y --env MSSQL_SA_PASSWORD=$password "$(image mssql)"
start mongo --env MONGO_INITDB_ROOT_USERNAME=root --env MONGO_INITDB_ROOT_PASSWORD=$password "$(image mongo)"

urls=()
while read -r line; do urls+=(--env "$line"); done < <(job | sed -n "s/^ *\([A-Z]*_TEST_URL\): /\1=/p" | sed "s/Throwaway-[^@]*@/$password@/")
start tests --sysctl net.ipv6.conf.all.disable_ipv6=0 "${urls[@]}" --volume "$PWD:/repo:ro" --workdir /app/engine \
  "python:$(job | sed -n 's/.*python-version: "\([0-9.]*\)".*/\1/p')-slim" python /repo/engine/tests/ci_ports.py "$id"
docker exec --workdir /app "$id-tests" sh -c "tar -C /repo --exclude=node_modules --exclude=.venv --exclude=.git --exclude=.dev --exclude=./release --exclude=./dist --exclude=./test-results -c . | tar x
  python -m venv engine/.venv && engine/.venv/bin/pip install --quiet --disable-pip-version-check -r engine/requirements-dev.txt"
docker exec "$id-tests" .venv/bin/python tests/wait_for_servers.py
docker exec "$id-tests" .venv/bin/python -m pytest -q "${@:-tests}"
