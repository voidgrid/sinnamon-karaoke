# Third-party licenses

This project's own code is MIT-licensed (see `LICENSE`). It is a web front-end
around [karaoke-gen](https://github.com/nomadkaraoke/karaoke-gen), which is
also MIT-licensed and is used as a Python library.

The source in this repository contains no third-party code. The published
Docker images (`ghcr.io/voidgrid/sinnamon-karaoke:*-nvidia` and `*-sycl`) are a
different matter: they bundle karaoke-gen's whole dependency tree, a GPU
runtime and system packages, and some of those carry terms that are stricter
than MIT. This file names them. It is a notice, not legal advice.

**The images are intended for personal, non-commercial use.** One bundled
component (`diffq`, below) does not allow commercial use at all.

## Copyleft (GPL and LGPL)

Anyone redistributing an image must follow these licenses for the components
below, including making their source available. All of them are unmodified
upstream releases installed from PyPI or Ubuntu.

| Component | License | Pulled in by |
|---|---|---|
| [whisper-timestamped](https://github.com/linto-ai/whisper-timestamped) | GPL-3.0 | karaoke-gen's `local-whisper` extra (the fallback transcription engine) |
| [dtw-python](https://github.com/DynamicTimeWarping/dtw-python) | GPL-3.0-or-later | whisper-timestamped |
| [cmudict](https://github.com/prosegrinder/python-cmudict) | GPL-3.0-or-later | syllables |
| [syllables](https://github.com/prosegrinder/python-syllables) | GPL-3.0 | karaoke-gen |
| [Levenshtein / python-Levenshtein](https://github.com/rapidfuzz/Levenshtein) | GPL-2.0-or-later | karaoke-gen |
| [mutagen](https://github.com/quodlibet/mutagen) | GPL-2.0-or-later | karaoke-gen |
| [syrics](https://github.com/akashrchandran/syrics) | GPL | karaoke-gen |
| [extract-msg](https://github.com/TeamMsgExtractor/msg-extractor) | GPL | textract-py3 (via karaoke-lyrics-processor) |
| [pcodedmp](https://github.com/bontchev/pcodedmp) | GPL-3.0 | oletools |
| [PyInstaller](https://pyinstaller.org) | GPL-2.0-or-later with a bootloader exception | karaoke-gen |
| [pyphen](https://pyphen.org) | GPL-2.0-or-later / LGPL-2.1-or-later / MPL-1.1 (choice of) | spacy-syllables |
| [text-unidecode](https://github.com/kmike/text-unidecode) | Artistic License / GPL-2.0-or-later (choice of) | python-slugify |
| [RTFDE](https://github.com/seamustuohy/RTFDE) | LGPL-3.0 | extract-msg |
| [soxr](https://github.com/dofuuz/python-soxr) | LGPL-2.1-or-later | librosa |
| [FFmpeg](https://ffmpeg.org) (Ubuntu 24.04 package) | GPL (built with `--enable-gpl`) | installed directly; does all audio and video encoding |

## Non-commercial

| Component | License | Pulled in by |
|---|---|---|
| [diffq](https://github.com/facebookresearch/diffq) | CC BY-NC 4.0 | audio-separator |

## Proprietary GPU runtimes

| Component | License | Image |
|---|---|---|
| NVIDIA CUDA 13 libraries (`nvidia-*` wheels: cuBLAS, cuDNN, cuFFT, cuSOLVER, cuSPARSE, NCCL, NVRTC and others), installed as dependencies of PyTorch's default build | [NVIDIA proprietary](https://docs.nvidia.com/cuda/eula/) | `nvidia` |
| NVIDIA CUDA 12 cuBLAS and cuDNN (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`), in `/opt/faster-whisper-cuda` for faster-whisper | [NVIDIA proprietary](https://docs.nvidia.com/cuda/eula/) | `nvidia` |
| Intel oneAPI runtime libraries (`intel-sycl-rt`, `dpcpp-cpp-rt`, `intel-opencl-rt`, `intel-openmp`, `mkl`, `onemkl-sycl-*`, `tbb`, `umf`, `tcmlib`, `impi-rt`, `oneccl` and others), installed as dependencies of PyTorch's Intel GPU build | Intel's own terms; each package carries its license | `sycl` |
| Intel GPU user-space drivers from the Kobuk-team PPA (`intel-opencl-icd`, `libze-intel-gpu1`, `libze1`) | MIT | `sycl` |
| Intel media driver for VAAPI (`intel-media-va-driver-non-free`) | MIT, with non-free components | `sycl` |

## Other notable components

| Component | License |
|---|---|
| [karaoke-gen](https://github.com/nomadkaraoke/karaoke-gen) | MIT |
| [audio-separator](https://github.com/nomadkaraoke/python-audio-separator) | MIT |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (the default transcription engine) | MIT |
| [CTranslate2](https://github.com/OpenNMT/CTranslate2) (faster-whisper's inference engine) | MIT |
| [ONNX Runtime](https://onnxruntime.ai) | MIT |
| [openai-whisper](https://github.com/openai/whisper) | MIT |
| [PyTorch](https://pytorch.org) | BSD-3-Clause and Apache-2.0 |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | Unlicense |
| [lyricsgenius](https://github.com/johnwmillr/LyricsGenius) | MIT |
| [FastAPI](https://fastapi.tiangolo.com), [Uvicorn](https://www.uvicorn.org) | MIT, BSD-3-Clause |
| [Deno](https://deno.com) | MIT |
| spaCy `en_core_web_sm` model | MIT |
| [DejaVu fonts](https://dejavu-fonts.github.io) (Ubuntu `fonts-dejavu-core`) | Bitstream Vera / public domain |
| [Tailwind CSS](https://tailwindcss.com) (used at build time; its generated stylesheet ships) | MIT |

## Not in the image

The audio separation models and the Whisper model are downloaded on first use,
not baked into the image, and come with their own terms from their publishers.
The `nvidia` image fetches the CTranslate2 conversion of Whisper from Hugging
Face (`Systran/faster-whisper-medium`); the `sycl` image fetches OpenAI's own
model file.

## How this list was made

From the package metadata of both images as built on 2026-11-12. The `nvidia`
image has 323 Python packages, plus the two CUDA 12 packages in their own
directory; the `sycl` image has 330 and contains nothing from NVIDIA. Besides
the ones named above, 287 (`nvidia`) and 289 (`sycl`) declare a permissive
license (MIT, BSD, Apache-2.0, ISC, PSF, MPL or similar), and a few declare
none in their metadata (`cuda-toolkit` in the `nvidia` image only, `docx2txt`,
`fetch-lyrics-from-genius`, `spacy-syllables`). Only `karaoke-gen` and
`faster-whisper` are pinned in `requirements.txt`, so the
exact set can change between builds. To list what an image actually contains:

```sh
docker run --rm --entrypoint pip ghcr.io/voidgrid/sinnamon-karaoke:beta-nvidia list
```
