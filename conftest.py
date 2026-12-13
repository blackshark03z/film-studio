"""Cross-package test dependencies are supplied by the repository test harness."""
import pytest


@pytest.fixture
def lane_autopilot():
    """Exercise the actual AFP implementation in contract tests without importing it at collection."""
    from film_pipeline.agentic import lane_autopilot as autopilot
    return autopilot
