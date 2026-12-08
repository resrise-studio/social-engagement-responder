"""Automation safety guard – single source of truth for AUTOMATION_ENABLED.

Usage:
    from scripts.automation_guard import require_automation_enabled
    require_automation_enabled()

This function reads `AUTOMATION_ENABLED` from the environment and raises
SystemExit if it is not explicitly set to "true". Place this call at the
very top of every script that can trigger Instagram browser/Playwright
automation (ig_publisher.py, ig_replier.py, run_daily_automation.py,
autorun_rotation.py, ig_browsing.py, telegram_controller_bot.py, etc.).
"""

import os
import sys


def require_automation_enabled() -> None:
    """Exit the process if AUTOMATION_ENABLED is not 'true'.

    The check is case-insensitive. Defaults to "true" if the variable is
    missing so that existing CI / test runs don't break unless explicitly
    disabled.
    """
    if os.getenv("AUTOMATION_ENABLED", "true").lower() != "true":
        print(
            "⚠️ AUTOMATION_ENABLED is not set to true – exiting to prevent "
            "unintended Instagram browser/Playwright automation.",
            flush=True,
        )
        raise SystemExit(0)


def is_automation_enabled() -> bool:
    """Return True if automation is enabled (for conditional logic)."""
    return os.getenv("AUTOMATION_ENABLED", "true").lower() == "true"