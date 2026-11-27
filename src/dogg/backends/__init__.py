"""Model backends (spec §9)."""

from dogg.backends.base import (
    Backend,
    BackendError,
    BackendRequest,
    BackendResponse,
    McpServerSpec,
    Prompt,
    RateLimited,
    SchemaError,
    StepLimitReached,
    ToolCall,
    ToolError,
)
from dogg.backends.build import build_backend
from dogg.backends.replay import RecordingBackend, ReplayBackend, ReplayMiss, maybe_record
from dogg.backends.runner import AllBackendsLimited, describe_validation_error, run, run_on

__all__ = [
    "AllBackendsLimited",
    "Backend",
    "BackendError",
    "BackendRequest",
    "BackendResponse",
    "McpServerSpec",
    "Prompt",
    "RateLimited",
    "RecordingBackend",
    "ReplayBackend",
    "ReplayMiss",
    "SchemaError",
    "StepLimitReached",
    "ToolCall",
    "ToolError",
    "build_backend",
    "describe_validation_error",
    "maybe_record",
    "run",
    "run_on",
]
