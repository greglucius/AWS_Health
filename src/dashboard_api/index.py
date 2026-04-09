"""
AWS Health Dashboard API

Serves health-event data to the dashboard frontend through API Gateway.

Endpoints
---------
GET /api/summary           Aggregated summary of current health posture
GET /api/events            List events (optional ?status=&service=&limit=)
GET /api/events/{eventArn} Single event detail
"""

import json
import os
import logging
import urllib.parse
from datetime import datetime, timezone, timedelta
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource('dynamodb')
EVENTS_TABLE = os.environ['EVENTS_TABLE']

CORS_HEADERS = {
    'Content-Type': 'application/json',
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET,OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type,Authorization',
}


class _DecimalEncoder(json.JSONEncoder):
    """Serialize DynamoDB Decimal values."""

    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super().default(obj)


def handler(event, context):
    """API Gateway event router."""
    path = event.get('path', '')
    method = event.get('httpMethod', 'GET')

    if method == 'OPTIONS':
        return _resp(200, {})

    try:
        if path == '/api/summary':
            return _handle_summary()
        if path == '/api/events':
            return _handle_events(event)
        if path.startswith('/api/events/'):
            return _handle_event_detail(event)
        return _resp(404, {'error': 'Not found'})
    except Exception as exc:
        logger.error('Unhandled error: %s', exc, exc_info=True)
        return _resp(500, {'error': 'Internal server error'})


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------

def _handle_summary():
    """Aggregate open, upcoming, and recently-closed events."""
    table = dynamodb.Table(EVENTS_TABLE)
    now = datetime.now(timezone.utc)

    open_events = _query_by_status(table, 'open')
    upcoming_events = _query_by_status(table, 'upcoming')

    yesterday = (now - timedelta(hours=24)).isoformat()
    closed_events = _query_by_status(table, 'closed')
    recent_closed = [
        e for e in closed_events
        if e.get('lastUpdatedTime', '') >= yesterday
    ]

    active = open_events + upcoming_events

    affected_accounts = {
        acct
        for evt in active
        for acct in evt.get('affectedAccounts', [])
    }

    summary = {
        'timestamp': now.isoformat(),
        'openEvents': len(open_events),
        'upcomingEvents': len(upcoming_events),
        'recentlyClosedEvents': len(recent_closed),
        'totalActiveEvents': len(active),
        'affectedAccountCount': len(affected_accounts),
        'affectedAccounts': sorted(affected_accounts),
        'byService': _count_by(active, 'service'),
        'byCategory': _count_by(active, 'eventTypeCategory'),
        'byRegion': _count_by(active, 'region'),
        'recentEvents': sorted(
            active,
            key=lambda e: e.get('lastUpdatedTime', e.get('startTime', '')),
            reverse=True,
        )[:10],
    }
    return _resp(200, summary)


def _handle_events(event):
    """Return a filtered, paginated list of events."""
    table = dynamodb.Table(EVENTS_TABLE)
    params = event.get('queryStringParameters') or {}

    status = params.get('status')
    service = params.get('service')
    limit = min(int(params.get('limit', '50')), 200)

    if status:
        items = _query_by_status(table, status)
    elif service:
        items = _query_by_service(table, service)
    else:
        items = table.scan(Limit=limit).get('Items', [])

    items.sort(key=lambda e: e.get('startTime', ''), reverse=True)
    items = items[:limit]

    return _resp(200, {'events': items, 'count': len(items)})


def _handle_event_detail(event):
    """Return a single event by ARN."""
    table = dynamodb.Table(EVENTS_TABLE)

    path_params = event.get('pathParameters') or {}
    event_arn = path_params.get('eventArn', '')
    if not event_arn:
        event_arn = event.get('path', '').replace('/api/events/', '')
    event_arn = urllib.parse.unquote(event_arn)

    resp = table.get_item(Key={'eventArn': event_arn})
    item = resp.get('Item')
    if not item:
        return _resp(404, {'error': 'Event not found'})
    return _resp(200, item)


# ---------------------------------------------------------------------------
# DynamoDB query helpers
# ---------------------------------------------------------------------------

def _query_by_status(table, status):
    items = []
    kwargs = {
        'IndexName': 'status-time-index',
        'KeyConditionExpression': Key('statusCode').eq(status),
    }
    while True:
        resp = table.query(**kwargs)
        items.extend(resp.get('Items', []))
        if 'LastEvaluatedKey' not in resp:
            break
        kwargs['ExclusiveStartKey'] = resp['LastEvaluatedKey']
    return items


def _query_by_service(table, service):
    items = []
    kwargs = {
        'IndexName': 'service-time-index',
        'KeyConditionExpression': Key('service').eq(service),
    }
    while True:
        resp = table.query(**kwargs)
        items.extend(resp.get('Items', []))
        if 'LastEvaluatedKey' not in resp:
            break
        kwargs['ExclusiveStartKey'] = resp['LastEvaluatedKey']
    return items


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _count_by(events, field):
    counts = {}
    for evt in events:
        key = evt.get(field, 'unknown')
        counts[key] = counts.get(key, 0) + 1
    return counts


def _resp(status_code, body):
    return {
        'statusCode': status_code,
        'headers': CORS_HEADERS,
        'body': json.dumps(body, cls=_DecimalEncoder, default=str),
    }
