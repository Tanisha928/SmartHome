"""Shared pytest fixtures — expanded in later phases."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

# Unit tests use dependency overrides and must not start production listeners or
# attempt to connect to MongoDB/PostgreSQL during FastAPI lifespan startup.
os.environ.setdefault("ENV", "test")


@pytest.fixture
def client() -> TestClient:
    from app.main import create_app

    return TestClient(create_app())
