#!/bin/bash
# Deploy everything to the Learner Lab. Safe to run again after every change or when your IP changes.
#   infra/deploy.sh                      deploy
#   MAX_HOP=1 MIN_ETH=1 infra/deploy.sh  set the crawl limits (default: 6 hops, 1 ETH)
#   DAILY_SCHEDULE=yes infra/deploy.sh   also create the daily schedule
set -euo pipefail
cd "$(dirname "$0")/.."
export AWS_DEFAULT_REGION=us-east-1 AWS_PAGER=""

[ ! -f .env ] || source .env
: "${SUFFIX:?Set SUFFIX in .env, see README.md, step 3}"
BUCKET=bybit-trace-$SUFFIX
WEB_BUCKET=bybit-trace-web-$SUFFIX
STACK=bybit-trace
BUILD=$(mktemp -d)
trap 'rm -rf "$BUILD"' EXIT

aws sts get-caller-identity >/dev/null
for name in etherscan-api-key neo4j-password; do
  aws ssm get-parameter --name "/bybit-trace/$name" >/dev/null 2>&1 ||
    { echo "Missing SSM parameter /bybit-trace/$name - see README.md, step 2"; exit 1; }
done

aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null || aws s3 mb "s3://$BUCKET"
aws s3 cp data/ "s3://$BUCKET/seeds/" --recursive --exclude "*" --include "*.txt" --include "*.csv"

echo "BUCKET=$BUCKET
WEB_ORIGIN=http://$WEB_BUCKET.s3-website-us-east-1.amazonaws.com" > "$BUILD/deploy.env"
COPYFILE_DISABLE=1 tar czf "$BUILD/app.tar.gz" --exclude __pycache__ \
  Dockerfile .dockerignore requirements.txt graph api infra/host.sh -C "$BUILD" deploy.env
aws s3 cp "$BUILD/app.tar.gz" "s3://$BUCKET/deploy/app.tar.gz"

# Keep the image of an existing instance: a newer one would replace the instance.
AMI=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Parameters[?ParameterKey=='AmiId'].ParameterValue" --output text 2>/dev/null || true)
[ -n "$AMI" ] || AMI=$(aws ssm get-parameter --query Parameter.Value --output text \
  --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64)

find crawler public_fetch cleaner -name __pycache__ -prune -exec rm -rf {} +
aws cloudformation package --template-file infra/template.yaml --s3-bucket "$BUCKET" --s3-prefix deploy \
  --output-template-file "$BUILD/packaged.yaml" >/dev/null
# Always send the crawl limits: CloudFormation keeps the previous value of a parameter that is left out.
aws cloudformation deploy --template-file "$BUILD/packaged.yaml" --stack-name "$STACK" --no-fail-on-empty-changeset \
  --parameter-overrides DataBucket="$BUCKET" WebBucket="$WEB_BUCKET" AmiId="$AMI" \
    MaxHop="${MAX_HOP:-6}" MinEth="${MIN_ETH:-1}" \
    MyIp="$(curl -4 -fsS https://checkip.amazonaws.com)/32" ${DAILY_SCHEDULE:+DailySchedule="$DAILY_SCHEDULE"}

output() {
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

echo "window.API_URL = \"$(output ApiUrl)\";" > "$BUILD/config.js"
aws s3 sync web/ "s3://$WEB_BUCKET/" --exclude config.js
aws s3 cp "$BUILD/config.js" "s3://$WEB_BUCKET/config.js"

# A new instance installs itself at first boot; a running one gets the new code here.
# Wait for the first boot: both install Docker, and at the same time one of them fails.
aws ssm send-command --document-name AWS-RunShellScript --instance-ids "$(output InstanceId)" \
  --parameters "commands=[\"cloud-init status --wait; cd /opt/bybit-trace && aws s3 cp s3://$BUCKET/deploy/app.tar.gz . && tar xzf app.tar.gz && bash infra/host.sh\"]" \
  >/dev/null 2>&1 || echo "Instance not reachable yet. If it is new, it installs itself; if it was stopped, start it and deploy again."

aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output table
