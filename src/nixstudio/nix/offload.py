"""Move CPU-bound work off the event loop: through the task pool's thread lane when there is
one (so it is counted and stopped with the application), else on a plain worker thread."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from arche.pool.errors import PoolClosedError, PoolFullError

if TYPE_CHECKING:  # only used in an annotation: not a dependency of this module
    from arche.pool.protocols import PoolProtocol


async def offload(
    pool: PoolProtocol | None,
    name: str,
    fn: Callable[..., Any],
    /,
    *args: Any,
    on_busy: Callable[[], Exception],
    **kwargs: Any,
) -> Any:
    """``fn(*args, **kwargs)`` on a worker thread. ``on_busy()`` builds the error raised when
    the pool has no room."""
    if pool is not None and not pool.closed:
        try:
            view = pool.with_options(name=name, timeout=0, retries=0)
            return await view.run(fn, *args, **kwargs)
        except PoolFullError as exc:
            raise on_busy() from exc
        except PoolClosedError:
            pass  # shutting down: finish the work the plain way
    call = functools.partial(fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(None, call)
