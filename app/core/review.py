import time

from karaoke_gen.lyrics_transcriber.core.controller import LyricsTranscriber
from karaoke_gen.lyrics_transcriber.review.server import ReviewServer

from app.core.jobs import JobManager
from app.core.review_proxy import ReviewAppProxy


def build_review_hook(controller: LyricsTranscriber, job_manager: JobManager, job_id: str, proxy: ReviewAppProxy):
    """Builds a replacement for LyricsTranscriber._run_review().

    The real _run_review() (karaoke_gen/lyrics_transcriber/core/controller.py)
    builds a ReviewServer and calls its .start(), which binds its own uvicorn
    server on a hardcoded port and calls webbrowser.open() to launch a local
    browser tab - a local-desktop-CLI convenience, not something that works in
    this containerized, multi-job web app (confirmed by reading start()
    directly - see CLAUDE.md). This replacement builds the same ReviewServer
    but exposes its FastAPI app through our own app's /review mount (via the
    ReviewAppProxy) instead of binding a second server, and polls
    review_completed the same way .start() does - just without the browser/
    port assumptions.

    Deliberately does NOT offer instrumental selection: self.separated_audio_paths
    is always None here (our pipeline runs separation *after* transcription,
    not before/during - see app/core/pipeline.py), so
    controller._prepare_instrumental_options() would return nothing anyway.
    Instrumental choice is handled automatically and separately by
    app/core/separation.py. This review step is lyric/timing correction only.
    """

    def _review_hook() -> None:
        if not controller.results.transcription_corrected:
            controller.logger.warning("No transcription data available for review")
            return

        review_server = ReviewServer(
            correction_result=controller.results.transcription_corrected,
            output_config=controller.output_config,
            audio_filepath=controller.audio_filepath,
            logger=controller.logger,
        )

        proxy.set_current(review_server.app)
        job_manager.set_review_pending(job_id, True)
        try:
            while not review_server.review_completed:
                time.sleep(0.5)
        finally:
            proxy.set_current(None)
            job_manager.set_review_pending(job_id, False)

        controller.results.transcription_corrected = review_server.correction_result
        if review_server.instrumental_selection:
            controller.results.instrumental_selection = review_server.instrumental_selection

    return _review_hook
