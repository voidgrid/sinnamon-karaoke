"""Runs one transcription with OpenAI's whisper on PyTorch and writes JSON.

The Intel GPU counterpart of fw_worker.py: faster-whisper's engine only
supports CPU and CUDA, while PyTorch's Intel build reaches an Arc GPU as the
"xpu" device. Uses whisper's own word timestamps, not whisper-timestamped's.
Started as a separate process by SubprocessWhisperTranscriber so the model's
GPU memory is released when it exits.

Usage: python -m app.transcribers.torch_whisper_worker <request.json> <result.json>
"""

import json
import sys


def main() -> None:
    request_path, result_path = sys.argv[1:3]
    with open(request_path, encoding="utf-8") as f:
        req = json.load(f)

    import torch
    import whisper

    device = req["device"]
    if device == "auto":
        if hasattr(torch, "xpu") and torch.xpu.is_available():
            device = "xpu"
        elif torch.cuda.is_available():
            device = "cuda"
        else:
            device = "cpu"
    fp16 = device != "cpu"

    model = whisper.load_model(req["model_size"], device=device, download_root=req["download_root"])

    options = {"word_timestamps": True, "fp16": fp16, "verbose": None}
    if req.get("initial_prompt"):
        options["initial_prompt"] = req["initial_prompt"]
    if req.get("language"):
        options["language"] = req["language"]

    raw = model.transcribe(req["audio_path"], **options)

    out_segments = []
    for seg in raw["segments"]:
        words = [
            {
                "text": w["word"].strip(),
                "start": float(w["start"]),
                "end": float(w["end"]),
                "confidence": float(w.get("probability", 0.0)),
            }
            for w in seg.get("words", [])
        ]
        out_segments.append(
            {"text": seg["text"].strip(), "start": float(seg["start"]), "end": float(seg["end"]), "words": words}
        )

    result = {
        "text": " ".join(s["text"] for s in out_segments),
        "language": raw.get("language", "unknown"),
        "device": device,
        "compute_type": "float16" if fp16 else "float32",
        "segments": out_segments,
    }
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
