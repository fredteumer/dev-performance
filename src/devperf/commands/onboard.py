"""🌱 `devperf onboard`: a root command (no drawer). The steps live in `devperf.onboard`."""

from enum import StrEnum
from typing import Annotated

import typer

from devperf import onboard as wizard
from devperf.ui import console

StepName = StrEnum("StepName", {key: key for key in wizard.KEYS})


def onboard(
    status: Annotated[
        bool, typer.Option("--status", help="Print each step's status and exit; asks nothing.")
    ] = False,
    step: Annotated[
        StepName | None, typer.Option("--step", help="Run just this step, done or not.")
    ] = None,
) -> None:
    """🌱 Guided setup, step by step (tools to calendars); rerun to resume where you left off."""
    if status or not wizard.interactive():
        wizard.checklist(commands=not status)
        if not status:
            console.print(
                "💡 no terminal to ask in: run devperf onboard in one, or the commands above"
            )
        return
    try:
        wizard.run(wizard.IO(), only=step.value if step else None)
    except (KeyboardInterrupt, EOFError):
        console.print("\n🛑 stopped: what was saved stays; devperf onboard picks up from there")
        raise typer.Exit(code=130) from None
