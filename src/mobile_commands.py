"""Translates the commands of the Android client into the ones the command handlers understand.

The Android client sends the same actions as the Flash one, but ``number`` is a string, a few commands carry
other names and a few take their arguments in another order (``libdc.so``'s ``Command*`` constructors).
The Android ``buy`` has no unique id: the client lets the server pick it.
"""
import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

RENAMED = {
    "breed_dragon_2": "breed_dragon",
    "finish_breeding_2": "finish_breeding2",
    "end_attack": "end_attack_f",
}

# The Android client's `hatch_egg` is [egg uid, ?, habitat iso, name], same as Flash: nothing to reorder.


def _next_iso_id(save: Dict[str, Any]) -> int:
    used = [int(key) for key in save["map"]["items"] if str(key).isdigit()]
    return max(used, default=0) + 1


def _int_or_none(value: Any):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def translate_commands(commands: Any, save: Dict[str, Any], config: Dict[str, Any]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    if not isinstance(commands, list):
        return result
    pending_iso = _next_iso_id(save)

    for raw in commands:
        if not isinstance(raw, dict):
            result.append({})
            continue
        cmd = RENAMED.get(raw.get("cmd"), raw.get("cmd"))
        args = raw.get("args")
        args = list(args) if isinstance(args, list) else []

        if cmd == "buy" and len(args) >= 3:
            # [item id, x, y, extra] -> [iso id, item id, x, y, parent, frame, flag]
            args = [str(pending_iso), args[0], args[1], args[2], 0, 0, 0]
            pending_iso += 1
        elif cmd == "sell" and args:
            args = [args[0], "MOBILE"]

        result.append({"cmd": cmd, "number": _int_or_none(raw.get("number")), "args": args})
    return result
