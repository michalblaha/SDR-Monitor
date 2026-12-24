"""Health probes local to each service, without outside HTTP dependencies."""

import sys
import time
import urllib.request

from common import ANALYSIS, DETECTION, read_json

if sys.argv[1] == "scanner":
    with urllib.request.urlopen("http://127.0.0.1:8680/health", timeout=3) as response:
        sys.exit(0 if response.status == 200 else 1)
path = ANALYSIS if sys.argv[1] == "ai" else DETECTION
state = read_json(path / "health.json", {})
# Login is reported separately. An AI worker waiting for credentials is alive.
sys.exit(0 if time.time() - state.get("time", 0) < 30 and state.get("status") != "error" else 1)
