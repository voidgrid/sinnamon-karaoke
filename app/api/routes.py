import asyncio
import json
import os
import shutil
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.config import settings
from app.core.jobs import job_manager
from app.core.lyrics_fetch import fetch_lyrics_text
from app.core.lyrics_providers import search_lyrics
from app.core.ass_timing import parse_ass_lines, parse_line_words, parse_timing
from app.core.pipeline import (
    JOB_META_FILENAME,
    edit_line_timing,
    edit_lines_timing,
    edit_word_timing,
    realign_job,
    regenerate_job,
    reprocess_job,
    run_pipeline,
)

router = APIRouter(prefix="/api")


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/jobs/current")
def get_current_job():
    """Whichever job is queued or running, if any - explicit
    user request, 2026-08-15: a visible "busy" state so a second song can't
    get submitted while one is still processing (this app only has one
    worker - see app/core/jobs.py - so a second submission would just queue
    silently and confuse the single shared status/download UI, not run
    concurrently). Also lets the frontend resume watching an in-progress job
    after a page reload, since the job itself keeps running server-side.
    """
    job = job_manager.get_active_job()
    return {"job_id": job.id if job else None}


class LyricsFetchRequest(BaseModel):
    url: str


@router.post("/lyrics/fetch-url")
async def fetch_lyrics(request: LyricsFetchRequest):
    """Rough-draft lyrics text from a URL, for the frontend to drop into the
    editable textarea - not run through the pipeline directly. See
    app/core/lyrics_fetch.py for why this stays a manual-edit starting point.
    """
    try:
        text = await fetch_lyrics_text(request.url)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not fetch that URL: {e}")
    if not text.strip():
        raise HTTPException(status_code=400, detail="No text content found at that URL")
    return {"lyrics_text": text}


class LyricsSearchRequest(BaseModel):
    artist: str
    title: str


@router.post("/lyrics/search")
def search_lyrics_route(request: LyricsSearchRequest):
    """Searches karaoke-gen's bundled lyrics providers (Genius/LRCLib/
    Musixmatch, whichever are configured/free) by artist+title. Plain `def`,
    not `async def` - these providers use blocking `requests` calls, and a
    sync route lets FastAPI run it in its threadpool instead of blocking the
    event loop.
    """
    try:
        text, source = search_lyrics(request.artist, request.title, settings)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"lyrics_text": text, "source": source}


def _save_upload_if_present(upload: Optional[UploadFile], dest_dir: str) -> Optional[str]:
    """Saves an optional multipart file upload, or returns None if it wasn't
    actually provided. An unselected <input type="file"> still shows up in
    multipart form data as an UploadFile with an empty filename, not as
    absent - checking .filename (not just truthiness) is what makes these
    fields genuinely optional.

    The client-supplied filename is reduced to its last path component
    before use: it is attacker-controlled, and a name like "../x" joined
    onto dest_dir as-is writes outside it. Backslashes count as separators
    too, since a Windows client may send a full path. A name with nothing
    usable left ("..", "dir/") is saved as "upload" rather than rejected:
    callers have already created the job by the time this runs, and an
    exception here would leave it queued forever, blocking every later job.
    """
    if upload is None or not upload.filename:
        return None
    filename = os.path.basename(upload.filename.replace("\\", "/"))
    if filename in ("", ".", ".."):
        filename = "upload"
    os.makedirs(dest_dir, exist_ok=True)
    dest_path = os.path.join(dest_dir, filename)
    with open(dest_path, "wb") as f:
        shutil.copyfileobj(upload.file, f)
    return dest_path


@router.post("/jobs")
async def create_job(
    audio: Optional[UploadFile] = File(None),
    youtube_url: Optional[str] = Form(None),
    artist: str = Form(...),
    title: str = Form(...),
    lyrics_text: str = Form(...),
    output_format: str = Form(...),  # "mp4", "cdg", or "both"
    # Optional custom images (explicit user request, 2026-08-15) - override
    # the shared default_styles.json's title/lyrics-background/end images
    # for just this job. karaoke-gen already supports all three natively
    # (see app/core/pipeline.py) - these just get uploaded and threaded
    # through per job instead of being a fixed global setting.
    start_image: Optional[UploadFile] = File(None),
    lyrics_background_image: Optional[UploadFile] = File(None),
    end_image: Optional[UploadFile] = File(None),
    # Silence before and after the song, as the length of the title and end
    # screens, and which size of video to make (4K or 720p, not both).
    intro_seconds: float = Form(3),
    end_seconds: float = Form(3),
    output_resolution: str = Form("4k"),
):
    if output_format not in ("mp4", "cdg", "both"):
        raise HTTPException(status_code=400, detail="output_format must be 'mp4', 'cdg', or 'both'")
    if output_resolution not in ("4k", "720p", "both"):
        raise HTTPException(status_code=400, detail="output_resolution must be '4k', '720p' or 'both'")
    if not (1 <= intro_seconds <= 60 and 1 <= end_seconds <= 60):
        raise HTTPException(status_code=400, detail="intro_seconds and end_seconds must be between 1 and 60")
    # Real guard, not just cosmetic - the UI also disables submission while a
    # job is active, but this is what actually prevents a second job from
    # silently queuing behind the first (single worker, see app/core/jobs.py)
    # if that's ever bypassed (a second tab, a stale page).
    if job_manager.get_active_job():
        raise HTTPException(status_code=409, detail="A job is already in progress - only one at a time")

    # An unselected <input type="file"> still shows up in multipart form data
    # as an UploadFile with an empty filename, not as absent - check filename,
    # not just truthiness, so "gave a YouTube URL and left the file input
    # untouched" isn't misread as "gave both".
    has_audio = audio is not None and audio.filename
    has_youtube_url = bool(youtube_url and youtube_url.strip())
    if has_audio and has_youtube_url:
        raise HTTPException(status_code=400, detail="Provide either an audio file or a YouTube URL, not both")
    if not has_audio and not has_youtube_url:
        raise HTTPException(status_code=400, detail="Provide either an audio file or a YouTube URL")

    job = job_manager.create()
    job_upload_dir = os.path.join(settings.upload_dir, job.id)

    audio_filepath = _save_upload_if_present(audio, job_upload_dir) if has_audio else None
    start_image_path = _save_upload_if_present(start_image, job_upload_dir)
    lyrics_background_image_path = _save_upload_if_present(lyrics_background_image, job_upload_dir)
    end_image_path = _save_upload_if_present(end_image, job_upload_dir)

    job_manager.submit(
        job.id,
        lambda: run_pipeline(
            job_id=job.id,
            settings=settings,
            job_manager=job_manager,
            audio_filepath=audio_filepath,
            youtube_url=youtube_url if has_youtube_url else None,
            artist=artist,
            title=title,
            lyrics_text=lyrics_text,
            output_format=output_format,
            start_image_path=start_image_path,
            lyrics_background_image_path=lyrics_background_image_path,
            end_image_path=end_image_path,
            intro_seconds=intro_seconds,
            end_seconds=end_seconds,
            output_resolution=output_resolution,
        ),
    )

    return {"job_id": job.id}


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = job_manager.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    return {
        "id": job.id,
        "status": job.status,
        "stage": job.stage,
        "error": job.error,
        "outputs": list(job.outputs.keys()),
    }


@router.get("/jobs/{job_id}/download/{kind}")
def download_job_output(job_id: str, kind: str):
    job = job_manager.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    filepath = job.outputs.get(kind)
    if not filepath or not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail=f"output '{kind}' not available")
    return FileResponse(filepath, filename=os.path.basename(filepath))


def _validate_job_name(name: str) -> None:
    """Guards the reprocess/delete endpoints against path traversal via the
    URL path param - `name` becomes a directory component
    (cache_dir/jobs/<name>, output_dir/<name>) without further checking, so
    something like "../../etc" needs to be rejected before it's used that
    way. Low-stakes on a personal LAN-only tool, but cheap to guard anyway.
    """
    if not name or os.path.basename(name) != name:
        raise HTTPException(status_code=400, detail="Invalid job name")


def _finished_files(name: str) -> list:
    """The videos and CDG zips in a job's output directory."""
    out_dir = os.path.join(settings.output_dir, name)
    if not os.path.isdir(out_dir):
        return []
    return sorted(f for f in os.listdir(out_dir) if f.lower().endswith((".mp4", ".zip")))


@router.get("/reprocess/{name}/files/{filename}")
def download_finished_file(name: str, filename: str):
    """A finished file by name. Unlike /jobs/{id}/download/{kind}, which
    forgets everything on a restart, this reads what is on disk.
    """
    _validate_job_name(name)
    if filename not in _finished_files(name):
        raise HTTPException(status_code=404, detail=f"No finished file '{filename}' for '{name}'")
    return FileResponse(os.path.join(settings.output_dir, name, filename), filename=filename)


@router.get("/reprocess")
def list_reprocessable_jobs():
    """Lists jobs that kept their cache directory (see app/core/pipeline.py
    - explicit user request, 2026-08-15, to keep interim files around for
    reprocessing instead of just discarding them after the original run).
    """
    jobs_root = os.path.join(settings.cache_dir, "jobs")
    if not os.path.isdir(jobs_root):
        return []

    results = []
    for name in sorted(os.listdir(jobs_root)):
        meta_path = os.path.join(jobs_root, name, JOB_META_FILENAME)
        if not os.path.isfile(meta_path):
            continue
        with open(meta_path) as f:
            meta = json.load(f)
        results.append(
            {
                "name": name,
                "artist": meta.get("artist"),
                "title": meta.get("title"),
                "output_format": meta.get("output_format"),
                "created_at": meta.get("created_at"),
                "reprocessed_at": meta.get("reprocessed_at"),
                "offset_seconds": meta.get("offset_seconds", 0),
                "realigned_at": meta.get("realigned_at"),
                "has_output": os.path.isdir(os.path.join(settings.output_dir, name)),
                "files": _finished_files(name),
            }
        )
    return results


@router.post("/reprocess/{name}")
async def reprocess(
    name: str,
    output_format: str = Form(...),  # "mp4", "cdg", or "both"
    # Same as /api/jobs - no lyrics_background_image here, see
    # reprocess_job()'s docstring for why that one isn't supported on
    # reprocess (it's baked into the cached lyrics-overlay video).
    start_image: Optional[UploadFile] = File(None),
    end_image: Optional[UploadFile] = File(None),
):
    _validate_job_name(name)
    if output_format not in ("mp4", "cdg", "both"):
        raise HTTPException(status_code=400, detail="output_format must be 'mp4', 'cdg', or 'both'")
    if job_manager.get_active_job():
        raise HTTPException(status_code=409, detail="A job is already in progress - only one at a time")

    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    if not os.path.isfile(os.path.join(cache_job_dir, JOB_META_FILENAME)):
        raise HTTPException(status_code=404, detail=f"No reprocessable job named '{name}'")

    job = job_manager.create()
    job_upload_dir = os.path.join(settings.upload_dir, job.id)
    start_image_path = _save_upload_if_present(start_image, job_upload_dir)
    end_image_path = _save_upload_if_present(end_image, job_upload_dir)

    job_manager.submit(
        job.id,
        lambda: reprocess_job(
            job_id=job.id,
            settings=settings,
            job_manager=job_manager,
            cache_job_name=name,
            output_format=output_format,
            start_image_path=start_image_path,
            end_image_path=end_image_path,
        ),
    )

    return {"job_id": job.id}


@router.post("/reprocess/{name}/realign")
def realign(name: str, offset_seconds: float = Form(...), output_format: str = Form(...)):
    """Shifts cached lyric timing and regenerates the lyrics video + final
    deliverables - explicit user request, 2026-08-15, for fixing cases where
    the lyrics start slightly before/after the vocals actually do. Doesn't
    touch transcription or separation. See realign_job()'s docstring for why
    offset_seconds is an absolute total, not a incremental nudge.
    """
    _validate_job_name(name)
    if output_format not in ("mp4", "cdg", "both"):
        raise HTTPException(status_code=400, detail="output_format must be 'mp4', 'cdg', or 'both'")
    if job_manager.get_active_job():
        raise HTTPException(status_code=409, detail="A job is already in progress - only one at a time")

    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    if not os.path.isfile(os.path.join(cache_job_dir, JOB_META_FILENAME)):
        raise HTTPException(status_code=404, detail=f"No realignable job named '{name}'")

    job = job_manager.create()
    job_manager.submit(
        job.id,
        lambda: realign_job(
            job_id=job.id,
            settings=settings,
            job_manager=job_manager,
            cache_job_name=name,
            offset_seconds=offset_seconds,
            output_format=output_format,
        ),
    )
    return {"job_id": job.id}


@router.get("/reprocess/{name}/lines")
def get_line_timings(name: str):
    """Per-line start/end/text from the cached working .ass file - backs
    the per-line waveform alignment editor's line list.
    """
    _validate_job_name(name)
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise HTTPException(status_code=404, detail=f"No job named '{name}'")
    with open(meta_path) as f:
        meta = json.load(f)
    ass_path = os.path.join(cache_job_dir, f"{meta['base_name']} (Karaoke).ass")
    if not os.path.isfile(ass_path):
        raise HTTPException(status_code=404, detail=f"No cached lyric timing for '{name}'")
    return parse_ass_lines(ass_path)


_AUDIO_TRACKS = {
    "mix": lambda meta: meta.get("audio_filepath"),
    "vocals": lambda meta: (meta.get("stem_audio") or {}).get("audio_vocals_only"),
    "lead": lambda meta: (meta.get("stem_audio") or {}).get("audio_lead_vocals_only"),
    "backing": lambda meta: (meta.get("stem_audio") or {}).get("audio_backing_vocals_only"),
    "instrumental": lambda meta: meta.get("clean_instrumental"),
}


def _read_meta(name: str) -> dict:
    _validate_job_name(name)
    meta_path = os.path.join(settings.cache_dir, "jobs", name, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise HTTPException(status_code=404, detail=f"No job named '{name}'")
    with open(meta_path) as f:
        return json.load(f)


@router.get("/reprocess/{name}/audio")
def get_job_audio(name: str, track: str = "mix"):
    """Serves one cached track (the full song by default, or a separated
    stem) for the timing editor to play and draw. FileResponse supports HTTP
    Range requests natively, which the browser needs to seek.
    """
    meta = _read_meta(name)
    if track not in _AUDIO_TRACKS:
        raise HTTPException(status_code=400, detail=f"track must be one of {sorted(_AUDIO_TRACKS)}")
    audio_filepath = _AUDIO_TRACKS[track](meta)
    if not audio_filepath or not os.path.isfile(audio_filepath):
        raise HTTPException(status_code=404, detail=f"No cached '{track}' audio for '{name}'")
    return FileResponse(audio_filepath)


@router.get("/reprocess/{name}/timing")
def get_timing(name: str):
    """Everything the timing editor needs: the sung lines with their words,
    and which audio tracks exist.
    """
    meta = _read_meta(name)
    ass_path = os.path.join(settings.cache_dir, "jobs", name, f"{meta['base_name']} (Karaoke).ass")
    if not os.path.isfile(ass_path):
        raise HTTPException(status_code=404, detail=f"No cached lyric timing for '{name}'")
    tracks = [key for key, pick in _AUDIO_TRACKS.items() if (p := pick(meta)) and os.path.isfile(p)]
    return {"tracks": tracks, "lines": parse_timing(ass_path)}


class WordEdit(BaseModel):
    start: float
    end: float


class LineEdit(BaseModel):
    index: int
    start: float
    end: float
    words: list[WordEdit]


class TimingEdits(BaseModel):
    lines: list[LineEdit]


@router.post("/reprocess/{name}/timing")
def save_timing(name: str, edits: TimingEdits):
    """Saves the editor's changed lines (Start, End and word boundaries
    together). Fast and synchronous; POST .../regenerate renders from them.
    """
    _read_meta(name)
    try:
        edit_lines_timing(cache_job_name=name, settings=settings, edits=[e.model_dump() for e in edits.lines])
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"saved": len(edits.lines)}


class LineTimingEdit(BaseModel):
    start: float
    end: float


@router.post("/reprocess/{name}/lines/{index}")
def save_line_timing(name: str, index: int, edit: LineTimingEdit):
    """Saves one line's dragged start/end from the waveform editor. Fast/
    synchronous - not a background job. Edits accumulate in the cached .ass
    file; POST .../regenerate actually re-renders video/CDG from them.
    """
    _validate_job_name(name)
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    if not os.path.isfile(os.path.join(cache_job_dir, JOB_META_FILENAME)):
        raise HTTPException(status_code=404, detail=f"No job named '{name}'")
    try:
        edit_line_timing(
            cache_job_name=name, settings=settings, line_index=index, new_start=edit.start, new_end=edit.end
        )
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"saved": True}


@router.get("/reprocess/{name}/lines/{index}/words")
def get_word_timings(name: str, index: int):
    """Per-word start/end/text within one line - backs the word-level
    sub-editor (fixes trailing words stretched past when the vocals stop,
    which per-line rescale alone can't fix).
    """
    _validate_job_name(name)
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise HTTPException(status_code=404, detail=f"No job named '{name}'")
    with open(meta_path) as f:
        meta = json.load(f)
    ass_path = os.path.join(cache_job_dir, f"{meta['base_name']} (Karaoke).ass")
    if not os.path.isfile(ass_path):
        raise HTTPException(status_code=404, detail=f"No cached lyric timing for '{name}'")
    try:
        return parse_line_words(ass_path, index)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


class WordTimingEdit(BaseModel):
    boundaries: list[float]


@router.post("/reprocess/{name}/lines/{index}/words")
def save_word_timing(name: str, index: int, edit: WordTimingEdit):
    """Saves explicit per-word boundaries for one line. Fast/synchronous -
    not a background job. Like line edits, accumulates in the cached .ass
    file; POST .../regenerate actually re-renders video/CDG from them.
    """
    _validate_job_name(name)
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    if not os.path.isfile(os.path.join(cache_job_dir, JOB_META_FILENAME)):
        raise HTTPException(status_code=404, detail=f"No job named '{name}'")
    try:
        edit_word_timing(cache_job_name=name, settings=settings, line_index=index, boundaries=edit.boundaries)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"saved": True}


@router.post("/reprocess/{name}/regenerate")
def regenerate(name: str, output_format: str = Form(...)):
    """Re-renders video/CDG from the current working .ass file - the step
    that actually applies whatever per-line edits were saved via
    POST .../lines/{index}.
    """
    _validate_job_name(name)
    if output_format not in ("mp4", "cdg", "both"):
        raise HTTPException(status_code=400, detail="output_format must be 'mp4', 'cdg', or 'both'")
    if job_manager.get_active_job():
        raise HTTPException(status_code=409, detail="A job is already in progress - only one at a time")

    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    if not os.path.isfile(os.path.join(cache_job_dir, JOB_META_FILENAME)):
        raise HTTPException(status_code=404, detail=f"No regenerable job named '{name}'")

    job = job_manager.create()
    job_manager.submit(
        job.id,
        lambda: regenerate_job(
            job_id=job.id,
            settings=settings,
            job_manager=job_manager,
            cache_job_name=name,
            output_format=output_format,
        ),
    )
    return {"job_id": job.id}


@router.delete("/reprocess/{name}")
def delete_reprocessable_job(name: str):
    """Deletes both the cache working directory and the output directory
    for a job, by name. "when I am certain" (explicit user request) is
    enforced client-side (a confirm dialog) - this endpoint itself just
    does it, no server-side undo.
    """
    _validate_job_name(name)
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", name)
    output_job_dir = os.path.join(settings.output_dir, name)
    if not os.path.isdir(cache_job_dir) and not os.path.isdir(output_job_dir):
        raise HTTPException(status_code=404, detail=f"No job named '{name}'")
    shutil.rmtree(cache_job_dir, ignore_errors=True)
    shutil.rmtree(output_job_dir, ignore_errors=True)
    return {"deleted": name}


@router.websocket("/jobs/{job_id}/ws")
async def job_progress_ws(websocket: WebSocket, job_id: str):
    """Streams job status/stage every second until the job finishes.

    Polls JobManager's in-memory state rather than hooking real progress
    callbacks from karaoke_gen's pipeline - it doesn't expose any yet. Good
    enough for a scaffold; revisit if per-stage progress within a long step
    (e.g. video rendering) turns out to matter.
    """
    await websocket.accept()
    job = job_manager.get(job_id)
    if not job:
        await websocket.close(code=4004)
        return

    try:
        while True:
            job = job_manager.get(job_id)
            await websocket.send_json(
                {
                    "status": job.status,
                    "stage": job.stage,
                    "error": job.error,
                    "outputs": list(job.outputs.keys()),
                }
            )
            if job.status in ("completed", "failed"):
                break
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass
