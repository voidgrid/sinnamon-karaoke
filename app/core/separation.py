import os
from typing import Any, Dict, Optional

from karaoke_gen.audio_processor import AudioProcessor


def separate_audio(
    logger, cache_dir: str, audio_filepath: str, base_name: str, track_output_dir: str
) -> Dict[str, Any]:
    """Separates uploaded audio into the croonify-style three tracks.

    Runs the same default models as karaoke-gen's own CLI (verified against
    audio_processor.py / pipeline/stages/separation.py defaults):
    - clean_instrumental: vocals fully removed ("no vocals" track)
    - backing_vocals + combined_instrumentals: instrumental + backing/harmony
      vocals mixed back in ("with backing vocals" track)
    The original upload itself is the third ("with vocals") track - no
    processing needed for that one.

    other_stems_models is deliberately empty - karaoke doesn't need isolated
    drums/bass/guitar stems, and skipping it avoids an extra htdemucs pass.
    """
    processor = AudioProcessor(
        logger=logger,
        log_level=logger.level,
        log_formatter=None,
        model_file_dir=os.path.join(cache_dir, "audio-separator-models"),
        lossless_output_format="flac",
        clean_instrumental_model="model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        backing_vocals_models=["mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt"],
        other_stems_models=[],
        ffmpeg_base_command="ffmpeg -y -hide_banner -nostats -loglevel error",
    )
    return processor.process_audio_separation(
        audio_file=audio_filepath,
        artist_title=base_name,
        track_output_dir=track_output_dir,
    )


def select_instrumental(separation: Dict[str, Any]) -> Optional[str]:
    """Picks the instrumental to mux into the main finalized video/CDG.

    Prefers the combined (instrumental + backing vocals) track, matching
    karaoke_gen.pipeline.stages.finalize.FinalizeStage's own preference -
    falls back to the clean instrumental if no backing vocals model matched.
    """
    combined = separation.get("combined_instrumentals", {})
    if combined:
        return next(iter(combined.values()))
    return separation.get("clean_instrumental", {}).get("instrumental")
