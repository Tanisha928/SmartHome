"""Email field type for request schemas.

Pydantic's ``EmailStr`` rejects special-use domains such as ``.local``. The seeded demo
accounts (``*@smarthome.local``) use one, so with ``EmailStr`` an admin could not link a
house to a demo owner and an owner could not save their profile. ``ContactEmail`` checks
the address shape only and lowercases the domain, the same normalization ``EmailStr`` does.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def _validate_email(value: str) -> str:
    value = value.strip()
    if len(value) > 320 or not _EMAIL_RE.match(value) or ".." in value.split("@", 1)[0]:
        raise ValueError("value is not a valid email address")
    local, domain = value.rsplit("@", 1)
    return f"{local}@{domain.lower()}"


ContactEmail = Annotated[str, AfterValidator(_validate_email)]
