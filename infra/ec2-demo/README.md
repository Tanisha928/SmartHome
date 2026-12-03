# Single-EC2 demo deployment

A low-cost way to run the whole platform on AWS for the class demo. It is the same Docker stack
as local development on one EC2 instance, with **real S3, SQS and SNS** instead of LocalStack.
The full production design (ALB, autoscaling groups, Multi-AZ RDS) is in `infra/terraform/`.

```
Browser ── http://<public-ip> ── nginx :80 ─┬─ dashboard (built SPA)
                                           ├─ /api, /ws ─ FastAPI ─┬─ PostgreSQL (container)
Edge agent ── /api/ingest ─────────────────┘                      ├─ MongoDB (container)
                                                                   ├─ S3 clips bucket   (AWS)
                     model worker ◄── SQS inference-events + DLQ ◄─┤  SQS               (AWS)
                     sweepers                                      └─ SNS house-* topics (AWS)
```

| | |
|---|---|
| Instance | c7i-flex.large (2 vCPU, 4 GB, Free plan eligible) + 40 GB gp3, Ubuntu 24.04, default VPC |
| Cost | about $2/day (instance + disk), paid from Free Tier credits; S3/SQS/SNS stay within the always-free allowances at demo volume |
| Access | port 80 only; no SSH (shell via SSM Session Manager) |
| AWS credentials | instance role scoped to the bucket, the two queues and `house-*` topics; no keys on the box |
| Passwords | seeded accounts get random passwords at deploy time (the seed script's defaults are public) |

## Deploy (from your Mac)

```bash
brew install awscli          # needs AWS CLI 2.32+ for `aws login`
aws login                    # signs in with your AWS console account in the browser
infra/ec2-demo/deploy.sh     # ~15-20 min: first boot builds the images
```

Options: `REPO_REF=main` (default `sakshat/e2e-fixes`; the branch must be pushed),
`AWS_REGION` (default `us-west-2`), `ALERT_EMAIL=you@example.com` (adds a $20/month budget alert).

The script prints the URL and the demo passwords, and saves them in `infra/ec2-demo/.state`
(git-ignored).

## Update to new code

Push the branch, then `infra/ec2-demo/update.sh` (add `REPO_REF=main` after the PR is merged).
It pulls the code on the instance through SSM Run Command, rebuilds the dashboard and any changed
images, and runs migrations. No SSH needed.

## Edge agent against the cloud

Register a device in A4 on the deployed dashboard, then run the agent from your Mac with
`API_BASE=http://<public-ip>` in `edge/.demo/edge.env` (or pass it to `scripts/demo_agent.sh`).

## Tear down (stops all charges)

```bash
infra/ec2-demo/teardown.sh
```

Deletes the instance and its disk (including the database), the clips bucket, the queues, the IAM
role, the security group and the `house-*` SNS topics.

## Troubleshooting

```bash
aws ssm start-session --target <instance-id>     # instance id is in .state
sudo tail -100 /var/log/smarthome-bootstrap.log
cd /opt/smarthome && sudo docker compose --env-file .env.aws -f infra/ec2-demo/docker-compose.yml logs --tail 50
```

## Known gaps versus the production design

- Plain HTTP (no domain/ACM certificate), so the refresh cookie is not `Secure` (`COOKIE_SECURE=false`).
- One instance in one AZ: no load balancer, autoscaling or Multi-AZ evidence.
- PostgreSQL and MongoDB run in containers on the instance disk instead of RDS and a dedicated host.
- SMS delivery fails while the account is in the SNS SMS sandbox; email-topic publishes succeed.
