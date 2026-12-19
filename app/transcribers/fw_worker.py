"""Runs one faster-whisper transcription and writes the result as JSON.

Started as a separate process by SubprocessWhisperTranscriber, never imported by
the app. Two reasons for the process boundary:

- faster-whisper's engine (CTranslate2) needs CUDA 12 libraries, while the
  rest of the app uses PyTorch built for CUDA 13. Both ship a file called
  libcudnn.so.9, so they cannot share one process safely. This process gets
  the CUDA 12 directories on LD_LIBRARY_PATH; the app process never does.
- When this process exits, all of its GPU memory is released, which leaves
  the card free for audio separation and video encoding.

When the request carries "align_text" (the pasted lyrics), the lyrics are
aligned to the audio with stable-ts instead of transcribed: the words are the
pasted ones and only their timing comes from the audio. Measured on one real
song, this beat transcribe-then-match (fewer words squeezed to nothing, no
chorus collapsed into a fraction of a second). If alignment is unavailable or
fails, this falls back to a plain transcription.

Usage: python -m app.transcribers.fw_worker <request.json> <result.json>
"""

import json
import subprocess
import sys

import numpy as np


def _decode(audio_path: str) -> np.ndarray:
    """16 kHz mono float32 samples, decoded with ffmpeg (already in the image
    for everything else) rather than faster-whisper's own PyAV decoder.
    """
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", audio_path, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32)


def _segments(segments) -> list:
    out = []
    for seg in segments:
        words = [
            {"text": w.word.strip(), "start": w.start, "end": w.end, "confidence": getattr(w, "probability", None)}
            for w in (seg.words or [])
        ]
        out.append({"text": seg.text.strip(), "start": seg.start, "end": seg.end, "words": words})
    return out


def _align(req: dict, device: str, compute_type: str, audio: np.ndarray):
    """stable-ts forced alignment of the pasted lyrics to `audio`. Lines are
    re-split by stable-ts: keeping the pasted line breaks (original_split)
    squashed whole choruses. The pipeline takes its line structure from the
    pasted lyrics anyway, so only the word timing matters here.
    """
    import stable_whisper

    model = stable_whisper.load_faster_whisper(
        req["model_size"], device=device, compute_type=compute_type, download_root=req["download_root"]
    )
    result = model.align(audio, req["align_text"], language=req.get("language") or "en", original_split=False)
    return _segments(result.segments), req.get("language") or "en"


def main() -> None:
    request_path, result_path = sys.argv[1:3]
    with open(request_path, encoding="utf-8") as f:
        req = json.load(f)

    import ctranslate2
    from faster_whisper import WhisperModel

    device = req["device"]
    if device == "auto":
        device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    compute_type = "float16" if device == "cuda" else "int8"

    method = "transcribed"
    if req.get("align_text"):
        try:
            audio = _decode(req["audio_path"])
            out_segments, language = _align(req, device, compute_type, audio)
            if not any(s["words"] for s in out_segments):
                raise RuntimeError("alignment produced no words")
            result = {
                "text": " ".join(s["text"] for s in out_segments),
                "language": language,
                "device": device,
                "compute_type": compute_type,
                "method": "aligned",
                "segments": out_segments,
            }
            with open(result_path, "w", encoding="utf-8") as f:
                json.dump(result, f)
            return
        except Exception as e:  # fall back to plain transcription below
            print(f"alignment failed, transcribing instead: {e!r}", file=sys.stderr)

    model = WhisperModel(
        req["model_size"], device=device, compute_type=compute_type, download_root=req["download_root"]
    )

    options = {"word_timestamps": True}
    if req.get("initial_prompt"):
        options["initial_prompt"] = req["initial_prompt"]
    if req.get("language"):
        options["language"] = req["language"]

    segments, info = model.transcribe(_decode(req["audio_path"]), **options)

    out_segments = _segments(segments)

    result = {
        "text": " ".join(s["text"] for s in out_segments),
        "language": info.language,
        "device": device,
        "compute_type": compute_type,
        "method": method,
        "segments": out_segments,
    }
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
