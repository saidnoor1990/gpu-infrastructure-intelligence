#!/usr/bin/env python3
"""Create .env with random secrets. Never overwrites an existing file."""

import os
import re
import secrets
from pathlib import Path

root = Path(__file__).parents[1]
target = root / ".env"
if target.exists():
    print(".env already exists; left unchanged")
else:
    text = re.sub(
        r"^(GII_CONTROL_TOKEN|GRAFANA_ADMIN_PASSWORD)=$",
        lambda m: f"{m[1]}={secrets.token_urlsafe(24)}",
        (root / ".env.example").read_text(),
        flags=re.M,
    )
    # Create with owner-only permissions from the start, not world-readable then chmod.
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)
    print("created .env with random secrets")
