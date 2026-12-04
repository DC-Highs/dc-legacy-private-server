from src.commands.base import CommandContext, command
from src.enums import Command


@command(Command.SET_LOGIN_REWARDED)
def handle(ctx: CommandContext) -> None:
    """Android client: remembers that the Facebook login reward was shown (it pays nothing by itself)."""
    ctx.private_state["mobileFbLoginRewarded"] = True
