#!/usr/bin/env bash
# On the VM: build Attendee at the pinned commit and (re)start the stack. A restart kills a bot mid-meeting, so run this outside meeting hours.
set -euo pipefail
cd /opt/meeting-recorder/hiredue-meeting-recorder
PIN=$(cat ATTENDEE_COMMIT)
if ! docker image inspect "attendee:$PIN" >/dev/null 2>&1; then
  (cd /opt/meeting-recorder/attendee && git fetch -q && git checkout -q "$PIN" && docker build -t "attendee:$PIN" .)
fi
docker tag "attendee:$PIN" attendee:pinned
docker compose build recorder-glue
docker compose up -d --remove-orphans
docker compose ps
