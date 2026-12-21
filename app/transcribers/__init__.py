import importlib.util
import logging
import os
from typing import Dict, Optional

from app.config import Settings

logger = logging.getLogger(__name__)


def intel_gpu_available() -> bool:
    """True when PyTorch can reach an Intel GPU (its "xpu" device)."""
    try:
        import torch

        return hasattr(torch, "xpu") and torch.xpu.is_available()
    except Exception:
        return False


def _pick_engine(settings: Settings) -> Optional[str]:
    """"auto" means: OpenAI whisper on PyTorch when an Intel GPU is present
    (faster-whisper's engine supports only CPU and CUDA), faster-whisper
    otherwise. None means karaoke-gen's own local Whisper.
    """
    choice = settings.whisper_engine
    if choice == "karaoke-gen":
        return None
    if choice == "auto":
        choice = "torch-whisper" if intel_gpu_available() else "faster-whisper"
    if choice == "faster-whisper" and importlib.util.find_spec("faster_whisper") is None:
        logger.warning("faster-whisper is not installed; falling back to karaoke-gen's local Whisper")
        return None
    if choice not in ("faster-whisper", "torch-whisper"):
        raise ValueError(f"WHISPER_ENGINE must be auto, faster-whisper, torch-whisper or karaoke-gen, not {choice!r}")
    return choice


def build_transcribers(
    settings: Settings, lyrics_text: str, audio_override: Optional[str] = None, align_audio: Optional[str] = None
) -> Optional[Dict[str, dict]]:
    """Picks the transcription engine for one job (see _pick_engine).

    Returning None makes LyricsTranscriber fall back to karaoke-gen's own
    local Whisper.

    audio_override is the file Whisper should listen to when that is not the
    track the video is rendered against (an isolated vocal stem). align_audio
    is the stem the pasted lyrics are aligned to (all vocals, lead and backing).

    Whatever this returns must match LyricsTranscriber's internal shape,
    {"name": {"instance": BaseTranscriber(...), "priority": int}}, not bare
    BaseTranscriber instances, despite the constructor's type hint.
    """
    engine = _pick_engine(settings)
    if engine is None:
        return None

    from app.transcribers.whisper_subprocess import SubprocessWhisperTranscriber

    # The lyrics prompt is only used on an isolated vocal stem. On the full
    # mix of a real song (2026-11-12) the prompted model stopped listening and
    # copied the prompt: its transcript carried a typo that exists only in the
    # pasted text, and it "heard" a line a second time, 47 seconds after it was
    # sung. The lines then came out in the wrong order and most were dropped
    # from the video. On the lead vocal of the same song the prompt behaved:
    # same words heard in the same places, spelled the way the lyrics spell
    # them, and more of them matched.
    use_prompt = settings.whisper_prompt == "lyrics" and audio_override is not None
    # Aligning the pasted lyrics to the vocals (ctc_worker.py) beats
    # transcribing and matching. Only on an isolated stem and with lyrics;
    # otherwise, or if it fails, the engine above runs.
    align = (
        settings.whisper_align == "on"
        and align_audio is not None
        and bool(lyrics_text.strip())
        and importlib.util.find_spec("torchaudio") is not None
    )

    transcriber = SubprocessWhisperTranscriber(
        cache_dir=settings.cache_dir,
        model_size=settings.whisper_model_size,
        device=os.getenv("WHISPER_DEVICE"),
        lyrics_text=lyrics_text if use_prompt else "",
        cuda_libs_dir=settings.faster_whisper_cuda_libs,
        audio_override=audio_override,
        logger=logging.getLogger("sinnamon_karaoke.transcription"),
        engine=engine,
        align_text=lyrics_text if align else "",
        align_audio=align_audio if align else None,
    )
    return {engine.replace("-", "_"): {"instance": transcriber, "priority": 1}}
