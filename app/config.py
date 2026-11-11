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

    # Whisper: falls back to karaoke-gen's default local (CPU) whisper until
    # the custom SYCL BaseTranscriber wrapper (app/transcribers/) is built.
    whisper_model_size: str = field(default_factory=lambda: os.getenv("WHISPER_MODEL_SIZE", "large-v3"))

    # Lyrics auto-search (app/core/lyrics_providers.py) - both optional, LRCLib
    # needs neither and works with both unset. Free token at
    # genius.com/api-clients; RapidAPI key from the Musixmatch API listing
    # there.
    genius_api_token: str = field(default_factory=lambda: os.getenv("GENIUS_API_TOKEN", ""))
    rapidapi_key: str = field(default_factory=lambda: os.getenv("RAPIDAPI_KEY", ""))


settings = Settings()
