#!/usr/bin/env bash
# Turn on the AI triage agent (Claude on Amazon Bedrock) for a running demo deployment.
#   infra/ec2-demo/enable_triage.sh            # enable
#   TRIAGE_ENABLED=false infra/ec2-demo/enable_triage.sh   # disable again
# Grants the instance role Bedrock inference, sets TRIAGE_ENABLED and TRIAGE_MODEL in .env.aws on
# the instance and recreates the backend and model-worker. New deployments get the IAM grant from
# deploy.sh. Anthropic models need a one-time model-access request in the Bedrock console first.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .state ] || { echo "No deployment found (.state missing). Run deploy.sh first."; exit 1; }
# shellcheck disable=SC1091
. ./.state
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" AWS_PAGER=""
ENABLED="${TRIAGE_ENABLED:-true}"
# Free-plan accounts can only use Claude Haiku 4.5 (bedrock-runtime inference profile).
# On a paid account: TRIAGE_MODEL=anthropic.claude-opus-5-5 TRIAGE_FALLBACK_MODEL=anthropic.claude-opus-4-8
MODEL="${TRIAGE_MODEL:-us.anthropic.claude-haiku-4-5-20251001-v1:0}"
FALLBACK="${TRIAGE_FALLBACK_MODEL:-}"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)

echo "==> granting $ROLE Bedrock inference"
aws iam put-role-policy --role-name "$ROLE" --policy-name bedrock-triage --policy-document "$(cat <<POLICY
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":["bedrock:InvokeModel","bedrock:InvokeModelWithResponseStream"],"Resource":["arn:aws:bedrock:*::foundation-model/anthropic.*","arn:aws:bedrock:*:$ACCOUNT:inference-profile/*"]},
 {"Effect":"Allow","Action":["aws-marketplace:Subscribe","aws-marketplace:ViewSubscriptions"],"Resource":"*","Condition":{"StringEquals":{"aws:CalledViaLast":"bedrock.amazonaws.com"}}},
 {"Effect":"Allow","Action":["bedrock-mantle:CreateInference","bedrock-mantle:Get*","bedrock-mantle:List*"],"Resource":"arn:aws:bedrock-mantle:$REGION:$ACCOUNT:project/*"},
 {"Effect":"Allow","Action":["aws-marketplace:Subscribe","aws-marketplace:ViewSubscriptions"],"Resource":"*","Condition":{"StringEquals":{"aws:CalledViaLast":"bedrock-mantle.amazonaws.com"}}}
]}
POLICY
)"

read -r -d '' SCRIPT <<SH || true
set -eux
export HOME=/root
cd /opt/smarthome
sed -i '/^TRIAGE_\(ENABLED\|MODEL\|FALLBACK_MODEL\)=/d' .env.aws
printf 'TRIAGE_ENABLED=%s\nTRIAGE_MODEL=%s\nTRIAGE_FALLBACK_MODEL=%s\n' '$ENABLED' '$MODEL' '$FALLBACK' >> .env.aws
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml up -d --force-recreate backend model-worker
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml restart web
for _ in \$(seq 1 30); do curl -sf http://localhost/healthz >/dev/null && break; sleep 2; done
curl -sf http://localhost/healthz
docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml exec -T model-worker printenv TRIAGE_ENABLED TRIAGE_MODEL
SH

echo "==> setting TRIAGE_ENABLED=$ENABLED on $INSTANCE_ID"
PARAMS=$(python3 -c 'import json,sys; print(json.dumps({"commands": [sys.argv[1]], "executionTimeout": ["600"]}))' "$SCRIPT")
CMD_ID=$(aws ssm send-command --instance-ids "$INSTANCE_ID" --document-name AWS-RunShellScript \
  --comment "smarthome triage $ENABLED" --parameters "$PARAMS" --query Command.CommandId --output text)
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
echo "AI triage: $ENABLED ($MODEL)"
