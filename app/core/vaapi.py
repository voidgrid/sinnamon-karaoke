"""Hardware H.264 encoding through VAAPI (Intel and AMD GPUs).

Two users: the final MP4 encodes (app/core/finalize.py, on by default) and
the lyrics video (below, opt-in). The rest of this docstring is about the
lyrics video.

karaoke-gen's lyrics-video generator knows two encoders: NVENC when an NVIDIA
card is present, libx264 otherwise. This adds a third, the same ffmpeg command
karaoke-gen builds with the encoder swapped for h264_vaapi. If that command
fails, the video is generated again in software.

OFF unless LYRICS_VIDEO_VAAPI=1, because on the one card it was measured on
it is slower. Arc B580, 2026-11-12, the lyrics video of a 182 s song at 4K:
115 s with libx264, 143 s through VAAPI. Encoding alone is faster on the GPU
(20 s of 4K test pattern: 7.4 s against 15.4 s), but this step is dominated
by drawing the subtitles on the CPU, and every frame then has to be uploaded.
"""

import glob
import logging
import os
import subprocess
from typing import List, Optional

from karaoke_gen.lyrics_transcriber.output.video import VideoGenerator

logger = logging.getLogger(__name__)

_UNPROBED = object()
_device = _UNPROBED

# Options karaoke-gen adds for libx264 that h264_vaapi should not be given;
# each takes one value.
_SOFTWARE_ONLY_OPTIONS = ("-preset", "-b:v", "-minrate", "-maxrate", "-bufsize")


def _can_encode(device: str) -> bool:
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-vaapi_device", device,
        "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=5",
        "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "null", "-",
    ]  # fmt: skip
    try:
        return subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_vaapi_device() -> Optional[str]:
    """The render node to encode on, or None. Probed once per process.

    VAAPI_DEVICE "none": off. A path: that render node. Unset or "auto":
    every /dev/dri/renderD* node is tried with a one-second test encode and
    the first that works is used (the node numbers are assigned in probe
    order and are not stable, so none is assumed).
    """
    global _device
    if _device is not _UNPROBED:
        return _device

    configured = os.getenv("VAAPI_DEVICE", "auto")
    if configured.lower() == "none":
        _device = None
        return _device
    candidates = sorted(glob.glob("/dev/dri/renderD*")) if configured.lower() in ("", "auto") else [configured]

    _device = next((d for d in candidates if _can_encode(d)), None)
    if _device:
        logger.info(f"VAAPI H.264 encoding available on {_device}")
    else:
        logger.info("No usable VAAPI encoder found")
    return _device


def _to_vaapi(cmd: List[str], device: str) -> Optional[List[str]]:
    """karaoke-gen's software-encode command, rewritten for h264_vaapi, or
    None if it does not have the shape this expects.
    """
    if cmd.count("-vf") != 1 or cmd.count("-c:v") != 1 or cmd[0] != "ffmpeg":
        return None
    if cmd[cmd.index("-c:v") + 1] != "libx264":
        return None

    out: List[str] = []
    i = 0
    while i < len(cmd):
        token = cmd[i]
        if token in _SOFTWARE_ONLY_OPTIONS:
            i += 2
            continue
        if token == "-vf":
            out += ["-vf", cmd[i + 1] + ",format=nv12,hwupload"]
            i += 2
            continue
        if token == "-c:v":
            out += ["-c:v", "h264_vaapi", "-qp", "20"]
            i += 2
            continue
        out.append(token)
        i += 1
    return [out[0], "-vaapi_device", device] + out[1:]


def enable_vaapi_for_lyrics_video() -> None:
    """Patches VideoGenerator once so it encodes through VAAPI when it would
    otherwise use libx264 and a working VAAPI device exists.
    """
    if getattr(VideoGenerator, "_vaapi_aware", False):
        return

    original_build = VideoGenerator._build_ffmpeg_command
    original_generate = VideoGenerator.generate_video

    def _build_ffmpeg_command(self, ass_path, audio_path, output_path):
        cmd = original_build(self, ass_path, audio_path, output_path)
        self._vaapi_used = False
        if getattr(self, "nvenc_available", False) or getattr(self, "_vaapi_failed", False):
            return cmd
        if os.getenv("LYRICS_VIDEO_VAAPI", "0") != "1":
            return cmd
        device = find_vaapi_device()
        vaapi_cmd = _to_vaapi(cmd, device) if device else None
        if vaapi_cmd is None:
            return cmd
        self._vaapi_used = True
        self.logger.info(f"Using VAAPI hardware encoding for the lyrics video ({device})")
        return vaapi_cmd

    def generate_video(self, ass_path, audio_path, output_prefix):
        try:
            return original_generate(self, ass_path, audio_path, output_prefix)
        except Exception:
            if not getattr(self, "_vaapi_used", False):
                raise
            self.logger.warning("VAAPI encoding of the lyrics video failed; encoding it again in software")
            self._vaapi_failed = True
            return original_generate(self, ass_path, audio_path, output_prefix)

    VideoGenerator._build_ffmpeg_command = _build_ffmpeg_command
    VideoGenerator.generate_video = generate_video
    VideoGenerator._vaapi_aware = True
