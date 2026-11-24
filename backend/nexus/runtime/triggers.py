"""Pure-Python 5-field cron evaluator and constant-time HMAC-SHA256 webhook verifier."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone

_MACROS = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

_MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_DOW_NAMES = {
    "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
}


def _parse_atom(token: str, min_val: int, max_val: int, names: dict[str, int] | None, allow_seven_sunday: bool) -> int:
    low = token.strip().lower()
    if names and low in names:
        return names[low]
    if not low.isdigit():
        raise ValueError(f"Invalid cron token '{token}'")
    val = int(low)
    if allow_seven_sunday and val == 7:
        return 0
    if val < min_val or val > max_val:
        raise ValueError(f"Cron value {val} out of bounds [{min_val}, {max_val}]")
    return val


def _parse_cron_field(
    field_expr: str,
    min_val: int,
    max_val: int,
    *,
    names: dict[str, int] | None = None,
    allow_seven_sunday: bool = False,
) -> set[int]:
    values: set[int] = set()
    for part in field_expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty segment in cron field '{field_expr}'")

        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            if not step_str.isdigit() or int(step_str) <= 0:
                raise ValueError(f"Invalid cron step '{step_str}'")
            step = int(step_str)
        else:
            base = part

        if base == "*":
            values.update(range(min_val, max_val + 1, step))
        elif "-" in base:
            start_s, end_s = base.split("-", 1)
            start = _parse_atom(start_s, min_val, max_val, names, allow_seven_sunday)
            end = _parse_atom(end_s, min_val, max_val, names, allow_seven_sunday)
            if allow_seven_sunday and end == 0 and start > 0:
                # e.g. 5-7 -> Fri, Sat, Sun (5, 6, 0)
                values.update(v % 7 for v in range(start, 8, step))
            elif start > end:
                raise ValueError(f"Cron range start {start} > end {end}")
            else:
                values.update(range(start, end + 1, step))
        else:
            val = _parse_atom(base, min_val, max_val, names, allow_seven_sunday)
            if "/" in part:
                values.update(range(val, max_val + 1, step))
            else:
                values.add(val)
    return values


def cron_matches(expr: str, dt_utc: datetime) -> bool:
    """Evaluate whether a 5-field cron expression matches the given UTC datetime."""
    cleaned = expr.strip()
    if cleaned.lower() in _MACROS:
        cleaned = _MACROS[cleaned.lower()]
    fields = cleaned.split()
    if len(fields) != 5:
        raise ValueError(f"Cron expression must have exactly 5 fields, got {len(fields)}: '{expr}'")

    if dt_utc.tzinfo is not None:
        dt = dt_utc.astimezone(timezone.utc)
    else:
        dt = dt_utc

    minutes = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    doms = _parse_cron_field(fields[2], 1, 31)
    months = _parse_cron_field(fields[3], 1, 12, names=_MONTH_NAMES)
    dows = _parse_cron_field(fields[4], 0, 6, names=_DOW_NAMES, allow_seven_sunday=True)

    # Python weekday(): Monday=0..Sunday=6; Cron DOW: Sunday=0..Saturday=6
    cron_dow = (dt.weekday() + 1) % 7

    dom_wild = fields[2] == "*"
    dow_wild = fields[4] == "*"
    if not dom_wild and not dow_wild:
        day_match = (dt.day in doms) or (cron_dow in dows)
    else:
        day_match = (dt.day in doms) and (cron_dow in dows)

    return (dt.minute in minutes) and (dt.hour in hours) and (dt.month in months) and day_match


def compute_webhook_hmac(payload_bytes: bytes, secret: str) -> str:
    """Compute canonical 'sha256=<hex>' HMAC-SHA256 signature for webhook payloads."""
    digest = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook_hmac(payload_bytes: bytes, signature_header: str, secret: str) -> bool:
    """Verify an HMAC-SHA256 webhook signature in constant time."""
    if not signature_header or not secret:
        return False
    provided = signature_header.strip()
    if provided.lower().startswith("sha256="):
        provided_hex = provided[7:].strip().lower()
    else:
        provided_hex = provided.lower()
    expected_hex = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest().lower()
    return hmac.compare_digest(expected_hex, provided_hex)
