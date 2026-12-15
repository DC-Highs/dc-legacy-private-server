import logging
import time

from src.commands.base import CommandContext, command
from src.commands.validation import reject
from src.enums import Command, GroupType, Resource
from src.game.items import get_item_config

logger = logging.getLogger(__name__)

DEFAULT_COLLECT_MINUTES = [0.5, 5, 30, 120, 360, 720, 1440, 2160, 2880]


def _speed_obstacle(ctx: CommandContext, unique_id: str, item_data: list, item_cfg: dict) -> None:
    started = int(item_data[3] or 0)
    if not started:
        reject(f"obstacle {unique_id} is not being cleared")

    now = int(time.time())
    duration = int(item_cfg.get("build_time", 0))
    remaining = duration - (now - started)
    if remaining <= 0:
        reject(f"obstacle {unique_id} is already cleared")

    # The price the Android client shows: one gem, plus one per full hour left.
    gems_cost = remaining // 3600 + 1
    ctx.pay(cash=gems_cost)
    item_data[3] = now - duration
    logger.info("Sped up obstacle %s: cost %s gems, skipped %ss", unique_id, gems_cost, remaining)


@command(Command.SPEED_COLLECT)
def handle(ctx: CommandContext) -> None:
    unique_id = ctx.iso_arg(0)
    # args[1] (speed type) is sent by the client but not needed.

    item_data = ctx.map_item(unique_id)
    item_cfg = get_item_config(ctx.game_config, item_data[0]) or {}
    if item_cfg.get("group_type") == GroupType.OBSTACLE:
        _speed_obstacle(ctx, unique_id, item_data, item_cfg)
        return

    props = item_data[6] if len(item_data) > 6 and isinstance(item_data[6], dict) else {}

    if "cp" not in props:
        reject(f"object {unique_id} has no active crop ('cp')")

    crop_id = int(props["cp"])

    globals_config = ctx.game_config.get("globals", {})
    collect_minutes = globals_config.get("COLLECT_MINUTES", {}).get("value", DEFAULT_COLLECT_MINUTES)

    if not 1 <= crop_id <= len(collect_minutes):
        reject(f"crop {crop_id} does not exist")

    duration_seconds = int(collect_minutes[crop_id - 1] * 60)

    start_time = int(item_data[3])
    current_ts = int(time.time())

    time_remaining = max(0, duration_seconds - (current_ts - start_time))
    gems_cost = max(1, (time_remaining + 3599) // 3600)

    ctx.pay(cash=gems_cost)
    item_data[3] = current_ts - duration_seconds

    logger.info("Sped up farm %s: cost %s gems, skipped %ss", unique_id, gems_cost, time_remaining)
    logger.info("Remaining gems: %s", ctx.info[Resource.CASH])
