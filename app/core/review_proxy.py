from typing import Optional

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class ReviewAppProxy:
    """ASGI passthrough to whichever ReviewServer.app is currently active.

    JobManager runs one job at a time (max_workers=1, see app/core/jobs.py),
    so only one job can ever be awaiting review at once - a single mutable
    reference is enough. This deliberately avoids two real problems with
    dynamic per-job app.mount() calls: (1) Starlette's route list isn't safe
    to mutate from a worker thread while the event loop is concurrently
    routing in-flight requests, and (2) a catch-all "/" static-files mount
    registered before a later dynamic mount would shadow it forever (Mount("/")
    full-matches every path). Revisit this design if JobManager ever runs more
    than one job concurrently.
    """

    def __init__(self) -> None:
        self._current: Optional[ASGIApp] = None

    def set_current(self, asgi_app: Optional[ASGIApp]) -> None:
        self._current = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._current is None:
            response = JSONResponse({"detail": "No review in progress"}, status_code=404)
            await response(scope, receive, send)
            return
        await self._current(scope, receive, send)


review_proxy = ReviewAppProxy()
