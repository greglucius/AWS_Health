#!/usr/bin/env bash
#
# deploy.sh — Build and deploy the AWS Organizational Health Dashboard
#
# Prerequisites:
#   1. AWS SAM CLI installed        (https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html)
#   2. AWS CLI configured           (aws configure)
#   3. Appropriate IAM permissions   (CloudFormation, Lambda, DynamoDB, SNS, S3, CloudFront, API Gateway, IAM, CloudWatch, EventBridge, Health)
#   4. AWS Organizations enabled with Health organizational view:
#        aws health enable-health-service-access-for-organization
#   5. Business or Enterprise Support plan on the management account
#
# Usage:
#   ./deploy.sh                           # Interactive guided deploy
#   ./deploy.sh --stack-name my-stack \
#     --email admin@example.com           # Non-interactive
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Defaults
STACK_NAME="${STACK_NAME:-aws-health-dashboard}"
AWS_REGION="${AWS_REGION:-us-east-1}"
NOTIFICATION_EMAIL="${NOTIFICATION_EMAIL:-}"

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --stack-name)  STACK_NAME="$2";           shift 2 ;;
    --email)       NOTIFICATION_EMAIL="$2";   shift 2 ;;
    --region)      AWS_REGION="$2";           shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--stack-name NAME] [--email EMAIL] [--region REGION]"
      exit 0 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

# ---------------------------------------------------------------------------
# Prompt for required values if missing
# ---------------------------------------------------------------------------
if [[ -z "$NOTIFICATION_EMAIL" ]]; then
  read -rp "Notification email address: " NOTIFICATION_EMAIL
fi

echo ""
echo "============================================"
echo " AWS Organizational Health Dashboard Deploy"
echo "============================================"
echo " Stack name : $STACK_NAME"
echo " Region     : $AWS_REGION"
echo " Email      : $NOTIFICATION_EMAIL"
echo "============================================"
echo ""

# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
echo ">>> Building SAM application..."
sam build --region "$AWS_REGION"

# ---------------------------------------------------------------------------
# Deploy
# ---------------------------------------------------------------------------
echo ">>> Deploying stack '$STACK_NAME' to $AWS_REGION..."
sam deploy \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" \
  --resolve-s3 \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides \
    "NotificationEmail=$NOTIFICATION_EMAIL" \
  --no-fail-on-empty-changeset \
  --tags "Application=$STACK_NAME"

# ---------------------------------------------------------------------------
# Upload dashboard UI
# ---------------------------------------------------------------------------
DASHBOARD_BUCKET=$(aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='DashboardBucketName'].OutputValue" \
  --output text 2>/dev/null || echo "")

if [[ -n "$DASHBOARD_BUCKET" && "$DASHBOARD_BUCKET" != "None" ]]; then
  echo ">>> Uploading dashboard UI to s3://$DASHBOARD_BUCKET ..."
  aws s3 sync dashboard/ "s3://$DASHBOARD_BUCKET/" \
    --region "$AWS_REGION" \
    --delete \
    --cache-control "max-age=300"
  echo "    Dashboard UI uploaded."
fi

# ---------------------------------------------------------------------------
# Print outputs
# ---------------------------------------------------------------------------
echo ""
echo "============================================"
echo " Deployment Complete"
echo "============================================"
aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[].[OutputKey, OutputValue]" \
  --output table
echo ""
echo "IMPORTANT: Confirm the SNS subscription email sent to $NOTIFICATION_EMAIL"
echo ""
