#!/usr/bin/env bash
# Deploy the demo to ONE EC2 instance with real S3, SQS and SNS (about $2/day: c7i-flex.large + 40 GB,
# paid from Free Tier credits; c7i-flex.large is one of the Free plan's eligible instance types).
#   infra/ec2-demo/deploy.sh                  # deploy branch sakshat/e2e-fixes
#   REPO_REF=main infra/ec2-demo/deploy.sh    # deploy main (after the PR is merged)
#   ALERT_EMAIL=you@example.com ...           # also create a $20/month budget alert
# Tear everything down with infra/ec2-demo/teardown.sh. Needs AWS CLI v2, signed in.
set -euo pipefail
cd "$(dirname "$0")"

REGION="${AWS_REGION:-us-west-2}"
REPO_URL="${REPO_URL:-https://github.com/Tanisha928/SmartHome.git}"
REPO_REF="${REPO_REF:-sakshat/e2e-fixes}"
INSTANCE_TYPE="${INSTANCE_TYPE:-c7i-flex.large}"  # 2 vCPU, 4 GB; Free plan eligible
NAME=smarthome-demo
STATE=.state
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" AWS_PAGER=""

step() { echo; echo "==> $*"; }
save() { echo "$1=$2" >> "$STATE"; }

[ -f "$STATE" ] && { echo "Already deployed ($STATE exists). Run teardown.sh first to redeploy."; exit 1; }
command -v aws >/dev/null || { echo "AWS CLI not found: brew install awscli"; exit 1; }

step "Checking AWS sign-in"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text) \
  || { echo "Not signed in. Run: aws configure"; exit 1; }
echo "account $ACCOUNT, region $REGION"
: > "$STATE"; chmod 600 "$STATE"
save REGION "$REGION"

step "S3 bucket for clips (private, encrypted, clips expire after 30 days)"
BUCKET="$NAME-clips-$ACCOUNT"
if [ "$REGION" = "us-east-1" ]; then
  aws s3api create-bucket --bucket "$BUCKET" >/dev/null
else
  aws s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
fi
save BUCKET "$BUCKET"
aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-encryption --bucket "$BUCKET" --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
aws s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" --lifecycle-configuration \
  '{"Rules":[{"ID":"expire-clips","Status":"Enabled","Filter":{"Prefix":"clips/"},"Expiration":{"Days":30}}]}'

step "SQS queue + dead-letter queue"
DLQ_URL=$(aws sqs create-queue --queue-name inference-events-dlq --query QueueUrl --output text)
save DLQ_URL "$DLQ_URL"
DLQ_ARN=$(aws sqs get-queue-attributes --queue-url "$DLQ_URL" --attribute-names QueueArn --query Attributes.QueueArn --output text)
QUEUE_ATTRS=$(printf '{"VisibilityTimeout":"120","ReceiveMessageWaitTimeSeconds":"20","RedrivePolicy":"{\\"deadLetterTargetArn\\":\\"%s\\",\\"maxReceiveCount\\":\\"3\\"}"}' "$DLQ_ARN")
QUEUE_URL=$(aws sqs create-queue --queue-name inference-events --attributes "$QUEUE_ATTRS" --query QueueUrl --output text)
save QUEUE_URL "$QUEUE_URL"
QUEUE_ARN=$(aws sqs get-queue-attributes --queue-url "$QUEUE_URL" --attribute-names QueueArn --query Attributes.QueueArn --output text)

step "IAM role for the instance (S3 bucket, the two queues, SNS house topics, SSM shell)"
ROLE="$NAME-ec2"
aws iam create-role --role-name "$ROLE" --assume-role-policy-document \
  '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
save ROLE "$ROLE"
cat > /tmp/$NAME-policy.json <<POLICY
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":["s3:GetObject","s3:PutObject","s3:DeleteObject"],"Resource":"arn:aws:s3:::$BUCKET/*"},
 {"Effect":"Allow","Action":["s3:ListBucket","s3:GetBucketLocation","s3:GetLifecycleConfiguration","s3:PutLifecycleConfiguration"],"Resource":"arn:aws:s3:::$BUCKET"},
 {"Effect":"Allow","Action":["sqs:SendMessage","sqs:ReceiveMessage","sqs:DeleteMessage","sqs:ChangeMessageVisibility","sqs:GetQueueAttributes","sqs:GetQueueUrl"],"Resource":["$QUEUE_ARN","$DLQ_ARN"]},
 {"Effect":"Allow","Action":["sns:CreateTopic","sns:Subscribe","sns:ListSubscriptionsByTopic"],"Resource":"arn:aws:sns:$REGION:$ACCOUNT:house-*"},
 {"Effect":"Allow","Action":["sns:Publish"],"Resource":"*"},
 {"Effect":"Allow","Action":["bedrock:InvokeModel","bedrock:InvokeModelWithResponseStream"],"Resource":["arn:aws:bedrock:*::foundation-model/anthropic.*","arn:aws:bedrock:*:$ACCOUNT:inference-profile/*"]},
 {"Effect":"Allow","Action":["aws-marketplace:Subscribe","aws-marketplace:ViewSubscriptions"],"Resource":"*","Condition":{"StringEquals":{"aws:CalledViaLast":"bedrock.amazonaws.com"}}},
 {"Effect":"Allow","Action":["bedrock-mantle:CreateInference","bedrock-mantle:Get*","bedrock-mantle:List*"],"Resource":"arn:aws:bedrock-mantle:$REGION:$ACCOUNT:project/*"},
 {"Effect":"Allow","Action":["aws-marketplace:Subscribe","aws-marketplace:ViewSubscriptions"],"Resource":"*","Condition":{"StringEquals":{"aws:CalledViaLast":"bedrock-mantle.amazonaws.com"}}}
]}
POLICY
aws iam put-role-policy --role-name "$ROLE" --policy-name app --policy-document "file:///tmp/$NAME-policy.json"
aws iam attach-role-policy --role-name "$ROLE" --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam create-instance-profile --instance-profile-name "$ROLE" >/dev/null
aws iam add-role-to-instance-profile --instance-profile-name "$ROLE" --role-name "$ROLE"
echo "waiting for IAM to propagate..."; sleep 15

step "Security group: HTTP (port 80) only; no SSH (use SSM Session Manager)"
VPC_ID=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
[ "$VPC_ID" = "None" ] && { echo "No default VPC in $REGION"; exit 1; }
SG_ID=$(aws ec2 create-security-group --group-name "$NAME" --description "SmartHome demo HTTP" --vpc-id "$VPC_ID" --query GroupId --output text)
save SG_ID "$SG_ID"
aws ec2 authorize-security-group-ingress --group-id "$SG_ID" --protocol tcp --port 80 --cidr 0.0.0.0/0 >/dev/null

step "Launching $INSTANCE_TYPE (Ubuntu 24.04, 40 GB encrypted disk)"
AMI=$(aws ssm get-parameter --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id --query Parameter.Value --output text)
ADMIN_PASSWORD="Admin-$(openssl rand -hex 6)"
OWNER_PASSWORD="Owner-$(openssl rand -hex 6)"
save ADMIN_PASSWORD "$ADMIN_PASSWORD"
save OWNER_PASSWORD "$OWNER_PASSWORD"
sed -e "s#__REPO_URL__#$REPO_URL#" -e "s#__REPO_REF__#$REPO_REF#" -e "s#__REGION__#$REGION#" \
    -e "s#__BUCKET__#$BUCKET#" -e "s#__QUEUE_URL__#$QUEUE_URL#" -e "s#__DLQ_URL__#$DLQ_URL#" \
    -e "s#__ADMIN_PASSWORD__#$ADMIN_PASSWORD#" -e "s#__OWNER_PASSWORD__#$OWNER_PASSWORD#" \
    bootstrap.sh > "/tmp/$NAME-userdata.sh"
INSTANCE_ID=$(aws ec2 run-instances --image-id "$AMI" --instance-type "$INSTANCE_TYPE" \
  --iam-instance-profile Name="$ROLE" --security-group-ids "$SG_ID" \
  --metadata-options HttpTokens=required,HttpEndpoint=enabled \
  --block-device-mappings '[{"DeviceName":"/dev/sda1","Ebs":{"VolumeSize":40,"VolumeType":"gp3","Encrypted":true,"DeleteOnTermination":true}}]' \
  --user-data "file:///tmp/$NAME-userdata.sh" \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" \
  --query 'Instances[0].InstanceId' --output text)
save INSTANCE_ID "$INSTANCE_ID"
rm -f "/tmp/$NAME-userdata.sh" "/tmp/$NAME-policy.json"
aws ec2 wait instance-running --instance-ids "$INSTANCE_ID"
IP=$(aws ec2 describe-instances --instance-ids "$INSTANCE_ID" --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
save PUBLIC_IP "$IP"
echo "instance $INSTANCE_ID at $IP"

if [ -n "${ALERT_EMAIL:-}" ]; then
  step "Budget alert: email $ALERT_EMAIL at \$16 of a \$20/month budget"
  aws budgets create-budget --account-id "$ACCOUNT" \
    --budget '{"BudgetName":"'"$NAME"'","BudgetLimit":{"Amount":"20","Unit":"USD"},"TimeUnit":"MONTHLY","BudgetType":"COST"}' \
    --notifications-with-subscribers '[{"Notification":{"NotificationType":"ACTUAL","ComparisonOperator":"GREATER_THAN","Threshold":80,"ThresholdType":"PERCENTAGE"},"Subscribers":[{"SubscriptionType":"EMAIL","Address":"'"$ALERT_EMAIL"'"}]}]'
  save BUDGET "$NAME"
fi

step "Waiting for the app (first boot builds the images: about 15-20 minutes)"
for i in $(seq 1 180); do
  if curl -sf --max-time 5 "http://$IP/healthz" >/dev/null && curl -sf --max-time 5 "http://$IP/" | grep -q '<div id="root">'; then
    READY=1; break
  fi
  sleep 10; [ $((i % 6)) -eq 0 ] && echo "  still building... ($((i / 6)) min)"
done
[ -n "${READY:-}" ] || { echo "Not up after 30 min. Logs: aws ssm start-session --target $INSTANCE_ID, then: sudo tail -100 /var/log/smarthome-bootstrap.log"; exit 1; }
sleep 60  # seeding and password reset run just after the API comes up

cat <<DONE

Deployed: http://$IP
  Admin:  admin@smarthome.local / $ADMIN_PASSWORD
  Owners: owner1@smarthome.local, owner2@smarthome.local / $OWNER_PASSWORD
  Edge agent: set API_BASE=http://$IP in edge/.demo/edge.env
  Saved in infra/ec2-demo/.state (keep private). Stop all charges: infra/ec2-demo/teardown.sh
DONE
