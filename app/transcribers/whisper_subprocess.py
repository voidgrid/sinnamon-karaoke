import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
from typing import Any, Dict, Optional

from karaoke_gen.lyrics_transcriber.transcribers.base_transcriber import BaseTranscriber, TranscriptionError
from karaoke_gen.lyrics_transcriber.types import LyricsSegment, TranscriptionData, Word
from karaoke_gen.lyrics_transcriber.utils.word_utils import WordUtils

# Whisper only keeps the last ~224 tokens of a prompt, so the whole lyric
# sheet does not fit. The opening words are what steer it: vocabulary, names,
# spelling. 120 words stays inside the limit for ordinary lyrics.
PROMPT_WORDS = 120

# Engine name -> the module run as its worker process.
WORKERS = {
    "faster-whisper": "app.transcribers.fw_worker",
    "torch-whisper": "app.transcribers.torch_whisper_worker",
}


def build_prompt(lyrics_text: str) -> str:
    return " ".join(lyrics_text.split()[:PROMPT_WORDS])


class SubprocessWhisperTranscriber(BaseTranscriber):
    """Word-level Whisper transcription run in a worker process.

    Replaces karaoke-gen's own local Whisper (whisper-timestamped), measured
    on one real song (2026-11-12): whisper-timestamped stretched the first
    word back to the start of the track, 7 seconds before the singing began,
    in every run. Both engines below placed it within 0.15 s.

    Two engines, one per GPU family, chosen in app/transcribers/__init__.py:
    - faster-whisper (fw_worker.py) for NVIDIA and for CPU;
    - OpenAI's own whisper on PyTorch (torch_whisper_worker.py) for Intel
      GPUs, which faster-whisper's engine cannot use.

    The transcription runs in a separate process so that all of its GPU
    memory is released when it finishes, and, for faster-whisper, so its
    CUDA 12 libraries never share a process with PyTorch (see fw_worker.py).
    The prompt is optional and the caller decides when it is safe.

    audio_override, when set, is transcribed instead of the file
    LyricsTranscriber hands us. LyricsTranscriber always passes the track it
    renders the video against (the original, with instruments); this lets the
    pipeline have Whisper listen to an isolated vocal stem instead.
    """

    def __init__(
        self,
        cache_dir: str,
        model_size: str,
        device: Optional[str],
        lyrics_text: str,
        cuda_libs_dir: str = "",
        audio_override: Optional[str] = None,
        logger: Optional[logging.Logger] = None,
        engine: str = "faster-whisper",
        align_text: str = "",
        align_audio: Optional[str] = None,
    ):
        super().__init__(cache_dir=cache_dir, logger=logger)
        if engine not in WORKERS:
            raise ValueError(f"Unknown transcription engine: {engine}")
        self.engine = engine
        self.model_size = model_size
        self.device = device or "auto"
        self.initial_prompt = build_prompt(lyrics_text)
        self.cuda_libs_dir = cuda_libs_dir
        self.audio_override = audio_override
        # The pasted lyrics and the vocal stem to time them against (see
        # ctc_worker.py). If that fails, the engine runs instead.
        self.align_text = align_text
        self.align_audio = align_audio

    def get_name(self) -> str:
        return "FasterWhisper" if self.engine == "faster-whisper" else "TorchWhisper"

    def transcribe(self, audio_filepath: str) -> TranscriptionData:
        return super().transcribe(self.audio_override or audio_filepath)

    def _get_file_hash(self, filepath: str) -> str:
        """Cache key. The base class keys its cache on the audio alone, which
        would hand back a stale result after the lyrics (and so the prompt)
        or the model changed. Fold both in.
        """
        audio_hash = super()._get_file_hash(filepath)
        extra = (
            f"{self.engine}\n{self.model_size}\n{self.initial_prompt}\nctc:{self.align_audio}\n{self.align_text}"
        ).encode("utf-8")
        return hashlib.md5(audio_hash.encode("ascii") + extra).hexdigest()

    def _worker_env(self) -> Dict[str, str]:
        env = dict(os.environ)
        lib_dirs = [
            os.path.join(self.cuda_libs_dir, "nvidia", name, "lib")
            for name in ("cublas", "cudnn")
            if self.cuda_libs_dir
        ]
        lib_dirs = [d for d in lib_dirs if os.path.isdir(d)]
        if lib_dirs:
            existing = env.get("LD_LIBRARY_PATH")
            env["LD_LIBRARY_PATH"] = os.pathsep.join(lib_dirs + ([existing] if existing else []))
        return env

    def _perform_transcription(self, audio_filepath: str) -> Dict[str, Any]:
        if self.align_text and self.align_audio:
            try:
                return self._run_worker(
                    "app.transcribers.ctc_worker", self.align_audio, "ctc-models", dict(os.environ)
                )
            except TranscriptionError as e:
                self.logger.warning(f"CTC alignment failed, using {self.engine} instead: {e}")
        return self._run_worker(
            WORKERS[self.engine], audio_filepath, f"{self.engine}-models", self._worker_env()
        )

    def _run_worker(self, module: str, audio_filepath: str, models_dir: str, env: Dict[str, str]) -> Dict[str, Any]:
        self.logger.info(
            f"{module}: device '{self.device}', prompt of {len(self.initial_prompt.split())} words, "
            f"audio {audio_filepath}"
        )
        request = {
            "audio_path": audio_filepath,
            "model_size": self.model_size,
            "device": "auto" if self.device not in ("cuda", "cpu", "xpu") else self.device,
            "download_root": os.path.join(str(self.cache_dir), models_dir),
            "initial_prompt": self.initial_prompt or None,
            "align_text": self.align_text or None,
        }
        with tempfile.TemporaryDirectory(prefix="fw-", dir=str(self.cache_dir)) as work:
            request_path = os.path.join(work, "request.json")
            result_path = os.path.join(work, "result.json")
            with open(request_path, "w", encoding="utf-8") as f:
                json.dump(request, f)

            proc = subprocess.run(
                [sys.executable, "-m", module, request_path, result_path],
                env=env,
                cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0 or not os.path.isfile(result_path):
                tail = (proc.stderr or proc.stdout or "").strip()[-1500:]
                raise TranscriptionError(f"{module} failed (exit {proc.returncode}): {tail}")
            with open(result_path, encoding="utf-8") as f:
                result = json.load(f)

        self.logger.info(
            f"{module}: {result.get('method', 'transcribed')} on {result.get('device')} "
            f"({result.get('compute_type')}), "
            f"{sum(len(s['words']) for s in result['segments'])} words"
        )
        return result

    def _convert_result_format(self, raw_data: Dict[str, Any]) -> TranscriptionData:
        segments = []
        all_words = []
        for seg in raw_data.get("segments", []):
            segment_words = [
                Word(
                    id=WordUtils.generate_id(),
                    text=w.get("text", "").strip(),
                    start_time=w.get("start", 0.0),
                    end_time=w.get("end", 0.0),
                    confidence=w.get("confidence"),
                )
                for w in seg.get("words", [])
                if w.get("text", "").strip()
            ]
            if not segment_words:
                continue
            all_words.extend(segment_words)
            segments.append(
                LyricsSegment(
                    id=WordUtils.generate_id(),
                    text=seg.get("text", "").strip(),
                    words=segment_words,
                    start_time=seg.get("start", 0.0),
                    end_time=seg.get("end", 0.0),
                )
            )

        return TranscriptionData(
            segments=segments,
            words=all_words,
            text=raw_data.get("text", "").strip(),
            source=self.get_name(),
            metadata={
                "model_size": self.model_size,
                "detected_language": raw_data.get("language", "unknown"),
                "device": raw_data.get("device", "unknown"),
            },
        )
