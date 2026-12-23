#!/usr/bin/env bash
# Movie Magic - AWS Resource Provisioning Script (DynamoDB + SNS + IAM)
# Run with an administrator AWS CLI profile; do NOT run from the app itself.
set -euo pipefail

REGION="${AWS_REGION:-ap-south-1}"
TOPIC_NAME="MovieMagicBookingNotifications"

echo "==> Creating DynamoDB tables in ${REGION}..."

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name MovieMagic_Users \
  --attribute-definitions AttributeName=email,AttributeType=S \
  --key-schema AttributeName=email,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name MovieMagic_Movies \
  --attribute-definitions AttributeName=movie_id,AttributeType=S \
  --key-schema AttributeName=movie_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name MovieMagic_Theatres \
  --attribute-definitions AttributeName=theatre_id,AttributeType=S \
  --key-schema AttributeName=theatre_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name MovieMagic_Shows \
  --attribute-definitions AttributeName=show_id,AttributeType=S \
  --key-schema AttributeName=show_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name MovieMagic_Bookings \
  --attribute-definitions \
    AttributeName=booking_id,AttributeType=S \
    AttributeName=user_email,AttributeType=S \
    AttributeName=created_at,AttributeType=S \
  --key-schema AttributeName=booking_id,KeyType=HASH \
  --global-secondary-indexes \
    'IndexName=UserEmailIndex,KeySchema=[{AttributeName=user_email,KeyType=HASH},{AttributeName=created_at,KeyType=RANGE}],Projection={ProjectionType=ALL}' \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name MovieMagic_Notifications \
  --attribute-definitions AttributeName=notification_id,AttributeType=S \
  --key-schema AttributeName=notification_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

echo "==> Creating SNS topic ${TOPIC_NAME}..."
TOPIC_ARN=$(aws sns create-topic --region "${REGION}" --name "${TOPIC_NAME}" --query 'TopicArn' --output text)
echo "SNS_TOPIC_ARN=${TOPIC_ARN}"

echo "==> Done! Attach aws/iam_policy.json to your EC2 IAM Role and update .env with SNS_TOPIC_ARN."
