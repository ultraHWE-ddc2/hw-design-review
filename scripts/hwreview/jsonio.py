"""JSON reading that refuses values a calculation cannot use.

Python's ``json`` accepts ``NaN`` and ``Infinity`` and turns ``1e999`` into
infinity. A comparison against such a value is false whichever way it is
written, so a limit check silently passes (A-60). Every file this tool reads
as JSON goes through ``loads``.
"""

from __future__ import annotations

import json
import math
from typing import Any


def _constant(name: str) -> Any:
    raise ValueError(f"{name} is not a usable number")


def _float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is not a finite number")
    return value


def loads(text: str) -> Any:
    """``json.loads`` that raises ``ValueError`` on NaN, Infinity or a number too large to be finite."""
    return json.loads(text, parse_constant=_constant, parse_float=_float)
