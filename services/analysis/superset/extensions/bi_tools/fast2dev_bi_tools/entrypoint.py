"""Superset extension entrypoint: registers the fast2.dev BI tools.

Superset names tools registered while an extension loads
``extensions.<publisher>.<name>.<tool>``. Agents reach these tools through the
MCP hub, where dotted names of that length break client tool-name limits, so
the tools register with plain names (save_chart, set_dashboard_layout, ...).
"""

from superset.extensions import context as _context

_state = _context._extension_context
_loading = getattr(_state, "current", None)
_state.current = None
try:
    from fast2dev_bi_tools import tools  # noqa: F401
finally:
    _state.current = _loading
