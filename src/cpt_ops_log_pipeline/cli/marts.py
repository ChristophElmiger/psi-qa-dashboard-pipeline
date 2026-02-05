# src/cpt_ops_log_pipeline/cli/marts.py
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import click

# Prefer centralized path defaults; fall back to literals if unavailable
try:
    from cpt_shared import GOLD as DEFAULT_GOLD
    from cpt_shared import GOLD_MARTS as DEFAULT_GOLD_MARTS
    from cpt_shared import SILVER as DEFAULT_SILVER
except Exception:
    DEFAULT_SILVER = Path("data/silver")
    DEFAULT_GOLD = Path("data/gold")
    DEFAULT_GOLD_MARTS = Path("data/gold/marts")

# Import mart entrypoints
try:
    from cpt_ops_log_pipeline.gold.marts.btvs_ama_mart import main as build_btvs_ama  # type: ignore[assignment]
except Exception:
    build_btvs_ama = None

try:
    from cpt_ops_log_pipeline.gold.marts.dmad_fma_pairs_mart import main as build_fma_pairs  # type: ignore[assignment]
except Exception:
    build_fma_pairs = None

try:
    from cpt_ops_log_pipeline.gold.marts.position_residuals_mart import (
        main as build_pos_res,  # type: ignore[assignment]
    )
except Exception:
    build_pos_res = None

try:
    from cpt_ops_log_pipeline.gold.marts.build_btvs_viz_marts import main as build_btvs_viz  # type: ignore[assignment]
except Exception:
    build_btvs_viz = None

try:
    from cpt_ops_log_pipeline.gold.marts.user_stats_daily_angle_long_mart import (
        main as build_user_stats_daily_angle_long,  # type: ignore[assignment]
    )
except Exception:
    build_user_stats_daily_angle_long = None

try:
    from cpt_ops_log_pipeline.gold.marts.btvs_lr_pairs_mart import (
        main as build_btvs_lr_pairs,  # type: ignore[assignment]
    )
except Exception:
    build_btvs_lr_pairs = None

"""
CLI command for building all Gold marts.

"Marts" are dashboard-optimized datasets built from Silver (and sometimes Gold base
datasets). This CLI serves as a thin orchestrator that runs all mart builders in a
defined order.

Key behaviors
-------------
- Aggregates multiple independent mart builders under one command.
- Supports mart builders implemented either as:
  1) a Click command, or
  2) a plain Python function
- For Click commands, only supported options are forwarded (prevents failures when
  different marts accept different flags).
- For plain functions, parameters are forwarded only if present in the signature.

This keeps the orchestration stable even as individual mart builders evolve.
"""


def _is_click_command(obj: Any) -> bool:
    """Return True if the object looks like a Click command."""
    return isinstance(obj, click.core.BaseCommand)


def _filter_kwargs_for_click(cmd: click.core.BaseCommand, params: dict) -> dict:
    """Filter kwargs to only those accepted by a Click command.

    Some marts expose different CLI options. When orchestrating via `ctx.invoke`,
    passing unknown options would raise an error. This helper inspects the Click
    command parameters and forwards only supported keys.

    Parameters
    ----------
    cmd:
        Click command object.
    params:
        Candidate parameter dict.

    Returns
    -------
    dict
        Subset of params that are accepted by `cmd`.
    """
    allowed = {p.name for p in getattr(cmd, "params", []) if getattr(p, "name", None)}
    return {k: v for k, v in params.items() if k in allowed}


def _invoke(ctx: click.Context, fn: Any, params: dict) -> None:
    """Invoke a mart builder whether it's a Click command or a plain function.

    Invocation strategy:
    - Click command: `ctx.invoke(cmd, **filtered_params)`
    - Plain function: filter kwargs to function signature and call directly

    Parameters
    ----------
    ctx:
        Click context used for invoking Click subcommands.
    fn:
        Mart builder entrypoint (Click command or callable).
    params:
        Candidate parameter dict to forward.
    """
    if fn is None:
        return

    if _is_click_command(fn):
        filtered = _filter_kwargs_for_click(fn, params)
        ctx.invoke(fn, **filtered)  # type: ignore[misc]
        return

    sig = inspect.signature(fn)
    bound = {k: v for k, v in params.items() if k in sig.parameters}
    fn(**bound)  # type: ignore[misc]


@click.command(help="Build all gold marts from Silver.")
@click.option(
    "--silver",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_SILVER,
    show_default=True,
)
@click.option(
    "--gold",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_GOLD,
    show_default=True,
    help="Source GOLD directory (e.g., contains user_stats.parquet).",
)
@click.option(
    "--out",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_GOLD_MARTS,
    show_default=True,
)
@click.option(
    "--since-days",
    type=int,
    default=None,
    help="Limit input window based on timestamp/day.",
)
@click.option(
    "--threads",
    type=int,
    default=1,
    show_default=True,
    help="Worker threads (used by mart SQL engines).",
)
@click.option("--verbose", is_flag=True)
@click.pass_context
def main(
    ctx: click.Context,
    silver: Path,
    gold: Path,
    out: Path,
    since_days: int | None,
    threads: int,
    verbose: bool,
) -> None:
    """Build all configured marts.

    Parameters
    ----------
    silver:
        Silver layer root directory (primary inputs).
    gold:
        Gold layer root directory (some marts depend on base Gold outputs).
    out:
        Output directory for mart Parquet files.
    since_days:
        Optional lookback window for incremental builds (forwarded where supported).
    threads:
        Optional worker thread count (forwarded where supported).
    verbose:
        If True, marts may emit additional progress output.
    """
    out.mkdir(parents=True, exist_ok=True)

    # Order matters if marts depend on each other; list them explicitly
    marts: list[Any] = [
        build_btvs_ama,
        build_fma_pairs,
        build_pos_res,
        build_btvs_viz,
        build_user_stats_daily_angle_long,
        build_btvs_lr_pairs,
    ]

    params = dict(
        silver=silver,
        gold=gold,  # IMPORTANT: pass source GOLD dir
        out=out,
        since_days=since_days,
        threads=threads,
        verbose=verbose,
    )

    for fn in marts:
        if fn is None:
            continue
        _invoke(ctx, fn, params)


if __name__ == "__main__":
    main()
