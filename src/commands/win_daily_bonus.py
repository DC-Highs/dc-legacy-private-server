import logging

from src.commands.base import CommandContext, command
from src.commands.validation import reject
from src.enums import Command, Resource

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 86400
REWARD_KEYS = {"g": Resource.GOLD, "c": Resource.CASH, "f": Resource.FOOD}


@command(Command.WIN_DAILY_BONUS)
def handle(ctx: CommandContext) -> None:
    """Android client: the daily login bonus. The reward is the day of the streak in `DAILY_BONUS`, once a day."""
    table = ctx.game_config.get("globals", {}).get("DAILY_BONUS", {}).get("value", [])
    if not table:
        reject("the config has no DAILY_BONUS")

    today = ctx.server_ts // SECONDS_PER_DAY
    last_day = ctx.private_state.get("dailyBonusDay", -1)
    if last_day == today:
        reject("the daily bonus was already collected today")

    # The streak goes on only if the previous collection was yesterday.
    streak = ctx.private_state.get("dailyBonusStreak", 0) if last_day == today - 1 else 0
    reward = table[streak % len(table)]
    for key, amount in reward.items():
        if key in REWARD_KEYS:
            ctx.info[REWARD_KEYS[key]] += int(amount)

    ctx.private_state["dailyBonusDay"] = today
    ctx.private_state["dailyBonusStreak"] = streak + 1
    logger.info("Daily bonus of day %s paid: %s", streak + 1, reward)
