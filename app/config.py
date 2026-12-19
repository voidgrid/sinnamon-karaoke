import os
from dataclasses import dataclass, field


def _default_styles_json() -> str:
    return os.path.join(os.path.dirname(__file__), "styles", "default_styles.json")


@dataclass
class Settings:
    """Runtime configuration, read from environment variables at process start."""

    output_dir: str = field(default_factory=lambda: os.getenv("OUTPUT_DIR", "/data/output"))
    cache_dir: str = field(default_factory=lambda: os.getenv("CACHE_DIR", "/data/cache"))
    upload_dir: str = field(default_factory=lambda: os.getenv("UPLOAD_DIR", "/data/uploads"))
    styles_json: str = field(default_factory=lambda: os.getenv("STYLES_JSON", _default_styles_json()))

    # LLM correction — langchain_openai.ChatOpenAI reads OPENAI_BASE_URL/OPENAI_API_KEY
    # from the environment directly (see CLAUDE.md), nothing to wire up here.
    correction_model: str = field(default_factory=lambda: os.getenv("CORRECTION_MODEL", ""))

    # Whisper only supplies timing here (the words come from the pasted
    # lyrics), and on a real song "medium" matched as many pasted words as
    # "large-v3" while inventing fewer and using half the GPU memory.
    whisper_model_size: str = field(default_factory=lambda: os.getenv("WHISPER_MODEL_SIZE", "medium"))
    # "auto" (default): OpenAI whisper on PyTorch when an Intel GPU is present,
    # faster-whisper otherwise. Or force "faster-whisper", "torch-whisper", or
    # "karaoke-gen" for karaoke-gen's own local Whisper. See app/transcribers/.
    whisper_engine: str = field(default_factory=lambda: os.getenv("WHISPER_ENGINE", "auto"))
    # What faster-whisper listens to: "lead_vocals" (the isolated lead vocal
    # from the separation step), "vocals" (lead + backing) or "mix" (the
    # original track, as before).
    whisper_audio: str = field(default_factory=lambda: os.getenv("WHISPER_AUDIO", "lead_vocals"))
    # "lyrics" passes the opening of the pasted lyrics to faster-whisper as
    # its prompt; "none" does not. Only ever applied when Whisper is listening
    # to a vocal stem - see app/transcribers/__init__.py for why.
    # "on" aligns the pasted lyrics to the vocal stem with stable-ts instead of
    # transcribing and matching; "off" always transcribes. See fw_worker.py.
    whisper_align: str = field(default_factory=lambda: os.getenv("WHISPER_ALIGN", "on"))
    whisper_prompt: str = field(default_factory=lambda: os.getenv("WHISPER_PROMPT", "lyrics"))
    # Where the CUDA 12 cuBLAS/cuDNN that faster-whisper needs on an NVIDIA GPU
    # are installed (Dockerfile.idoru). Only the transcription subprocess gets
    # them on its library path. Ignored when the directory does not exist.
    faster_whisper_cuda_libs: str = field(
        default_factory=lambda: os.getenv("FASTER_WHISPER_CUDA_LIBS", "/opt/faster-whisper-cuda")
    )

    # Lyrics auto-search (app/core/lyrics_providers.py) - both optional, LRCLib
    # needs neither and works with both unset. Free token at
    # genius.com/api-clients; RapidAPI key from the Musixmatch API listing
    # there.
    genius_api_token: str = field(default_factory=lambda: os.getenv("GENIUS_API_TOKEN", ""))
    rapidapi_key: str = field(default_factory=lambda: os.getenv("RAPIDAPI_KEY", ""))


settings = Settings()
