from typing import Dict, Optional

from app.config import Settings


def build_transcribers(settings: Settings) -> Optional[Dict[str, dict]]:
    """Extension point for the custom SYCL whisper.cpp transcriber.

    This is Harbinger/Intel-only. Idoru's NVIDIA GPU needs none of this -
    karaoke-gen's own local whisper (whisper-timestamped/torch) already
    supports device="cuda" natively (confirmed by reading
    transcribers/local_whisper.py directly), so on Idoru this stays None and
    WHISPER_DEVICE=cuda (set in the idoru compose env, see
    Dockerfile.idoru/CLAUDE.md) is all that's required.

    Returning None makes LyricsTranscriber fall back to its own default
    local whisper, on whatever device WHISPER_DEVICE selects (cpu/cuda/mps,
    auto-detected if unset).

    Not yet implemented for Harbinger: subclass
    karaoke_gen.lyrics_transcriber.transcribers.base_transcriber.BaseTranscriber,
    implement _perform_transcription()/_convert_result_format() calling out to
    the whisper-cli binary built in whisper-sycl/Dockerfile (already validated
    standalone on the Arc B580 — see CLAUDE.md). Until that exists, Harbinger
    also falls back to local CPU whisper despite having Dockerfile.harbinger's
    SYCL binary sitting unused in the image.

    Whatever this returns must match LyricsTranscriber's actual internal shape
    - {"name": {"instance": BaseTranscriber(...), "priority": int}} - not bare
    BaseTranscriber instances, despite the constructor's type hint. Confirmed
    by reading controller.py directly.
    """
    return None
