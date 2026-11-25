#!/bin/sh
set -eu
# Run from the repository root. Only the disposable container creates the fixture accounts.
deps=${SEAT_LINUX_DEPS:?set SEAT_LINUX_DEPS to a traversable directory of Linux jsonschema and psutil wheels installed with uv pip --target}
docker run --rm --network none --user 0:0 --cap-drop ALL \
  --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add DAC_OVERRIDE \
  --security-opt=no-new-privileges --tmpfs /tmp:rw,mode=1777 \
  -v "$PWD/lab:/app/lab:ro" -v "$PWD/docs/design/d3:/app/docs/design/d3:ro" \
  -v "$PWD/spec:/app/spec:ro" -v "$PWD/packages/scheduling:/app/packages/scheduling:ro" \
  -v "$PWD/ops/seat:/app/ops/seat:ro" -v "$deps:/deps:ro" \
  -e PYTHONPATH=/app:/deps -w /app sapper-lab-solver:v1 sh -eu -c '
for tuple in fixtureop:21000 fixturea:21001 fixtureb:21002 fixturepi:21003; do
  name=${tuple%:*}; number=${tuple#*:}; gid=$((number+1000))
  groupadd -g "$gid" "$name"
  useradd --no-log-init -M -u "$number" -g "$name" "$name"
  mkdir -m 0700 "/home/$name"
  chown "$number:$gid" "/home/$name"
done
usermod -a -G fixturea,fixtureb,fixturepi fixtureop
exec python -B -m lab.daemon.tests.uid_check --workspace-probe'
