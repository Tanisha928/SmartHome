"""Bedrock Runtime client, kept inside the persistence boundary like the other AWS clients."""

from __future__ import annotations

from typing import Any

import boto3
from botocore.config import Config

from app.core.config import get_settings


def create_bedrock_runtime_client() -> Any:
    """Credentials from the default chain (the EC2 instance role). Never the LocalStack
    endpoint: LocalStack has no Bedrock."""
    settings = get_settings()
    creds = settings.aws_static_credentials
    return boto3.client(
        "bedrock-runtime",
        region_name=settings.triage_region or settings.aws_region,
        config=Config(read_timeout=60, retries={"max_attempts": 3, "mode": "standard"}),
        aws_access_key_id=creds.get("aws_access_key_id"),
        aws_secret_access_key=creds.get("aws_secret_access_key"),
    )
