"""
AWS Health Event Collector

Runs on a schedule to perform a full sweep of organisational health events via
the AWS Health API and upsert them into DynamoDB.
"""

import json
import os
import time
import logging
from datetime import datetime, timezone, timedelta

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource('dynamodb')
health = boto3.client('health', region_name='us-east-1')

EVENTS_TABLE = os.environ['EVENTS_TABLE']
RETENTION_DAYS = int(os.environ.get('RETENTION_DAYS', '90'))


def handler(event, context):
    """Collect AWS Health events for the entire organization."""
    logger.info('Starting scheduled health-event collection')

    table = dynamodb.Table(EVENTS_TABLE)
    now = datetime.now(timezone.utc)
    lookback = now - timedelta(days=7)
    events_processed = 0

    try:
        # Open and upcoming events — always collect the full set
        for status in ('open', 'upcoming'):
            events_processed += _collect_events(table, now, [status])

        # Recently closed — only the last 7 days
        events_processed += _collect_events(
            table, now, ['closed'], start_after=lookback,
        )

    except health.exceptions.OrganizationNotInUseException:
        msg = (
            'AWS Health organizational view is not enabled. '
            'Run: aws health enable-health-service-access-for-organization'
        )
        logger.error(msg)
        return {'statusCode': 500, 'body': msg}

    logger.info('Collection complete — %d events processed', events_processed)
    return {'statusCode': 200, 'body': f'Collected {events_processed} events'}


# ---------------------------------------------------------------------------
# Collection helpers
# ---------------------------------------------------------------------------

def _collect_events(table, now, status_codes, start_after=None):
    """Page through DescribeEventsForOrganization and upsert each event."""
    count = 0
    filter_arg = {'eventStatusCodes': status_codes}
    if start_after:
        filter_arg['startTimes'] = [{'from': start_after}]

    paginator = health.get_paginator('describe_events_for_organization')
    for page in paginator.paginate(filter=filter_arg):
        for evt in page.get('events', []):
            _upsert_event(table, evt, now)
            count += 1

    logger.info('Collected %d events with status=%s', count, status_codes)
    return count


def _upsert_event(table, evt, now):
    """Fetch details + affected accounts for *evt* and write to DynamoDB."""
    event_arn = evt.get('arn', '')
    if not event_arn:
        return

    description = _fetch_description(event_arn)
    affected_accounts = _fetch_affected_accounts(event_arn)

    item = {
        'eventArn': event_arn,
        'service': evt.get('service', 'UNKNOWN'),
        'eventTypeCode': evt.get('eventTypeCode', ''),
        'eventTypeCategory': evt.get('eventTypeCategory', ''),
        'eventScopeCode': evt.get('eventScopeCode', ''),
        'region': evt.get('region', ''),
        'availabilityZone': evt.get('availabilityZone', ''),
        'statusCode': evt.get('statusCode', ''),
        'affectedAccounts': affected_accounts,
        'affectedAccountCount': len(affected_accounts),
        'ingestionTime': now.isoformat(),
        'ttl': int(time.time()) + RETENTION_DAYS * 86400,
    }

    for field in ('startTime', 'endTime', 'lastUpdatedTime'):
        val = evt.get(field)
        if val:
            item[field] = val.isoformat() if hasattr(val, 'isoformat') else str(val)

    if description:
        item['description'] = description

    # Strip empty strings (DynamoDB constraint)
    item = {k: v for k, v in item.items() if v != ''}

    table.put_item(Item=item)


def _fetch_description(event_arn):
    """Return the latest English description for *event_arn*."""
    try:
        resp = health.describe_event_details_for_organization(
            organizationEventDetailFilters=[{'eventArn': event_arn}],
        )
        for detail in resp.get('successfulSet', []):
            return detail.get('eventDescription', {}).get('latestDescription', '')
    except Exception as exc:
        logger.warning('Could not fetch details for %s: %s', event_arn, exc)
    return ''


def _fetch_affected_accounts(event_arn):
    """Return account IDs affected by *event_arn*."""
    accounts = []
    try:
        paginator = health.get_paginator(
            'describe_affected_accounts_for_organization',
        )
        for page in paginator.paginate(eventArn=event_arn):
            accounts.extend(page.get('affectedAccounts', []))
    except Exception as exc:
        logger.warning('Could not fetch affected accounts for %s: %s', event_arn, exc)
    return accounts
