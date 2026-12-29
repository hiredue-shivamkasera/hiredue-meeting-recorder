#!/usr/bin/env bash
# From a laptop: puts one commit and the settings in .secrets/ on the server, and starts them there. A restart ends a recording that is running, so do it outside meeting hours.
# Usage: scripts/release.sh <commit> [--build-only]. Rolling back is the same command with the older commit. Needs aws, git and jq. SECRETS is the path of secrets.json when it is not in the folder above.
set -euo pipefail
export AWS_PROFILE=${AWS_PROFILE:-hiredue} AWS_REGION=ap-south-1 AWS_PAGER=
[ $# -ge 1 ] || { echo "Usage: scripts/release.sh <commit> [--build-only]" >&2; exit 2; }
cd "$(dirname "$0")/.."
commit=$(git rev-parse --verify "$1^{commit}")
work=$(mktemp -d); chmod 700 "$work"; trap 'rm -rf "$work"' EXIT
git archive --format=tar "$commit" | tar -x -C "$work"
SECRETS=${SECRETS:-../.secrets/secrets.json} OUT=$work bash "$work/scripts/render-env.sh" > /dev/null
for f in attendee glue telemetry; do
  jq -n --rawfile v "$work/.env.$f" --arg n "/hiredue-recorder/env-$f" '{Name: $n, Type: "SecureString", Tier: "Intelligent-Tiering", Overwrite: true, Value: $v}' > "$work/parameter.json"
  aws ssm put-parameter --cli-input-json "file://$work/parameter.json" > /dev/null
done
jq -n --rawfile v "$work/.pg_password" '{Name: "/hiredue-recorder/pg-password", Type: "SecureString", Overwrite: true, Value: $v}' > "$work/parameter.json"
aws ssm put-parameter --cli-input-json "file://$work/parameter.json" > /dev/null

key=source/recorder-$commit.tar.gz
git archive --format=tar.gz "$commit" | aws s3 cp --only-show-errors - "s3://prd-hiredue-apps-operations/$key"
server=$(aws cloudformation describe-stacks --stack-name hiredue-recorder --query "Stacks[0].Outputs[?OutputKey=='Id'].OutputValue" --output text)
app=/opt/meeting-recorder/hiredue-meeting-recorder
run="set -e; export HOME=/root PATH=\$PATH:/snap/bin; mkdir -p $app; aws s3 cp --only-show-errors s3://prd-hiredue-apps-operations/$key /tmp/recorder.tgz; find $app -mindepth 1 -maxdepth 1 ! -name '.env*' ! -name .pg_password ! -name .certs -exec rm -rf {} +; tar -xzf /tmp/recorder.tgz -C $app; rm /tmp/recorder.tgz; bash $app/scripts/deploy.sh ${2:-} > /var/log/recorder-deploy.log 2>&1 || { tail -n 30 /var/log/recorder-deploy.log; exit 1; }; tail -n 14 /var/log/recorder-deploy.log"
id=$(aws ssm send-command --instance-ids "$server" --document-name AWS-RunShellScript --timeout-seconds 600 --parameters "$(jq -n --arg c "$run" '{commands: [$c], executionTimeout: ["3000"]}')" --query Command.CommandId --output text)
echo "Building and starting $commit. The first build of Attendee takes about 10 minutes."
while :; do
  sleep 10
  status=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$server" --query Status --output text)
  case $status in Pending | InProgress | Delayed) ;; *) break ;; esac
done
aws ssm get-command-invocation --command-id "$id" --instance-id "$server" --query '[StandardOutputContent,StandardErrorContent]' --output text
[ "$status" = Success ]
