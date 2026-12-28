"""Cross-platform CLI package for opencode-rebar-detailer.

Thin orchestration layer that delegates to the existing modules under
``.opencode/tools`` while enforcing environment bootstrap, input preflight,
and structured JSON error/telemetry reporting.
"""
__all__ = ["__version__"]
__version__ = "1.0.0"
