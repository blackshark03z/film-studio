"""Agentic Filmmaking v2 package (local-first scheduler, lease pool, pre-send critic, causal repair, scene conform, router)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from film_pipeline.agentic.capability_router import CapabilityRouter
    from film_pipeline.agentic.causal_repair import CausalRepairRouter
    from film_pipeline.agentic.incremental_conform import SceneIncrementalConformer
    from film_pipeline.agentic.lease_pool import AccountLeasePool
    from film_pipeline.agentic.pre_send_critic import PreSendCritic
    from film_pipeline.agentic.scheduler import WaveDAGScheduler, suggest_setup_anchors

__all__ = [
    "AccountLeasePool",
    "CapabilityRouter",
    "CausalRepairRouter",
    "PreSendCritic",
    "SceneIncrementalConformer",
    "WaveDAGScheduler",
    "suggest_setup_anchors",
]


def __getattr__(name: str) -> Any:
    if name == "AccountLeasePool":
        from film_pipeline.agentic.lease_pool import AccountLeasePool
        value: Any = AccountLeasePool
    elif name == "CapabilityRouter":
        from film_pipeline.agentic.capability_router import CapabilityRouter
        value = CapabilityRouter
    elif name == "CausalRepairRouter":
        from film_pipeline.agentic.causal_repair import CausalRepairRouter
        value = CausalRepairRouter
    elif name == "PreSendCritic":
        from film_pipeline.agentic.pre_send_critic import PreSendCritic
        value = PreSendCritic
    elif name == "SceneIncrementalConformer":
        from film_pipeline.agentic.incremental_conform import SceneIncrementalConformer
        value = SceneIncrementalConformer
    elif name == "WaveDAGScheduler":
        from film_pipeline.agentic.scheduler import WaveDAGScheduler
        value = WaveDAGScheduler
    elif name == "suggest_setup_anchors":
        from film_pipeline.agentic.scheduler import suggest_setup_anchors
        value = suggest_setup_anchors
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
