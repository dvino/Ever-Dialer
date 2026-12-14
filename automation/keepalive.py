#!/usr/bin/env python3
"""Keep the scheduled upstream monitor active with one small monthly commit."""

import base64
from datetime import datetime, timezone
import os
import sys

from releases import api, repository


PATH = ".github/upstream-monitor.txt"
NOTICE = "Ever Dialer upstream release monitoring"


def keep_alive():
    if not os.environ.get("GH_TOKEN"):
        raise RuntimeError("The maintenance job requires its repository token")
    repo = repository()
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    current = api(f"/repos/{repo}/contents/{PATH}", missing_ok=True)
    content = f"{NOTICE}\n{month}\n"
    payload = {
        "message": "Keep the upstream release monitor active [skip ci]",
        "content": base64.b64encode(content.encode()).decode(),
    }
    if current is not None:
        previous = base64.b64decode(current["content"]).decode()
        if not previous.startswith(NOTICE + "\n"):
            raise RuntimeError("The maintenance path contains an unrelated file; refusing to replace it")
        if previous == content:
            print("The monitor has already recorded activity this month.")
            return
        payload["sha"] = current["sha"]
    api(f"/repos/{repo}/contents/{PATH}", "PUT", payload)
    print("Recorded monthly activity for the hourly release monitor.")


if __name__ == "__main__":
    try:
        keep_alive()
    except (RuntimeError, ValueError, KeyError) as error:
        print("ERROR: " + str(error), file=sys.stderr)
        sys.exit(1)
