import asyncio
import os

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.core.review_proxy import review_proxy

app = FastAPI(title="sinnamon-karaoke")
app.include_router(router)

static_dir = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/")
async def index():
    return FileResponse(os.path.join(static_dir, "index.html"))


# The review UI's Next.js static export is built with no basePath - its HTML
# hardcodes root-absolute asset paths ("/_next/static/..."), confirmed by
# checking karaoke_gen/nextjs_frontend directly (no basePath config exists to
# change this at serve time). Mounting review_proxy under a path prefix like
# "/review" 404s every asset and breaks the page - confirmed by actually
# loading it in a browser, not just curling the API. So it runs as a genuinely
# separate server on its own port instead, rooted at "/" like the asset paths
# expect - closer to what LyricsTranscriber._run_review()'s own .start() did
# (bind a dedicated server), just without its webbrowser.open()/single-job
# assumptions. Started as a background task on our own event loop rather than
# a second process, so review_proxy.set_current() (called from the job's
# worker thread) still works exactly as before.
REVIEW_PORT = int(os.getenv("REVIEW_PORT", "8001"))


@app.on_event("startup")
async def _start_review_server():
    config = uvicorn.Config(review_proxy, host="0.0.0.0", port=REVIEW_PORT, log_level="warning")
    server = uvicorn.Server(config)
    asyncio.create_task(server.serve())
