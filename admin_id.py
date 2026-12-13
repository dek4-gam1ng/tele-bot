"""Only accept one positive private chat ID. Never log its value."""
import os
import re


def private_id():
    raw = os.getenv("TELEGRAM_ADMIN_ID", "").strip().strip("\ufeff")
    if not raw:
        raise RuntimeError("TELEGRAM_ADMIN_ID is empty or unavailable")
    match = re.fullmatch(
        r"""(?:(?:your\s*id|user\s*id|telegram_admin_id|id)\s*[:=]\s*)?['"]?\s*([1-9][0-9]{4,15})\s*['"]?""",
        raw, re.I
    )
    if not match:
        if raw.startswith("-"):
            raise RuntimeError("Admin ID is negative; a private user ID is required")
        raise RuntimeError("Admin secret must contain one positive numeric Telegram user ID")
    return int(match.group(1))
