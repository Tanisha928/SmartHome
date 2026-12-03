#!/usr/bin/env bash
# Delete everything deploy.sh created (reads infra/ec2-demo/.state). Charges stop once this finishes.
# Deletes the instance with its disk (database), the clips bucket and the queues: not reversible.
set -uo pipefail
cd "$(dirname "$0")" || exit 1
STATE=.state
[ -f "$STATE" ] || { echo "Nothing to tear down ($STATE not found)."; exit 0; }
# shellcheck disable=SC1090
. "./$STATE"
export AWS_REGION="${REGION:-us-west-2}" AWS_DEFAULT_REGION="${REGION:-us-west-2}" AWS_PAGER=""

if [ "${1:-}" != "-y" ]; then
  read -r -p "Delete the SmartHome demo instance, its data, the clips bucket and the queues? [y/N] " answer
  [ "$answer" = "y" ] || [ "$answer" = "Y" ] || exit 1
fi

if [ -n "${INSTANCE_ID:-}" ]; then
  echo "==> terminating $INSTANCE_ID"
  aws ec2 terminate-instances --instance-ids "$INSTANCE_ID" >/dev/null
  aws ec2 wait instance-terminated --instance-ids "$INSTANCE_ID"
fi
if [ -n "${SG_ID:-}" ]; then
  echo "==> deleting security group"
  aws ec2 delete-security-group --group-id "$SG_ID"
fi
if [ -n "${ROLE:-}" ]; then
  echo "==> deleting IAM role"
  aws iam remove-role-from-instance-profile --instance-profile-name "$ROLE" --role-name "$ROLE" 2>/dev/null
  aws iam delete-instance-profile --instance-profile-name "$ROLE" 2>/dev/null
  aws iam detach-role-policy --role-name "$ROLE" --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore 2>/dev/null
  aws iam delete-role-policy --role-name "$ROLE" --policy-name app 2>/dev/null
  aws iam delete-role --role-name "$ROLE"
fi
for url in "${QUEUE_URL:-}" "${DLQ_URL:-}"; do
  [ -n "$url" ] && { echo "==> deleting queue $url"; aws sqs delete-queue --queue-url "$url"; }
done
if [ -n "${BUCKET:-}" ]; then
  echo "==> emptying and deleting s3://$BUCKET"
  aws s3 rb "s3://$BUCKET" --force
fi
echo "==> deleting house-* SNS topics"
for arn in $(aws sns list-topics --query 'Topics[].TopicArn' --output text); do
  case "$arn" in *:house-*) aws sns delete-topic --topic-arn "$arn";; esac
done
if [ -n "${BUDGET:-}" ]; then
  ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
  aws budgets delete-budget --account-id "$ACCOUNT" --budget-name "$BUDGET"
fi
rm -f "$STATE"
echo "Done. Check the Billing console in a day to confirm \$0."
