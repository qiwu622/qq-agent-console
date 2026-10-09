"""Bounded local deployment lease; it never changes or replays task state."""
import json
from pathlib import Path
import re
import time


class DeploymentDeferred(Exception):
    """No executor input was submitted; ingress can remain queued safely."""


def active_deployment_lease(db_path, now=None):
    if not db_path:
        return None
    now = time.time() if now is None else now
    path = Path(db_path).parent / 'admin-panel/deployment-lease.json'
    try:
        if path.stat().st_size > 4096:
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        owner, expiry = value.get('owner'), value.get('expiresAt')
        if not isinstance(owner, str) or not re.fullmatch(r'[a-f0-9]{32}', owner):
            return None
        if not isinstance(expiry, (int,float)) or not now < expiry <= now+600:
            return None
        # File mtime supports clients that only supplied owner/expiresAt.
        issued = value.get('issuedAt', path.stat().st_mtime)
        if not isinstance(issued,(int,float)) or not issued <= now+5 or not 0 < expiry-issued <= 600:
            return None
        return {'owner':owner, 'expiresAt':expiry}
    except (OSError, ValueError, TypeError, AttributeError):
        return None
