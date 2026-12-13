"""Flow provider API owned by the studio integration layer.

Keep the queue, halt state, rate policy and accounting on one implementation.
Planning a shot never needs to load the browser client.
"""
from film_pipeline.production.halt import is_halted, read_halt
from film_pipeline.providers.capability import get_capability
from film_pipeline.providers.flow_rate_guard import (
    DEFAULT_ENDPOINT_COOLDOWN_S,
    DEFAULT_MAX_INFLIGHT,
    commit_staggered_submit_spacing,
    record_uploaded_frame_token,
    wait_staggered_submit_spacing_async,
)
from film_pipeline.providers.flow_staggered_queue import (
    HARD_HALT_MARKERS,
    FlowQueueItem,
    FlowStaggeredQueue,
    UltraRouteDecision,
    _classify_stop,
    _is_confirmed_provider_failure,
    _omni_credits,
    route_ultra_job,
)


def image_client():
    """Resolve the command parser and transport together, only for image intake."""
    from film_pipeline.providers._flow_ui import flow_send
    return flow_send
