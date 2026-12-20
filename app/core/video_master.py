"""The finished MP4s: encode the picture once, then give each variant its audio.

Every variant of a song (with vocals, backing vocals, no vocals, the vocal
stems) shows the same picture: title screen, lyrics video, end screen. Only
the audio differs. So the picture is encoded once for the whole song, at 4K
and 720p in one pass, and each variant is then a stream copy of that picture
plus its own audio, which takes seconds.

Encoder: NVENC when the GPU has it, else VAAPI (Intel, AMD), else software;
HARDWARE_ENCODING=none turns the GPU off. A failed GPU encode is retried in
software.
"""

import logging
import os
import subprocess
from typing import List, Optional

from app.core.vaapi import find_vaapi_device

_FLAGS = ["-hide_banner", "-nostats", "-loglevel", "error", "-y"]
# Not fragmented: with frag_keyframe+empty_moov no edit list is written, so the
# B-frame delay leaves the picture starting 0.1 s after the audio and the lyric
# highlighting runs late.
_MP4_FLAGS = ["-movflags", "+faststart"]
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


def _picture_command(
    backend: str, inputs: List[str], want_4k: bool, want_720p: bool, out_4k: str, out_720p: str
) -> List[str]:
    """One ffmpeg run: join the clips, then write the 4K and/or 720p picture."""
    n = len(inputs)
    joined = "".join(f"[{i}:v:0]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]"
    graph = [joined]
    upload = ",format=nv12,hwupload" if backend == "vaapi" else ""
    if want_4k and want_720p:
        graph.append("[v]split=2[full][small]")
        full, small = "full", "small"
    else:
        full, small = "v", "v"
    if want_4k:
        graph.append(f"[{full}]null{upload}[o4k]")
    if want_720p:
        graph.append(f"[{small}]scale=1280:720:flags=bicubic{upload}[o720]")

    cmd = ["ffmpeg", *_FLAGS]
    if backend == "vaapi":
        cmd += ["-vaapi_device", find_vaapi_device() or ""]
    for path in inputs:
        cmd += ["-i", path]
    cmd += ["-filter_complex", ";".join(graph)]

    def codec(kind: str) -> List[str]:
        if backend == "nvenc":
            if kind == "4k":
                return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", "18",
                        "-b:v", "8000k", "-maxrate", "15000k", "-bufsize", "16000k", "-pix_fmt", "yuv420p"]  # fmt: skip
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "2000k",
                    "-maxrate", "4000k", "-bufsize", "4000k", "-pix_fmt", "yuv420p"]  # fmt: skip
        if backend == "vaapi":
            return ["-c:v", "h264_vaapi", "-qp", "20" if kind == "4k" else "24"]
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18" if kind == "4k" else "23",
                "-pix_fmt", "yuv420p"]  # fmt: skip

    if want_4k:
        cmd += ["-map", "[o4k]", "-an", *codec("4k"), *_MP4_FLAGS, out_4k]
    if want_720p:
        cmd += ["-map", "[o720]", "-an", *codec("720p"), *_MP4_FLAGS, out_720p]
    return cmd


def build_picture(
    logger: logging.Logger,
    title_mov: str,
    lyrics_video: str,
    end_mov: Optional[str],
    resolution: str,
    out_4k: str,
    out_720p: str,
) -> None:
    """Encode title + lyrics + end once, silent, at the sizes `resolution` asks for."""
    inputs = [title_mov, lyrics_video] + ([end_mov] if end_mov and os.path.isfile(end_mov) else [])
    want_4k = resolution in ("4k", "both")
    want_720p = resolution in ("720p", "both")
    backend = _backend()
    logger.info(f"Encoding the picture once ({resolution}, {backend})")
    try:
        _run(_picture_command(backend, inputs, want_4k, want_720p, out_4k, out_720p), logger)
    except RuntimeError:
        if backend == "software":
            raise
        logger.exception(f"{backend} encode failed, retrying in software")
        _run(_picture_command("software", inputs, want_4k, want_720p, out_4k, out_720p), logger)


def mux_variant(
    logger: logging.Logger,
    title_mov: str,
    end_mov: Optional[str],
    audio: str,
    picture_4k: Optional[str],
    picture_720p: Optional[str],
    out_4k: str,
    out_720p: str,
) -> None:
    """One variant: the shared picture (copied) plus silence, this audio, silence."""
    has_end = bool(end_mov and os.path.isfile(end_mov))
    audio_inputs = [title_mov, audio] + ([end_mov] if has_end else [])
    cmd = ["ffmpeg", *_FLAGS]
    for path in audio_inputs:
        cmd += ["-i", path]
    index = len(audio_inputs)
    pictures = []
    for picture in (picture_4k, picture_720p):
        if picture:
            cmd += ["-i", picture]
            pictures.append(index)
            index += 1

    n = len(audio_inputs)
    # Same rate and layout on every piece so the concat filter accepts them.
    graph = [f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo[a{i}]" for i in range(n)]
    graph.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[audio]")
    if len(pictures) == 2:
        graph.append("[audio]asplit=2[audio4k][audio720]")
        labels = ["[audio4k]", "[audio720]"]
    else:
        labels = ["[audio]"]
    cmd += ["-filter_complex", ";".join(graph)]

    outputs = []
    if picture_4k:
        outputs.append((out_4k, "320k"))
    if picture_720p:
        outputs.append((out_720p, "128k"))
    for (out, bitrate), pic_index, label in zip(outputs, pictures, labels):
        cmd += ["-map", f"{pic_index}:v:0", "-map", label, "-c:v", "copy",
                "-c:a", "aac", "-ar", "48000", "-b:a", bitrate, *_MP4_FLAGS, out]  # fmt: skip
    _run(cmd, logger)
