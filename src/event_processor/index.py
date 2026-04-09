"""
AWS Health Event Processor

Handles real-time AWS Health events delivered via EventBridge.
Stores events in DynamoDB and sends SNS notifications for critical events.
"""

import json
import os
import time
import logging
from datetime import datetime, timezone

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource('dynamodb')
sns = boto3.client('sns')
health = boto3.client('health', region_name='us-east-1')

EVENTS_TABLE = os.environ['EVENTS_TABLE']
ALERTS_TOPIC = os.environ['ALERTS_TOPIC']

NOTIFY_CATEGORIES = {'issue', 'accountNotification'}


def handler(event, context):
    """Process an AWS Health event from EventBridge."""
    logger.info('Received health event: %s', json.dumps(event))

    detail = event.get('detail', {})
    event_arn = detail.get('eventArn', '')

    if not event_arn:
        logger.warning('No eventArn in event detail — skipping')
        return {'statusCode': 400, 'body': 'Missing eventArn'}

    table = dynamodb.Table(EVENTS_TABLE)

    item = _build_item(event, detail, event_arn)

    # Enrich with affected-account data
    try:
        affected = _get_affected_accounts(event_arn)
        item['affectedAccounts'] = affected
        item['affectedAccountCount'] = len(affected)
    except Exception as exc:
        logger.warning('Could not fetch affected accounts: %s', exc)
        item['affectedAccounts'] = []
        item['affectedAccountCount'] = 0

    # DynamoDB does not allow empty-string attribute values
    item = {k: v for k, v in item.items() if v != ''}

    table.put_item(Item=item)
    logger.info('Stored event %s', event_arn)

    # Notify on critical / account-level events that are not already closed
    category = detail.get('eventTypeCategory', '').lower()
    status = detail.get('statusCode', '').lower()
    if category in NOTIFY_CATEGORIES and status != 'closed':
        _send_notification(item)

    return {'statusCode': 200, 'body': f'Processed {event_arn}'}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_item(event, detail, event_arn):
    """Construct a DynamoDB item from the EventBridge payload."""
    return {
        'eventArn': event_arn,
        'service': detail.get('service', 'UNKNOWN'),
        'eventTypeCode': detail.get('eventTypeCode', ''),
        'eventTypeCategory': detail.get('eventTypeCategory', ''),
        'eventScopeCode': detail.get('eventScopeCode', ''),
        'region': detail.get('eventRegion', event.get('region', '')),
        'startTime': detail.get('startTime', ''),
        'endTime': detail.get('endTime', ''),
        'lastUpdatedTime': detail.get(
            'lastUpdatedTime',
            datetime.now(timezone.utc).isoformat(),
        ),
        'statusCode': detail.get('statusCode', 'open'),
        'description': _extract_description(detail),
        'source': event.get('source', 'aws.health'),
        'ingestionTime': datetime.now(timezone.utc).isoformat(),
        'ttl': int(time.time()) + 90 * 86400,
    }


def _extract_description(detail):
    """Pull the human-readable description out of the event detail."""
    desc = detail.get('eventDescription', {})
    if isinstance(desc, dict):
        return desc.get('latestDescription', '')
    if isinstance(desc, list):
        for entry in desc:
            if entry.get('language') == 'en_US':
                return entry.get('latestDescription', '')
        if desc:
            return desc[0].get('latestDescription', '')
    return str(desc) if desc else ''


def _get_affected_accounts(event_arn):
    """Return the list of account IDs affected by a health event."""
    accounts = []
    try:
        paginator = health.get_paginator(
            'describe_affected_accounts_for_organization',
        )
        for page in paginator.paginate(eventArn=event_arn):
            accounts.extend(page.get('affectedAccounts', []))
    except health.exceptions.OrganizationNotInUseException:
        logger.info('Organizational health view not enabled')
    return accounts


def _send_notification(item):
    """Publish an SNS alert for a health event."""
    subject = (
        f"[AWS Health] {item.get('eventTypeCategory', 'Event')}: "
        f"{item.get('service', 'Unknown')} — {item.get('eventTypeCode', '')}"
    )[:100]

    body = '\n'.join([
        'AWS Health Event Notification',
        '',
        f"Service:           {item.get('service', 'N/A')}",
        f"Region:            {item.get('region', 'N/A')}",
        f"Category:          {item.get('eventTypeCategory', 'N/A')}",
        f"Status:            {item.get('statusCode', 'N/A')}",
        f"Started:           {item.get('startTime', 'N/A')}",
        f"Event ARN:         {item.get('eventArn', 'N/A')}",
        '',
        f"Affected Accounts: {item.get('affectedAccountCount', 0)}",
        '',
        'Description:',
        (item.get('description', 'No description available'))[:2000],
    ])

    sns.publish(TopicArn=ALERTS_TOPIC, Subject=subject, Message=body)
    logger.info('Sent SNS notification for %s', item.get('eventArn'))
