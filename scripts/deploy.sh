#!/usr/bin/env bash
# On the VM: build Attendee at the pinned commit and (re)start the stack. A restart kills a bot mid-meeting, so run this outside meeting hours.
set -euo pipefail
cd /opt/meeting-recorder/hiredue-meeting-recorder
PIN=$(cat ATTENDEE_COMMIT)
PATCH_SUM=$(cat patches/*.patch 2>/dev/null | sha256sum | cut -c1-8)
TAG="attendee:$PIN-$PATCH_SUM"
if ! docker image inspect "$TAG" >/dev/null 2>&1; then
  # Upstream at the pinned commit plus our patches (encoder quality). `git apply` fails loudly if a patch stops applying after a pin bump.
  (cd /opt/meeting-recorder/attendee && git fetch -q && git checkout -q -f "$PIN" && for p in /opt/meeting-recorder/hiredue-meeting-recorder/patches/*.patch; do [ -e "$p" ] && git apply --recount "$p"; done && docker build -t "$TAG" .)
  (cd /opt/meeting-recorder/attendee && git checkout -q -- . )
fi
docker tag "$TAG" attendee:pinned
docker compose build recorder-glue
docker compose up -d --remove-orphans
docker compose ps
