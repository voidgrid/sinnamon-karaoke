import os
import shutil
from typing import Any, Dict, Optional

import torch
from audio_separator.separator import Separator
from karaoke_gen.audio_processor import AudioProcessor, _separator_kwargs


def _enable_intel_gpu_for_separation() -> None:
    """Makes audio-separator use an Intel GPU when PyTorch can reach one.

    audio-separator only ever selects CUDA, Apple's MPS or DirectML; with
    none of those it settles on CPU. Its models are ordinary PyTorch, and
    PyTorch's Intel build exposes an Arc GPU as the "xpu" device, so this
    wraps its device setup to pick that instead of CPU. Measured on an Arc
    B580 (2026-11-12): a 182 s song separated in 137 s against roughly
    20 s per second of audio on CPU, and the GPU and CPU outputs matched to
    about 100 dB.
    """
    if getattr(Separator.setup_torch_device, "_intel_gpu_aware", False):
        return
    original = Separator.setup_torch_device

    def setup_torch_device(self, system_info):
        original(self, system_info)
        on_cpu = getattr(self.torch_device, "type", None) == "cpu"
        if on_cpu and hasattr(torch, "xpu") and torch.xpu.is_available():
            self.torch_device = torch.device("xpu")
            self.logger.info(f"Intel GPU available, setting Torch device to xpu ({torch.xpu.get_device_name(0)})")

    setup_torch_device._intel_gpu_aware = True
    Separator.setup_torch_device = setup_torch_device


# Chosen by ear (user, 2026-12-23): audio-separator's ensemble presets beat the
# single models used before, for the instrumental (two models, max spectrum)
# and for the lead/backing split (three models, averaged).
INSTRUMENTAL_PRESET = "instrumental_balanced"
KARAOKE_PRESET = "karaoke"
# Still used for the isolated vocals, which the lyrics are aligned to and the
# lead/backing split starts from. The instrumental ensemble is not made for that.
VOCALS_MODEL = "vocals_mel_band_roformer.ckpt"


def _separate_clean_instrumental(self, separator, audio_file, artist_title, track_output_dir, stems_dir):
    """Vocals from VOCALS_MODEL, instrumental from INSTRUMENTAL_PRESET.

    karaoke-gen's own preset option would take both from the ensemble.
    """
    instrumental_path = os.path.join(
        track_output_dir, f"{artist_title} (Instrumental {INSTRUMENTAL_PRESET}).{self.lossless_output_format}"
    )
    vocals_path = os.path.join(stems_dir, f"{artist_title} (Vocals {VOCALS_MODEL}).{self.lossless_output_format}")

    if not self._file_exists(vocals_path):
        separator.load_model(model_filename=VOCALS_MODEL)
        for file in separator.separate(audio_file):
            if "_(vocals)_" in os.path.basename(file).lower():
                shutil.move(file, vocals_path)

    if not self._file_exists(instrumental_path):
        ensemble = Separator(
            log_level=self.log_level,
            log_formatter=self.log_formatter,
            model_file_dir=self.model_file_dir,
            output_format=self.lossless_output_format,
            output_dir=stems_dir,
            ensemble_preset=INSTRUMENTAL_PRESET,
            **_separator_kwargs(),
        )
        ensemble.load_model()
        for file in ensemble.separate(audio_file):
            path = file if os.path.isabs(file) else os.path.join(stems_dir, file)
            if "_(instrumental)_" in os.path.basename(path).lower():
                shutil.move(path, instrumental_path)
            else:
                os.remove(path)  # the ensemble's vocals, not used

    found = {"vocals": vocals_path, "instrumental": instrumental_path}
    return {stem: path for stem, path in found.items() if os.path.isfile(path)}


def separate_audio(
    logger, cache_dir: str, audio_filepath: str, base_name: str, track_output_dir: str
) -> Dict[str, Any]:
    """Separates uploaded audio into the croonify-style three tracks.

    The tracks:
    - clean_instrumental: vocals fully removed ("no vocals" track)
    - backing_vocals + combined_instrumentals: instrumental + backing/harmony
      vocals mixed back in ("with backing vocals" track)
    The original upload itself is the third ("with vocals") track - no
    processing needed for that one.

    other_stems_models is deliberately empty - karaoke doesn't need isolated
    drums/bass/guitar stems, and skipping it avoids an extra htdemucs pass.
    """
    _enable_intel_gpu_for_separation()
    # Checked against karaoke-gen 0.296.0, like the other overrides.
    AudioProcessor._separate_clean_instrumental = _separate_clean_instrumental
    processor = AudioProcessor(
        logger=logger,
        log_level=logger.level,
        log_formatter=None,
        model_file_dir=os.path.join(cache_dir, "audio-separator-models"),
        lossless_output_format="flac",
        clean_instrumental_model=VOCALS_MODEL,
        backing_vocals_models=[],
        other_stems_models=[],
        ffmpeg_base_command="ffmpeg -y -hide_banner -nostats -loglevel error",
    )
    # karaoke-gen runs the lead/backing split with this preset in place of
    # backing_vocals_models.
    processor.karaoke_preset = KARAOKE_PRESET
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
