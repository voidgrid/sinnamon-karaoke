"""The finished MP4s: encode the picture once, then give each variant its audio.

Every variant of a song (with vocals, backing vocals, no vocals, the vocal
stems) shows the same picture: title screen, lyrics video, end screen. Only
the audio differs. So the picture is encoded once for the whole song, at 720p,
and each variant is then a stream copy of that picture plus its own audio,
which takes seconds.

Encoder: NVENC when the GPU has it, else VAAPI (Intel, AMD), else software;
HARDWARE_ENCODING=none turns the GPU off. A failed GPU encode is retried in
software.
"""

import logging
import os
import subprocess
from typing import List, Optional

from karaoke_gen.lyrics_transcriber.output.video import VideoGenerator

from app.core.vaapi import find_vaapi_device

_FLAGS = ["-hide_banner", "-nostats", "-loglevel", "error", "-y"]
# Not fragmented: with frag_keyframe+empty_moov no edit list is written, so the
# B-frame delay leaves the picture starting 0.1 s after the audio and the lyric
# highlighting runs late.
_MP4_FLAGS = ["-movflags", "+faststart"]
WIDTH, HEIGHT = 1280, 720
_NVENC_UNPROBED = object()
_nvenc = _NVENC_UNPROBED


def _nvenc_available() -> bool:
    global _nvenc
    if _nvenc is _NVENC_UNPROBED:
        cmd = ["ffmpeg", *_FLAGS, "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=5",
               "-c:v", "h264_nvenc", "-f", "null", "-"]  # fmt: skip
        try:
            _nvenc = subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            _nvenc = False
    return bool(_nvenc)


def _run(cmd: List[str], logger: logging.Logger) -> None:
    logger.info("Running: " + " ".join(cmd))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-15:])
        raise RuntimeError(f"ffmpeg failed ({result.returncode}): {tail}")


def _backend() -> str:
    if os.getenv("HARDWARE_ENCODING", "auto").lower() == "none":
        return "software"
    if _nvenc_available():
        return "nvenc"
    if find_vaapi_device():
        return "vaapi"
    return "software"


def render_lyrics_video_at_output_size() -> None:
    """Patches VideoGenerator once so the lyrics video is drawn at 720p.

    The lyrics are still laid out in the 4K coordinates that the styles and
    the .ass file use; libass scales them to the frame. Drawing the text is
    done on the CPU, so a 4K frame that is only shrunk afterwards is wasted.
    """
    if getattr(VideoGenerator, "_output_size_only", False):
        return
    original = VideoGenerator.__init__

    def __init__(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.video_resolution = (WIDTH, HEIGHT)

    VideoGenerator.__init__ = __init__
    VideoGenerator._output_size_only = True


def _picture_command(backend: str, inputs: List[str], out: str) -> List[str]:
    """One ffmpeg run: scale the clips to the output size, join them, encode.

    The title and end screens are always made at 4K, as are lyrics videos
    cached by older jobs.
    """
    n = len(inputs)
    graph = [f"[{i}:v:0]scale={WIDTH}:{HEIGHT}:flags=bicubic,setsar=1[s{i}]" for i in range(n)]
    upload = ",format=nv12,hwupload" if backend == "vaapi" else ""
    graph.append("".join(f"[s{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0{upload}[v]")

    cmd = ["ffmpeg", *_FLAGS]
    if backend == "vaapi":
        cmd += ["-vaapi_device", find_vaapi_device() or ""]
    for path in inputs:
        cmd += ["-i", path]
    cmd += ["-filter_complex", ";".join(graph)]

    if backend == "nvenc":
        codec = ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "2000k",
                 "-maxrate", "4000k", "-bufsize", "4000k", "-pix_fmt", "yuv420p"]  # fmt: skip
    elif backend == "vaapi":
        codec = ["-c:v", "h264_vaapi", "-qp", "24"]
    else:
        codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"]
    return cmd + ["-map", "[v]", "-an", *codec, *_MP4_FLAGS, out]


def build_picture(
    logger: logging.Logger, title_mov: str, lyrics_video: str, end_mov: Optional[str], out: str
) -> None:
    """Encode title + lyrics + end once, silent."""
    inputs = [title_mov, lyrics_video] + ([end_mov] if end_mov and os.path.isfile(end_mov) else [])
    backend = _backend()
    logger.info(f"Encoding the picture once ({backend})")
    try:
        _run(_picture_command(backend, inputs, out), logger)
    except RuntimeError:
        if backend == "software":
            raise
        logger.exception(f"{backend} encode failed, retrying in software")
        _run(_picture_command("software", inputs, out), logger)


def mux_variant(
    logger: logging.Logger,
    title_mov: str,
    end_mov: Optional[str],
    audio: str,
    picture: str,
    out: str,
) -> None:
    """One variant: the shared picture (copied) plus silence, this audio, silence."""
    has_end = bool(end_mov and os.path.isfile(end_mov))
    audio_inputs = [title_mov, audio] + ([end_mov] if has_end else [])
    cmd = ["ffmpeg", *_FLAGS]
    for path in audio_inputs + [picture]:
        cmd += ["-i", path]

    n = len(audio_inputs)
    # Same rate and layout on every piece so the concat filter accepts them.
    graph = [f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo[a{i}]" for i in range(n)]
    graph.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[audio]")
    cmd += ["-filter_complex", ";".join(graph), "-map", f"{n}:v:0", "-map", "[audio]", "-c:v", "copy",
            "-c:a", "aac", "-ar", "48000", "-b:a", "320k", *_MP4_FLAGS, out]  # fmt: skip
    _run(cmd, logger)
