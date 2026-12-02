#!/usr/bin/env bash
# Redeploy new code to the running demo instance (no SSH: runs through SSM Run Command).
# Push your branch first, then:  infra/ec2-demo/update.sh   (REPO_REF=main to switch to main)
set -euo pipefail
cd "$(dirname "$0")"
[ -f .state ] || { echo "No deployment found (.state missing). Run deploy.sh first."; exit 1; }
# shellcheck disable=SC1091
. ./.state
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" AWS_PAGER=""
REF="${REPO_REF:-sakshat/e2e-fixes}"

read -r -d '' SCRIPT <<SH || true
set -eux  # SSM runs this with /bin/sh (dash): no pipefail
# SSM Run Command starts without HOME; git and docker buildx need it.
export HOME=/root
cd /opt/smarthome
git config --global --add safe.directory /opt/smarthome
git fetch --depth 1 origin $REF
git reset --hard FETCH_HEAD
docker run --rm -v /opt/smarthome/frontend:/app -w /app node:20-alpine sh -c 'npm ci && npm run build'
# Free old images first: the torch image is several GB and the disk is 38 GB.
docker image prune -af --filter until=1h
docker builder prune -af
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml build backend
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml up -d
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml exec -T backend alembic upgrade head
# nginx caches the backend's container IP; the rebuilt backend has a new one (502 otherwise).
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml restart web
for _ in \$(seq 1 30); do curl -sf http://localhost/healthz >/dev/null && break; sleep 2; done
curl -sf http://localhost/healthz
git log --oneline -1
SH

echo "==> updating $INSTANCE_ID to $REF"
PARAMS=$(python3 -c 'import json,sys; print(json.dumps({"commands": [sys.argv[1]], "executionTimeout": ["1800"]}))' "$SCRIPT")
CMD_ID=$(aws ssm send-command --instance-ids "$INSTANCE_ID" --document-name AWS-RunShellScript \
  --comment "smarthome update $REF" --parameters "$PARAMS" --query Command.CommandId --output text)
echo "command $CMD_ID (a backend change rebuilds images: a few minutes)"
while :; do
  STATUS=$(aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE_ID" \
    --query Status --output text 2>/dev/null || echo Pending)
  case "$STATUS" in
    Success) break ;;
    Failed|Cancelled|TimedOut)
      aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE_ID" \
        --query '{status:StatusDetails,code:ResponseCode,out:StandardOutputContent,err:StandardErrorContent}' --output json
      echo "UPDATE $STATUS"; exit 1 ;;
    *) sleep 10 ;;
  esac
done
aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE_ID" \
  --query StandardOutputContent --output text | tail -3
echo "Updated: http://$PUBLIC_IP (hard-refresh the browser: Cmd+Shift+R)"
