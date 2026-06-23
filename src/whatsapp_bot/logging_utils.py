from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger("whatsapp_bot")
logger.setLevel(logging.INFO)


def log_event(message: str, **fields: Any) -> None:
    logger.info(json.dumps({"message": message, **fields}, default=str, sort_keys=True))


def log_error(message: str, **fields: Any) -> None:
    logger.exception(json.dumps({"message": message, **fields}, default=str, sort_keys=True))

