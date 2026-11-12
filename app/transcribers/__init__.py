import importlib.util
import logging
import os
from typing import Dict, Optional

from app.config import Settings

logger = logging.getLogger(__name__)


def build_transcribers(
    settings: Settings, lyrics_text: str, audio_override: Optional[str] = None
) -> Optional[Dict[str, dict]]:
    """Picks the transcription engine for one job.

    Default is faster-whisper with the pasted lyrics as its prompt (see
    app/transcribers/faster_whisper.py for the measurements behind that).
    Returning None makes LyricsTranscriber fall back to karaoke-gen's own
    local Whisper; that happens when WHISPER_ENGINE=karaoke-gen is set, or
    when faster-whisper is not installed in this image.

    audio_override is the file Whisper should listen to when that is not the
    track the video is rendered against (an isolated vocal stem).

    Whatever this returns must match LyricsTranscriber's internal shape,
    {"name": {"instance": BaseTranscriber(...), "priority": int}}, not bare
    BaseTranscriber instances, despite the constructor's type hint.

    Still not built: a transcriber around the SYCL whisper-cli binary that
    the Intel image compiles. Until then that image transcribes on CPU.
    """
    if settings.whisper_engine != "faster-whisper":
        return None
    if importlib.util.find_spec("faster_whisper") is None:
        logger.warning("faster-whisper is not installed; falling back to karaoke-gen's local Whisper")
        return None

    from app.transcribers.faster_whisper import FasterWhisperTranscriber

    # The lyrics prompt is only used on an isolated vocal stem. On the full
    # mix of a real song (2026-11-12) the prompted model stopped listening and
    # copied the prompt: its transcript carried a typo that exists only in the
    # pasted text, and it "heard" a line a second time, 47 seconds after it was
    # sung. The lines then came out in the wrong order and most were dropped
    # from the video. On the lead vocal of the same song the prompt behaved:
    # same words heard in the same places, spelled the way the lyrics spell
    # them, and more of them matched.
    use_prompt = settings.whisper_prompt == "lyrics" and audio_override is not None

    transcriber = FasterWhisperTranscriber(
        cache_dir=settings.cache_dir,
        model_size=settings.whisper_model_size,
        device=os.getenv("WHISPER_DEVICE"),
        lyrics_text=lyrics_text if use_prompt else "",
        cuda_libs_dir=settings.faster_whisper_cuda_libs,
        audio_override=audio_override,
        logger=logging.getLogger("sinnamon_karaoke.transcription"),
    )
    return {"faster_whisper": {"instance": transcriber, "priority": 1}}
