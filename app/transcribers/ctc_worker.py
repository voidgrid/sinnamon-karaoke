"""Times the pasted lyrics against a vocal stem with a CTC forced aligner
(torchaudio's wav2vec2), and writes the result as JSON.

Started as a separate process by SubprocessWhisperTranscriber, never imported
by the app, so its GPU memory is released when it exits. It uses the app's own
PyTorch, so it runs on CUDA, Intel "xpu" or CPU.

The words are the pasted ones and only their timing comes from the audio. On a
hand-timed song (2026-12-20) 98% of words started within 0.3 s, against 78%
for stable-ts with Whisper "medium". The model knows English only.

Usage: python -m app.transcribers.ctc_worker <request.json> <result.json>
"""

import json
import re
import subprocess
import sys
import unicodedata

import numpy as np
import torch
import torchaudio

SAMPLE_RATE = 16000
CHUNK_SECONDS = 30  # keeps memory flat on long songs
MAX_UNSPELLABLE = 0.2  # above this share of words the lyrics are not ones the model can read
LINE_GAP = 8.0  # one lyric line split by more than this is suspect
SILENT_SECONDS = 2.0  # ... if the gap holds this much silence
SILENT_RMS = 0.001  # -60 dB: a separated stem is this quiet only where nobody sings

_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def _say_number(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10 - 2] + (_ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _ONES[n // 100] + "hundred" + (_say_number(n % 100) if n % 100 else "")
    if 1100 <= n < 2000 or 2010 <= n < 2100:  # years: "nineteen ninety nine"
        return _say_number(n // 100) + (_say_number(n % 100) if n % 100 else "hundred")
    if n < 10000:
        return _say_number(n // 1000) + "thousand" + (_say_number(n % 1000) if n % 1000 else "")
    return "".join(_ONES[int(d)] for d in str(n))


def spell(word: str) -> str:
    """The word as the letters the model knows (A-Z and apostrophe); "" if none."""
    text = unicodedata.normalize("NFKD", word.replace("\u2019", "'")).replace("&", "and")
    text = re.sub(r"\d+(st|nd|rd|th)?", lambda m: _say_number(int(re.match(r"\d+", m.group()).group())), text)
    return re.sub(r"[^A-Z']", "", text.upper()).strip("'")


def _decode(audio_path: str) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", audio_path, "-f", "f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def _device(wanted: str) -> str:
    if wanted != "auto":
        return wanted
    if torch.cuda.is_available():
        return "cuda"
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return "xpu"
    return "cpu"


def _silence_start(audio: np.ndarray, start: float, end: float):
    """Where the first long silence between `start` and `end` begins, or None."""
    step = SAMPLE_RATE // 10
    quiet_from = None
    for at in range(int(start * SAMPLE_RATE), int(end * SAMPLE_RATE) - step, step):
        if np.sqrt(np.mean(audio[at:at + step] ** 2)) >= SILENT_RMS:
            quiet_from = None
            continue
        quiet_from = at if quiet_from is None else quiet_from
        if at + step - quiet_from >= SILENT_SECONDS * SAMPLE_RATE:
            return quiet_from / SAMPLE_RATE
    return None


def _noise_after(audio: np.ndarray, segments: list):
    """Forced alignment must place every word somewhere, so noise after the
    singing can pull the end of the last line out to it (2026-12-20: 17 s past
    the rest of the line). Returns where the silence before that noise begins,
    or None.
    """
    words = segments[-1]["words"]
    for before, after in zip(words, words[1:]):
        if after["start"] - before["end"] > LINE_GAP:
            return _silence_start(audio, before["end"], after["start"])
    return None


def align(audio: np.ndarray, lines: list, device: str, download_root: str) -> list:
    """One segment per lyric line, each word with start, end and confidence."""
    words = [w for line in lines for w in line]
    spelled = [spell(w) for w in words]
    if not words or sum(not s for s in spelled) > MAX_UNSPELLABLE * len(words):
        raise RuntimeError("lyrics are not written in letters the aligner knows")

    bundle = torchaudio.pipelines.WAV2VEC2_ASR_LARGE_LV60K_960H
    model = bundle.get_model(dl_kwargs={"model_dir": download_root}).to(device).eval()
    letters = {c: i for i, c in enumerate(bundle.get_labels())}

    samples = torch.from_numpy(audio)
    emissions = []
    with torch.inference_mode():
        for piece in samples.split(CHUNK_SECONDS * SAMPLE_RATE):
            if piece.shape[0] < 400:  # shorter than the model's first window
                break
            piece = piece.to(device)
            piece = (piece - piece.mean()) / (piece.std() + 1e-7)
            logits, _ = model(piece[None])
            emissions.append(torch.log_softmax(logits, -1).float().cpu())
    emission = torch.cat(emissions, 1)
    seconds_per_frame = len(audio) / emission.shape[1] / SAMPLE_RATE

    segments = _place(emission, lines, words, spelled, letters, seconds_per_frame)
    for _ in range(3):  # more than one patch of noise can follow the song
        cut = _noise_after(audio, segments)
        if cut is None:
            break
        emission = emission[:, : int(cut / seconds_per_frame)]
        segments = _place(emission, lines, words, spelled, letters, seconds_per_frame)
    return segments


def _place(emission, lines: list, words: list, spelled: list, letters: dict, seconds_per_frame: float) -> list:
    """Fits the words into the frames of `emission`."""
    tokens, spans = [], []
    for text in spelled:
        if not text:
            spans.append(None)
            continue
        if tokens:
            tokens.append(letters["|"])
        first = len(tokens)
        tokens += [letters[c] for c in text]
        spans.append((first, len(tokens)))
    # On the CPU: torchaudio has no Intel kernel for this, and it is quick.
    path, scores = torchaudio.functional.forced_align(emission, torch.tensor([tokens]), blank=0)
    found = torchaudio.functional.merge_tokens(path[0], scores[0].exp())
    if len(found) != len(tokens):
        raise RuntimeError(f"alignment returned {len(found)} letters for {len(tokens)}")

    timed, previous_end = [], 0.0
    for text, span in zip(words, spans):
        if span is None:  # punctuation or a symbol on its own: nothing to hear
            start = end = previous_end
            confidence = 0.0
        else:
            part = found[span[0]:span[1]]
            start = part[0].start * seconds_per_frame
            end = part[-1].end * seconds_per_frame
            confidence = float(sum(t.score for t in part) / len(part))
        previous_end = end
        timed.append({"text": text, "start": start, "end": end, "confidence": confidence})

    segments, at = [], 0
    for line in lines:
        part = timed[at:at + len(line)]
        at += len(line)
        segments.append(
            {"text": " ".join(line), "start": part[0]["start"], "end": part[-1]["end"], "words": part}
        )
    return segments


def main() -> None:
    request_path, result_path = sys.argv[1:3]
    with open(request_path, encoding="utf-8") as f:
        req = json.load(f)

    device = _device(req["device"])
    lines = [line.split() for line in req["align_text"].splitlines() if line.split()]
    segments = align(_decode(req["audio_path"]), lines, device, req["download_root"])
    result = {
        "text": " ".join(s["text"] for s in segments),
        "language": "en",
        "device": device,
        "compute_type": "float32",
        "method": "ctc-aligned",
        "segments": segments,
    }
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
