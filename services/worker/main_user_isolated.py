"""Compatibility entrypoint for the canonical V2 worker.

The repository previously contained a second, independent worker loop with its own
settings, model and execution behavior. Keeping two trading engines made safety and
logic fixes easy to bypass. This entrypoint now delegates to trading_worker.py so all
launch methods use the same fail-closed setup/model/risk/execution pipeline.
"""

from __future__ import annotations

import os

from common.config import config, set_user_id
from common.trading_state import trading_state
from common.utils.logger import logger
from services.worker.trading_worker import main_loop


def _resolve_user_id() -> str:
    return (
        os.getenv("USER_ID")
        or os.getenv("USER_SESSION_ID")
        or getattr(config, "USER_ID", "default")
    )


if __name__ == "__main__":
    user_id = _resolve_user_id()
    set_user_id(user_id)
    trading_state.trading_disabled = False
    trading_state.disabled_reason = None
    logger.info(
        "main_user_isolated.py is a compatibility alias; starting canonical V2 worker "
        f"for USER_ID={config.USER_ID}"
    )
    main_loop(user_id)
