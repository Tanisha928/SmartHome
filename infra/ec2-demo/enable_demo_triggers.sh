#!/usr/bin/env bash
# Turn on the admin "Trigger glass break" button for a running demo deployment.
#   infra/ec2-demo/enable_demo_triggers.sh                              # enable
#   DEMO_TRIGGERS_ENABLED=false infra/ec2-demo/enable_demo_triggers.sh  # disable again
# The button pushes a bundled glass-break clip through the real ingest path (S3, SQS, model
# worker, policy engine, alert, AI triage). Sets DEMO_TRIGGERS_ENABLED in .env.aws on the
# instance and recreates the backend. New deployments get it from bootstrap.sh.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .state ] || { echo "No deployment found (.state missing). Run deploy.sh first."; exit 1; }
# shellcheck disable=SC1091
. ./.state
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" AWS_PAGER=""
ENABLED="${DEMO_TRIGGERS_ENABLED:-true}"

read -r -d '' SCRIPT <<SH || true
set -eux
export HOME=/root
cd /opt/smarthome
sed -i '/^DEMO_TRIGGERS_ENABLED=/d' .env.aws
printf 'DEMO_TRIGGERS_ENABLED=%s\n' '$ENABLED' >> .env.aws
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml up -d --force-recreate backend
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml restart web
for _ in \$(seq 1 30); do curl -sf http://localhost/healthz >/dev/null && break; sleep 2; done
curl -sf http://localhost/healthz
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml exec -T backend printenv DEMO_TRIGGERS_ENABLED
SH

echo "==> setting DEMO_TRIGGERS_ENABLED=$ENABLED on $INSTANCE_ID"
PARAMS=$(python3 -c 'import json,sys; print(json.dumps({"commands": [sys.argv[1]], "executionTimeout": ["600"]}))' "$SCRIPT")
CMD_ID=$(aws ssm send-command --instance-ids "$INSTANCE_ID" --document-name AWS-RunShellScript \
  --comment "smarthome demo triggers $ENABLED" --parameters "$PARAMS" --query Command.CommandId --output text)
while :; do
  STATUS=$(aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE_ID" \
    --query Status --output text 2>/dev/null || echo Pending)
  case "$STATUS" in
    Success) break ;;
    Failed|Cancelled|TimedOut)
      aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE_ID" \
        --query '{out:StandardOutputContent,err:StandardErrorContent}' --output json
      echo "FAILED"; exit 1 ;;
    *) sleep 5 ;;
  esac
done
aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE_ID" \
  --query StandardOutputContent --output text | tail -2
echo "Demo triggers: $ENABLED"
