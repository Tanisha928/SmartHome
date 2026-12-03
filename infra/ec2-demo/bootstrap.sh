#!/bin/bash
# EC2 user-data for the single-instance demo. deploy.sh fills in the __PLACEHOLDERS__.
# Progress: /var/log/smarthome-bootstrap.log on the instance (also in the EC2 console output).
set -euxo pipefail
exec > >(tee -a /var/log/smarthome-bootstrap.log) 2>&1

REPO_URL="__REPO_URL__"
REPO_REF="__REPO_REF__"
REGION="__REGION__"
BUCKET="__BUCKET__"
QUEUE_URL="__QUEUE_URL__"
DLQ_URL="__DLQ_URL__"
ADMIN_PASSWORD="__ADMIN_PASSWORD__"
OWNER_PASSWORD="__OWNER_PASSWORD__"
APP=/opt/smarthome

# 2 GB swap: torch + Postgres + Mongo on a 4 GB instance.
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y docker.io docker-compose-v2 git curl
systemctl enable --now docker

rm -rf "$APP"
git clone --depth 1 --branch "$REPO_REF" "$REPO_URL" "$APP"
cd "$APP"

# Public address for CORS (IMDSv2).
TOKEN=$(curl -sX PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 300")
PUBLIC_IP=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4)

PG_PASSWORD=$(openssl rand -hex 16)
# Start from the local defaults, drop LocalStack-only keys, then override for AWS.
# AWS_ACCESS_KEY_ID/SECRET are removed entirely so boto3 uses the instance role.
grep -vE '^(ENV|DATABASE_URL|MONGO_URL|AWS_REGION|AWS_ENDPOINT_URL|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|S3_BUCKET|S3_PUBLIC_ENDPOINT_URL|SQS_QUEUE_URL|SQS_DLQ_URL|JWT_SECRET|INTERNAL_API_ENABLED|INTERNAL_API_KEY|CORS_ORIGINS|MONGO_DUMP_ENABLED|CLASSIFIER|MODEL_ENTRYPOINT|MODEL_PATH|DEMO_TRIGGERS_ENABLED)=' \
  .env.example > .env.aws
cat >> .env.aws <<ENV
ENV=demo
COOKIE_SECURE=false
POSTGRES_PASSWORD=$PG_PASSWORD
DATABASE_URL=postgresql+psycopg://smart:$PG_PASSWORD@postgres:5432/smarthome
MONGO_URL=mongodb://mongo:27017
AWS_REGION=$REGION
AWS_DEFAULT_REGION=$REGION
S3_BUCKET=$BUCKET
SQS_QUEUE_URL=$QUEUE_URL
SQS_DLQ_URL=$DLQ_URL
JWT_SECRET=$(openssl rand -hex 32)
INTERNAL_API_ENABLED=false
INTERNAL_API_KEY=$(openssl rand -hex 16)
CORS_ORIGINS=http://$PUBLIC_IP
MONGO_DUMP_ENABLED=false
CLASSIFIER=model
MODEL_ENTRYPOINT=app.ml.supplied_models:AccidentAudioModel
MODEL_PATH=/models/accident_model.pth
# Admin "Trigger glass break" button for the live demo (real ingest -> SQS -> model path).
DEMO_TRIGGERS_ENABLED=true
ENV
chmod 600 .env.aws

# Dashboard: same-origin build (VITE_API_BASE empty), served by nginx.
docker run --rm -v "$APP/frontend:/app" -w /app node:20-alpine sh -c "npm ci && npm run build"

COMPOSE="docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml"
$COMPOSE build backend  # one image shared by backend, model-worker and sweepers
$COMPOSE up -d

for _ in $(seq 1 120); do curl -sf http://localhost/healthz && break; sleep 5; done
$COMPOSE exec -T backend alembic upgrade head

# Seed demo data, then replace the seed script's well-known passwords: this box is public.
$COMPOSE cp scripts/seed_dev_data.py backend:/tmp/seed.py
$COMPOSE exec -T -e PYTHONPATH=/app backend python /tmp/seed.py > /dev/null
$COMPOSE exec -T -e PYTHONPATH=/app -e ADMIN_PASSWORD="$ADMIN_PASSWORD" -e OWNER_PASSWORD="$OWNER_PASSWORD" backend python - <<'PY'
import os
from app.core.security import hash_password
from app.persistence.pg.session import SessionLocal
from app.persistence.repositories.user_repo import UserRepository

db = SessionLocal()
users = UserRepository(db)
for email, key in [("admin@smarthome.local", "ADMIN_PASSWORD"),
                   ("owner1@smarthome.local", "OWNER_PASSWORD"),
                   ("owner2@smarthome.local", "OWNER_PASSWORD")]:
    user = users.get_by_email(email)
    if user is not None:
        users.update(user.user_id, password_hash=hash_password(os.environ[key]))
db.commit()
print("demo passwords set")
PY
$COMPOSE restart model-worker sweepers
echo "SMARTHOME_READY http://$PUBLIC_IP"
