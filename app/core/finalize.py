import os
from typing import Any, Dict, Optional

from karaoke_gen.karaoke_finalise.karaoke_finalise import KaraokeFinalise

from app.core.vaapi import find_vaapi_device


class HardwareKaraokeFinalise(KaraokeFinalise):
    """KaraokeFinalise with its final encodes on the GPU's encoder.

    Explicit user requirement (2026-11-12): the final MP4 encodes run on the
    GPU. karaoke-gen has a GPU command with an automatic software fallback
    for each of its three encodes (the "(With Vocals)" MP4, the concatenated
    master, the 720p version), but as of 0.296.0 it never uses them: its
    constructor sets nvenc_available to False without probing.

    - NVIDIA: run karaoke-gen's own NVENC detection and let its own GPU
      commands run.
    - Otherwise, a VAAPI device (Intel, AMD): the two 4K encodes with
      h264_vaapi (karaoke-gen has no VAAPI commands, so those are built
      here); the 720p one stays in software, see encode_720p_version.

    Either way a failed GPU command falls back to karaoke-gen's software
    command through its own execute_command_with_fallback, which is why the
    VAAPI case also sets nvenc_available: that flag is what makes the
    fallback runner try the GPU command at all.

    HARDWARE_ENCODING=none turns all of it off.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.vaapi_device: Optional[str] = None
        if os.getenv("HARDWARE_ENCODING", "auto").lower() == "none":
            return
        if self.detect_nvenc_support():
            self.nvenc_available = True
            self.configure_hardware_acceleration()
            return
        self.vaapi_device = find_vaapi_device()
        if self.vaapi_device:
            self.nvenc_available = True
            self.logger.info(f"Using VAAPI hardware encoding for the final videos ({self.vaapi_device})")

    def get_nvenc_quality_settings(self, quality_mode="high"):
        # karaoke-gen's NVENC setting for the joined master is true lossless,
        # which made that file, and the "lossy 4K" deliverable that copies its
        # video, 195 MB for a three-minute song against 40 MB from its own
        # software command (plain libx264 defaults, not lossless at all). A
        # high constant quality keeps the GPU encode without the fivefold size.
        if quality_mode == "lossless":
            return "-preset p4 -tune hq -cq 16"
        return super().get_nvenc_quality_settings(quality_mode)

    @property
    def _vaapi_mp4_flags(self) -> str:
        # h264_vaapi takes its frames as GPU surfaces; asking for a software
        # pixel format on the output makes ffmpeg refuse. The result is 4:2:0
        # regardless.
        return self.mp4_flags.replace("-pix_fmt yuv420p", "").strip()

    @property
    def _vaapi_decode(self) -> str:
        return f"-hwaccel vaapi -hwaccel_output_format vaapi -vaapi_device {self.vaapi_device}"

    def convert_mov_to_mp4(self, input_file, output_file):
        if not self.vaapi_device:
            return super().convert_mov_to_mp4(input_file, output_file)
        gpu_command = (
            f'{self.ffmpeg_base_command} {self._vaapi_decode} -i "{input_file}" '
            f"-c:v h264_vaapi -qp 18 -c:a {self.aac_codec} -ar 48000 -b:a 320k "
            f'{self._vaapi_mp4_flags} "{output_file}"'
        )
        cpu_command = (
            f'{self.ffmpeg_base_command} -i "{input_file}" '
            f"-c:v libx264 -preset veryfast -c:a {self.aac_codec} -ar 48000 -b:a 320k "
            f'{self.mp4_flags} "{output_file}"'
        )
        self.execute_command_with_fallback(gpu_command, cpu_command, "Converting MOV video to MP4")

    def encode_lossless_mp4(self, title_mov_file, karaoke_mp4_file, env_mov_input, ffmpeg_filter, output_file):
        if not self.vaapi_device or '[outv][outa]"' not in ffmpeg_filter:
            return super().encode_lossless_mp4(
                title_mov_file, karaoke_mp4_file, env_mov_input, ffmpeg_filter, output_file
            )
        # The concat filter works on ordinary frames, so decode in software
        # and hand the joined video to the GPU at the end of the filter graph.
        vaapi_filter = ffmpeg_filter.replace('[outv][outa]"', '[joined][outa];[joined]format=nv12,hwupload[outv]"')
        gpu_command = (
            f"{self.ffmpeg_base_command} -vaapi_device {self.vaapi_device} "
            f"-i {title_mov_file} -i {karaoke_mp4_file} {env_mov_input} "
            f'{vaapi_filter} -map "[outv]" -map "[outa]" -c:v h264_vaapi -qp 14 -c:a pcm_s16le '
            f'{self._vaapi_mp4_flags} "{output_file}"'
        )
        cpu_command = (
            f"{self.ffmpeg_base_command} -i {title_mov_file} -i {karaoke_mp4_file} {env_mov_input} "
            f'{ffmpeg_filter} -map "[outv]" -map "[outa]" -c:v libx264 -c:a pcm_s16le '
            f'{self.mp4_flags} "{output_file}"'
        )
        self.execute_command_with_fallback(gpu_command, cpu_command, "Creating MP4 version with PCM audio")

    def encode_720p_version(self, input_file, output_file):
        if not self.vaapi_device:
            return super().encode_720p_version(input_file, output_file)
        # Stays in software on VAAPI. Measured on an Arc B580 (2026-11-12, a
        # 188 s 4K master): scaling on the GPU (scale_vaapi) failed with
        # "Cannot allocate memory" 12 frames before the end in every form
        # tried, and scaling on the CPU then encoding on the GPU took 38 s
        # against 30 s for plain libx264. Clearing the flag makes the parent
        # run its software command directly.
        self.nvenc_available = False
        try:
            return super().encode_720p_version(input_file, output_file)
        finally:
            self.nvenc_available = True


def finalize(
    logger,
    track_output_dir: str,
    selected_instrumental_file: str,
    enable_cdg: bool,
    cdg_styles: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Muxes the selected instrumental into the final video/CDG.

    KaraokeFinalise is directory-convention-based: it expects to be run with
    the track's output directory as cwd, and finds its inputs ("(With
    Vocals).mkv", "(Title).mov", etc) by scanning the current directory
    rather than taking explicit paths. os.chdir() is process-global, so this
    is only safe because JobManager runs one job at a time (max_workers=1,
    see app/core/jobs.py) - revisit this if that ever changes.

    cdg_styles is required (KaraokeFinalise raises "CDG styles configuration
    is required" otherwise) whenever enable_cdg is True - confirmed by an
    actual failed run, not documented anywhere obvious up front.
    """
    if enable_cdg and not cdg_styles:
        raise ValueError("cdg_styles is required when enable_cdg=True")

    finalise = HardwareKaraokeFinalise(
        logger=logger,
        non_interactive=True,
        server_side_mode=True,
        enable_cdg=enable_cdg,
        enable_txt=False,
        selected_instrumental_file=selected_instrumental_file,
        instrumental_format="flac",
        cdg_styles=cdg_styles,
    )

    original_cwd = os.getcwd()
    try:
        os.chdir(track_output_dir)
        return finalise.process()
    finally:
        os.chdir(original_cwd)
