import logging
import os
import time

import yt_dlp

logger = logging.getLogger(__name__)

# YouTube's signed CDN URLs intermittently 403 even when everything is
# correctly configured - confirmed by direct testing (2026-08-15): the exact
# same URL failed 3 times in a row, then succeeded on a 4th attempt seconds
# later, no config change in between. This is a known category of yt-dlp
# flakiness (transient, not a hard block), not a bug we can fix outright -
# retrying is the documented mitigation.
_MAX_ATTEMPTS = 4
_RETRY_DELAY_SECONDS = 3


def download_youtube_audio(url: str, output_dir: str) -> str:
    """Downloads a YouTube video's audio track via yt-dlp, extracted to FLAC.

    yt-dlp is already a transitive dependency of karaoke-gen (its own
    KaraokePrep CLI path uses it for playlist/URL downloads - see CLAUDE.md
    "Core pipeline") - not a new dependency, just not previously invoked here
    since this app's pipeline only ever took direct file uploads.

    requires a JS runtime (`deno`, installed in both Dockerfiles) and
    `remote_components: ["ejs:github"]` - without both, yt-dlp can't solve
    YouTube's signature/n-challenges for its primary extraction client and
    falls back to less reliable client-impersonation paths (`android_vr`),
    which 403s far more often. Confirmed by direct testing, not assumed: a
    real 403 reported by the user reproduced consistently without this, and
    stopped being the default outcome once both were in place (see CLAUDE.md
    "YouTube audio download reliability" for the full trace). The ejs solver
    script itself is fetched from GitHub on first use and cached - needs
    outbound network access to github.com once, not on every job.
    """
    output_template = os.path.join(output_dir, "source.%(ext)s")
    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": output_template,
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "flac"}],
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "remote_components": ["ejs:github"],
    }

    last_error = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])
            break
        except yt_dlp.utils.DownloadError as e:
            last_error = e
            logger.warning(f"yt-dlp download attempt {attempt}/{_MAX_ATTEMPTS} failed for {url}: {e}")
            if attempt < _MAX_ATTEMPTS:
                time.sleep(_RETRY_DELAY_SECONDS)
    else:
        raise RuntimeError(
            f"yt-dlp failed after {_MAX_ATTEMPTS} attempts (YouTube's CDN URLs are intermittently "
            f"flaky - this can be transient, worth trying again): {last_error}"
        )

    audio_path = os.path.join(output_dir, "source.flac")
    if not os.path.exists(audio_path):
        raise RuntimeError(f"yt-dlp did not produce the expected output file: {audio_path}")
    return audio_path
