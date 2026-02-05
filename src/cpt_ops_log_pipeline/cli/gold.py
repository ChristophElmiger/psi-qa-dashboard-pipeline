# src/cpt_ops_log_pipeline/cli/gold.py
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import click

# Prefer centralized path defaults; fall back to literals if unavailable
try:
    from cpt_shared import GOLD as DEFAULT_GOLD
    from cpt_shared import SILVER as DEFAULT_SILVER
except Exception:
    DEFAULT_SILVER = Path("data/silver")
    DEFAULT_GOLD = Path("data/gold")

# Import build entrypoints (Click command "main" or plain function)
# Example: user_stats_build (your earlier "not final mart" build) belongs here.
try:
    from cpt_ops_log_pipeline.gold.builds.user_stats_build import main as build_user_stats  # type: ignore[assignment]
except Exception:
    build_user_stats = None

"""
CLI command for building Gold datasets (non-mart outputs).

In this project, "Gold" is the curated data layer built from Silver. This CLI runs
Gold builds that produce datasets used later by marts and/or the dashboard.

Key behaviors
-------------
- Aggregates multiple independent "builds" into a single command.
- Supports builds implemented either as:
  1) a Click command, or
  2) a plain Python function
- For plain functions, parameters are forwarded only if the function accepts them.

This makes it easy to add or remove Gold builds without reworking the CLI contract.
"""


def _is_click_command(obj: Any) -> bool:
    """Return True if the object looks like a Click command."""
    return isinstance(obj, click.core.BaseCommand)


def _invoke(ctx: click.Context, fn: Any, params: dict) -> None:
    """Invoke a build entrypoint that may be Click-based or a plain function.

    Parameters
    ----------
    ctx:
        Click context used for invoking Click subcommands.
    fn:
        Build entrypoint. May be a Click command or a callable.
    params:
        Parameters to forward. For plain callables, only parameters present in the
        function signature are forwarded.

    Notes
    -----
    This helper allows the CLI to stay stable even when individual builds have
    slightly different signatures.
    """
    if fn is None:
        return

    if _is_click_command(fn):
        ctx.invoke(fn, **params)  # type: ignore[misc]
        return

    sig = inspect.signature(fn)
    bound = {k: v for k, v in params.items() if k in sig.parameters}
    fn(**bound)  # type: ignore[misc]


@click.command(help="Build GOLD datasets (non-mart builds). Runs before marts.")
@click.option(
    "--silver",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_SILVER,
    show_default=True,
)
@click.option(
    "--gold",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_GOLD,
    show_default=True,
)
@click.option(
    "--since-days",
    type=int,
    default=None,
    help="Limit input window based on timestamp (forwarded to builds if supported).",
)
@click.option(
    "--threads",
    type=int,
    default=1,
    show_default=True,
    help="Worker threads (used by DuckDB builds if supported).",
)
@click.option("--verbose", is_flag=True)
@click.pass_context
def main(
    ctx: click.Context,
    silver: Path,
    gold: Path,
    since_days: int | None,
    threads: int,
    verbose: bool,
) -> None:
    """Build all configured Gold datasets.

    Parameters
    ----------
    silver:
        Silver layer root directory (inputs).
    gold:
        Gold layer root directory (outputs).
    since_days:
        Optional lookback window forwarded to builds that support incremental rebuilds.
    threads:
        Optional worker thread count forwarded to builds that support it.
    verbose:
        If True, builds may emit additional progress output.
    """
    gold.mkdir(parents=True, exist_ok=True)

    builds: list[Any] = [
        build_user_stats,
    ]

    for fn in builds:
        if fn is None:
            continue
        _invoke(
            ctx,
            fn,
            dict(
                silver=silver,
                gold=gold,
                since_days=since_days,
                threads=threads,
                verbose=verbose,
            ),
        )


if __name__ == "__main__":
    main()
