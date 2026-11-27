"""Read-only operational evidence from official DeepSeek development ledgers."""

from contextlib import closing
import json
import sqlite3
from urllib.parse import urlsplit


def official_provider_counts(run):
    """Count request states without copying raw requests, responses, or errors."""
    ledgers = []
    for path in sorted(run.glob('provider*/deepseek-debug.sqlite3')):
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.execute('BEGIN')
            # A running job may have created the file and not yet committed its schema.
            if db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('settings','calls')").fetchone()[0] != 2:
                continue
            settings = db.execute('SELECT value FROM settings WHERE id=1').fetchone()
            if settings is None:
                continue
            identity = json.loads(settings[0])
            endpoint = urlsplit(identity.get('endpoint', ''))
            if endpoint.scheme != 'https' or endpoint.netloc != 'api.deepseek.com' or identity.get('model') != 'deepseek-flash':
                continue
            counts = dict(db.execute('SELECT status, COUNT(*) FROM calls GROUP BY status'))
            # Older or fixture ledgers may only store status counts.
            columns = {row[1] for row in db.execute('PRAGMA table_info(calls)')}
            billing_blocked = bool('http_error' in counts and 'error' in columns and db.execute(
                "SELECT 1 FROM calls WHERE status='http_error' AND error LIKE 'HTTP 402:%Insufficient Balance%' LIMIT 1"
            ).fetchone())
        ledgers.append({'path': str(path), 'endpoint': identity['endpoint'], 'counts': counts, 'insufficient_balance': billing_blocked})
    return ledgers
