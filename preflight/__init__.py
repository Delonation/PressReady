"""PressReady — PDF preflight analysis package.

Public entry point: :func:`preflight.report.run_full_analysis`.
"""

from .report import run_analysis, run_full_analysis

__all__ = ["run_analysis", "run_full_analysis"]
