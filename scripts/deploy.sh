#!/usr/bin/env bash
# On the server: fetch the settings, build Attendee at the pinned commit and (re)start the stack. A restart kills a bot mid-meeting, so run this outside meeting hours. scripts/release.sh calls it from a laptop.
set -euo pipefail
cd /opt/meeting-recorder/hiredue-meeting-recorder
umask 077
mkdir -p .certs
# Each value is a whole file, kept in Parameter Store under /hiredue-recorder.
settings=$(aws ssm get-parameters-by-path --region ap-south-1 --path /hiredue-recorder --with-decryption --query 'Parameters[].[Name,Value]' --output json)
put() { python3 -c 'import json,sys; v=dict(json.load(sys.stdin))["/hiredue-recorder/"+sys.argv[1]]; open(sys.argv[2],"w").write(v.rstrip("\n")+"\n")' "$1" "$2" <<<"$settings"; }
put env-attendee .env.attendee; put env-glue .env.glue; put env-telemetry .env.telemetry; put pg-password .pg_password
put origin-certificate .certs/origin.pem; put origin-key .certs/origin.key; put client-ca .certs/client-ca.pem
unset settings
echo "DOCKER_GID=$(getent group docker | cut -d: -f3)" > .env
# The containers read these as their own users.
chmod -R a+rX caddy telemetry; chmod 644 .pg_password

PIN=$(cat ATTENDEE_COMMIT)
PATCH_SUM=$(cat patches/*.patch 2>/dev/null | sha256sum | cut -c1-8)
TAG="attendee:$PIN-$PATCH_SUM"
if ! docker image inspect "$TAG" >/dev/null 2>&1; then
  upstream=/opt/meeting-recorder/attendee
  [ -d "$upstream/.git" ] || git clone -q --filter=blob:none https://github.com/attendee-labs/attendee "$upstream"
  # Upstream at the pinned commit plus our patches (encoder quality). `git apply` fails loudly if a patch stops applying after a pin bump. The build must be able to read every file, whatever the umask here.
  (umask 022; cd "$upstream" && git fetch -q && git checkout -q -f "$PIN" && for p in /opt/meeting-recorder/hiredue-meeting-recorder/patches/*.patch; do [ -e "$p" ] && git apply --recount "$p"; done && chmod -R a+rX . && docker build -t "$TAG" .)
  (cd "$upstream" && git checkout -q -- .)
fi
docker tag "$TAG" attendee:pinned
[ "${1:-}" = --build-only ] && { chmod -R a+rX glue; docker compose build recorder-glue; exit 0; }
chmod -R a+rX glue
docker compose build recorder-glue
docker compose up -d --remove-orphans
docker compose ps
