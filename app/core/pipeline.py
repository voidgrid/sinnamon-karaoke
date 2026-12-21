import json
import logging
import os
import shutil
from datetime import datetime, timezone
from typing import Dict, List, Optional

from PIL import Image

from karaoke_gen.lyrics_transcriber.core.config import LyricsConfig, OutputConfig, TranscriberConfig
from karaoke_gen.lyrics_transcriber.core.controller import LyricsTranscriber
from karaoke_gen.lyrics_transcriber.lyrics.user_input_provider import UserInputProvider
from karaoke_gen.lyrics_transcriber.output.video import VideoGenerator
from karaoke_gen.utils import sanitize_filename

from app.config import Settings
from app.core.ass_timing import (
    ass_to_lrc,
    parse_ass_lines,
    rescale_line,
    set_line_timing,
    set_line_word_boundaries,
    shift_ass_file,
)
from app.core.finalize import make_cdg_zip
from app.core.jobs import JobManager
from app.core.page_layout import install_page_layout, set_verses
from app.core.reference_first_corrector import ReferenceFirstCorrector, build_correct_lyrics_override
from app.core.screens import generate_title_and_end_screens
from app.core.separation import separate_audio
from app.core.vaapi import enable_vaapi_for_lyrics_video
from app.core.video_master import build_picture, mux_variant
from app.core.youtube import download_youtube_audio
from app.transcribers import build_transcribers

logger = logging.getLogger(__name__)

JOB_META_FILENAME = "job_meta.json"

# Isolated vocal stem (key in a job's stem_audio) -> name of its video
# variant. The variant name is also its scratch directory under the job's
# cache directory and the "video_<name>" output key. "backing_vocals" is
# already the variant with the music and backing vocals but no lead, hence
# "backing_vocals_no_music" for the bare backing-vocal stem.
STEM_VIDEO_VARIANTS = {
    "audio_vocals_only": "vocals_only",
    "audio_lead_vocals_only": "lead_vocals_only",
}


def _normalize_image_to_png(src_path: str, dest_dir: str, name: str) -> str:
    """Re-saves an uploaded image (jpg/png/webp/whatever) as PNG.

    Works around a real bug in karaoke_gen.video_generator.VideoGenerator.
    _handle_existing_image(): it only produces the required companion ".jpg"
    output when the *input* extension isn't already ".jpg" - a .jpg input
    skips that branch entirely (no else-copy fallback), so
    KaraokeFinalise's later "Input file title_jpg not found" check fails.
    Confirmed by reading the method directly after a real job failed this
    way. Normalizing every upload to .png here sidesteps the bug for all
    three input formats uniformly, rather than special-casing just .jpg.
    """
    image = Image.open(src_path)
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGB")
    dest_path = os.path.join(dest_dir, f"{name}.png")
    image.save(dest_path)
    return dest_path


def _resolve_unique_dir_name(base_name: str, *existing_parents: str) -> str:
    """Picks base_name, or "base_name (2)", "(3)", ... on collision against
    any of the given parent directories.

    Resolved once, upfront, and reused for both the cache and output
    directories so they always correlate 1:1 by name (explicit user
    request, 2026-08-15) - replacing the old scheme where cache used the
    job's UUID and only the output directory got a human name. Safe as a
    plain exists-then-create check only because JobManager runs one job at
    a time (max_workers=1, see app/core/jobs.py).
    """
    name = base_name
    n = 2
    while any(os.path.exists(os.path.join(parent, name)) for parent in existing_parents):
        name = f"{base_name} ({n})"
        n += 1
    return name


def _consolidate_inputs_into_cache_dir(
    cache_job_dir: str,
    job_id: str,
    settings: Settings,
    audio_filepath: Optional[str],
    youtube_url: Optional[str],
    job_manager: JobManager,
) -> str:
    """Resolves the job's audio into cache_job_dir and returns its path.

    Explicit user request (2026-08-15): "keep everything I'd need to clean
    up or reprocess" in the same named directory - not scattered across a
    separate job-id-keyed upload_dir. A YouTube download already lands
    directly in cache_job_dir (nothing to move). An uploaded file starts in
    settings.upload_dir/<job_id>/ (saved there by the route handler, before
    this job's resolved directory name is known) and gets moved in here.

    Does NOT clean up upload_dir/<job_id>/ - the same directory also holds
    the (not-yet-processed-at-this-point) start/lyrics-background/end image
    uploads, if any. A real bug on the first live run: this function used to
    rmtree that directory right after moving the audio out, which deleted
    the images before _normalize_image_to_png() got a chance to read them
    ("[Errno 2] No such file or directory" on a real job). Cleanup now
    happens once, later in run_pipeline(), after every upload_dir/<job_id>/
    file has actually been consumed.
    """
    if audio_filepath is None:
        job_manager.set_stage(job_id, "downloading audio")
        audio_filepath = download_youtube_audio(youtube_url, cache_job_dir)
    else:
        dest = os.path.join(cache_job_dir, f"source{os.path.splitext(audio_filepath)[1]}")
        shutil.move(audio_filepath, dest)
        audio_filepath = dest

    return audio_filepath


def _stem_audio_from_separation(separation: dict) -> Dict[str, str]:
    """The isolated vocal files a separation run leaves behind, keyed by the
    output name they are offered under. Missing ones are left out.
    """
    stems: Dict[str, str] = {}
    all_vocals = separation.get("clean_instrumental", {}).get("vocals")
    if all_vocals:
        stems["audio_vocals_only"] = all_vocals
    for per_model in separation.get("backing_vocals", {}).values():
        if per_model.get("lead_vocals"):
            stems["audio_lead_vocals_only"] = per_model["lead_vocals"]
        if per_model.get("backing_vocals"):
            stems["audio_backing_vocals_only"] = per_model["backing_vocals"]
        break
    return stems


def _write_job_meta(cache_job_dir: str, **fields) -> None:
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    existing = {}
    if os.path.isfile(meta_path):
        with open(meta_path) as f:
            existing = json.load(f)
    existing.update(fields)
    with open(meta_path, "w") as f:
        json.dump(existing, f, indent=2)


def _read_job_meta(cache_job_dir: str) -> dict:
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        return {}
    with open(meta_path) as f:
        return json.load(f)


def _finalize_and_export(
    job_id: str,
    job_manager: JobManager,
    cache_job_dir: str,
    final_output_dir: str,
    base_name: str,
    styles: dict,
    audio_filepath: str,
    backing_vocals_audio: Optional[str],
    clean_instrumental: Optional[str],
    output_format: str,
    stem_audio: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Mux instrumental audio, encode final video(s)/CDG, copy the finished
    deliverables into final_output_dir. Shared by both a fresh run_pipeline()
    call and reprocess_job() - this is the expensive-but-not-as-expensive-as-
    transcription step that reprocessing re-runs, while transcription and
    separation stay cached.

    croonify-style three MP4 variants (explicit user request, 2026-08-15) -
    with vocals / backing vocals only / no vocals, each with title/end
    screens and lyrics overlay, not just raw audio-only downloads. Each
    variant is a separate KaraokeFinalise.process() run (it only supports
    one audio track per call) in its own subdirectory - KaraokeFinalise
    parses artist/title from its "(With Vocals)" input filename and derives
    all output filenames from that, so same-named runs in the same
    directory would overwrite each other; subdirectories avoid needing to
    rename anything. Shared inputs (the lyrics-overlay video, title/end
    screens) are hardlinked in, not copied - same filesystem, no reason to
    duplicate multi-hundred-MB files three times just to satisfy
    KaraokeFinalise's cwd-scanning input discovery.
    """
    job_manager.set_stage(job_id, "finalizing")

    want_mp4 = output_format in ("mp4", "both")
    want_cdg = output_format in ("cdg", "both")
    # Chosen when the job was created and kept in job_meta.json, so a reprocess,
    # realign or regenerate makes the same sizes. Jobs from before the choice
    # existed made both.
    resolution = _read_job_meta(cache_job_dir).get("output_resolution", "both")

    if want_mp4:
        finalize_jobs = [("with_vocals", audio_filepath)]
        if backing_vocals_audio:
            finalize_jobs.append(("backing_vocals", backing_vocals_audio))
        if clean_instrumental:
            finalize_jobs.append(("no_vocals", clean_instrumental))
        # A video for each isolated vocal file as well (explicit user request,
        # 2026-11-12: the separate files need video variants, as on croonify).
        # Each is one more full KaraokeFinalise encode.
        for stem_key, variant_key in STEM_VIDEO_VARIANTS.items():
            stem_path = (stem_audio or {}).get(stem_key)
            if stem_path and os.path.isfile(stem_path):
                finalize_jobs.append((variant_key, stem_path))
        # CDG piggybacks on whichever mp4 variant would be picked by
        # default (same preference order as the old select_instrumental()
        # helper) - avoids a fully redundant 4th KaraokeFinalise run (each
        # one re-encodes video regardless of whether CDG is requested) just
        # to get the CDG zip when "both" was requested.
        if backing_vocals_audio:
            cdg_variant_key = "backing_vocals"
        elif clean_instrumental:
            cdg_variant_key = "no_vocals"
        else:
            cdg_variant_key = "with_vocals"
    else:
        # CDG-only: still exactly one KaraokeFinalise run (it always encodes
        # video internally regardless of enable_cdg - confirmed by reading
        # karaoke_finalise.py, no way to skip that step), video output from
        # it just isn't exposed since it wasn't asked for.
        selected_instrumental = backing_vocals_audio or clean_instrumental or audio_filepath
        finalize_jobs = [("cdg_only", selected_instrumental)]
        cdg_variant_key = "cdg_only"

    outputs: Dict[str, str] = {}

    # The picture (title screen, lyrics video, end screen) is the same for
    # every variant, so it is encoded once and each variant only gets its own
    # audio. See app/core/video_master.py.
    picture_4k = picture_720p = None
    if want_mp4:
        picture_4k = os.path.join(cache_job_dir, f"{base_name} (Picture 4k).mp4") if resolution != "720p" else None
        picture_720p = os.path.join(cache_job_dir, f"{base_name} (Picture 720p).mp4") if resolution != "4k" else None
        build_picture(
            logger,
            title_mov=os.path.join(cache_job_dir, f"{base_name} (Title).mov"),
            lyrics_video=os.path.join(cache_job_dir, f"{base_name} (With Vocals).mkv"),
            end_mov=os.path.join(cache_job_dir, f"{base_name} (End).mov"),
            resolution=resolution,
            out_4k=picture_4k or "",
            out_720p=picture_720p or "",
        )

    # (Karaoke).lrc is only needed by the CDG step.
    shared_suffixes = ["(With Vocals).mkv", "(Title).mov", "(Title).jpg", "(End).mov", "(End).jpg", "(Karaoke).lrc"]

    for variant_key, variant_audio in finalize_jobs:
        variant_dir = os.path.join(cache_job_dir, variant_key)
        os.makedirs(variant_dir, exist_ok=True)

        if want_mp4 and variant_key != "cdg_only":
            out_4k = os.path.join(variant_dir, f"{base_name} (Final Karaoke Lossy 4k).mp4")
            out_720p = os.path.join(variant_dir, f"{base_name} (Final Karaoke Lossy 720p).mp4")
            mux_variant(
                logger,
                title_mov=os.path.join(cache_job_dir, f"{base_name} (Title).mov"),
                end_mov=os.path.join(cache_job_dir, f"{base_name} (End).mov"),
                audio=variant_audio,
                picture_4k=picture_4k,
                picture_720p=picture_720p,
                out_4k=out_4k,
                out_720p=out_720p,
            )
            if picture_4k:
                outputs[f"video_{variant_key}"] = out_4k
            if picture_720p:
                outputs[f"video_{variant_key}_720p"] = out_720p

        if want_cdg and variant_key == cdg_variant_key:
            for suffix in shared_suffixes:
                src = os.path.join(cache_job_dir, f"{base_name} {suffix}")
                dst = os.path.join(variant_dir, f"{base_name} {suffix}")
                if os.path.exists(src) and not os.path.exists(dst):
                    os.link(src, dst)
            cdg_zip = make_cdg_zip(logger, variant_dir, variant_audio, styles.get("cdg"))
            outputs["cdg_zip"] = os.path.join(variant_dir, cdg_zip)

    # Same three tracks, as instant audio-only downloads too (no extra
    # encode cost - these already exist from the separation step). Served
    # straight from cache, not copied into final_output_dir below - source
    # material, not "the karaoke bits" that directory is meant to hold.
    outputs["audio_with_vocals"] = audio_filepath
    if backing_vocals_audio:
        outputs["audio_with_backing_vocals"] = backing_vocals_audio
    if clean_instrumental:
        outputs["audio_no_vocals"] = clean_instrumental
    # The isolated vocal stems too (all vocals, lead only, backing only) -
    # explicit user request, 2026-11-12, to offer the separate files the way
    # croonify does. Also straight from cache; jobs from before this was
    # recorded in job_meta.json simply don't have them.
    for key, path in (stem_audio or {}).items():
        if path and os.path.isfile(path):
            outputs[key] = path

    # Copy just the finished karaoke deliverables (+ the corrected lyrics
    # text, explicit user request) into the human-named, Drive-facing
    # directory - not the dozens of working files that stay in
    # cache_job_dir. Every variant's KaraokeFinalise run derives the same
    # output filename from the same base_name (they don't know about each
    # other), so copying them into one shared directory as-is would
    # silently overwrite each other - disambiguated with a label suffix.
    variant_labels = {
        "video_with_vocals": "With Vocals",
        "video_with_vocals_720p": "With Vocals 720p",
        "video_backing_vocals": "Backing Vocals Only",
        "video_backing_vocals_720p": "Backing Vocals Only 720p",
        "video_no_vocals": "No Vocals",
        "video_no_vocals_720p": "No Vocals 720p",
        "video_vocals_only": "Vocals Only",
        "video_vocals_only_720p": "Vocals Only 720p",
        "video_lead_vocals_only": "Lead Vocals Only",
        "video_lead_vocals_only_720p": "Lead Vocals Only 720p",
        "video_backing_vocals_no_music": "Backing Vocals Only, No Music",
        "video_backing_vocals_no_music_720p": "Backing Vocals Only, No Music 720p",
        "cdg_zip": "CDG",
    }
    karaoke_output_keys = [k for k in outputs if k.startswith("video_") or k == "cdg_zip"]
    for key in karaoke_output_keys:
        ext = os.path.splitext(outputs[key])[1]
        dst = os.path.join(final_output_dir, f"{base_name} ({variant_labels[key]}){ext}")
        # cache_dir and output_dir are separate bind mounts (different
        # filesystems) - a real copy, not a hardlink like the shared-input
        # trick above. Overwrites on reprocess, which is the point.
        shutil.copy2(outputs[key], dst)
        outputs[key] = dst

    lyrics_src = os.path.join(cache_job_dir, f"{base_name} (Lyrics Corrected).txt")
    if os.path.isfile(lyrics_src):
        shutil.copy2(lyrics_src, os.path.join(final_output_dir, f"{base_name} (Lyrics Corrected).txt"))

    return outputs


def run_pipeline(
    job_id: str,
    settings: Settings,
    job_manager: JobManager,
    audio_filepath: Optional[str],
    youtube_url: Optional[str],
    artist: str,
    title: str,
    lyrics_text: str,
    output_format: str,
    start_image_path: Optional[str] = None,
    lyrics_background_image_path: Optional[str] = None,
    end_image_path: Optional[str] = None,
    intro_seconds: Optional[float] = None,
    end_seconds: Optional[float] = None,
    output_resolution: str = "4k",
) -> Dict[str, str]:
    """Runs one job end to end: transcription/timing, audio separation into
    the three croonify-style tracks (with vocals / with backing vocals / no
    vocals), title/end screens, and final video+CDG muxing.

    Lyrics come only from the user-pasted text (UserInputProvider), not from
    Genius/Spotify/etc lookups - matches the croonify.com-style "paste your
    own lyrics" flow. See CLAUDE.md for the full trace of how this pipeline
    was assembled from karaoke-gen's real (vs. broken) library APIs.

    Exactly one of audio_filepath/youtube_url is set - enforced in
    app/api/routes.py. When it's a URL, the download happens here (not in
    the route handler) so it runs on the background job worker rather than
    blocking the HTTP request.
    """
    base_name = f"{sanitize_filename(artist)} - {sanitize_filename(title)}"
    enable_vaapi_for_lyrics_video()
    install_page_layout()
    set_verses(lyrics_text)

    # Working/intermediate files (transcription artifacts, separated stems,
    # title/end screens, per-variant KaraokeFinalise scratch dirs, lossless
    # masters we don't expose, job_meta.json) live under cache_dir, named
    # the same as the eventual output directory - explicit user request,
    # 2026-08-15 - so cache and output correlate 1:1 and a "reprocess" tab
    # can find everything needed by name. Resolved once, upfront, checking
    # for collisions against both the cache and output roots, and reused
    # for the output directory later - not two independent collision checks
    # that could disagree.
    jobs_cache_root = os.path.join(settings.cache_dir, "jobs")
    os.makedirs(jobs_cache_root, exist_ok=True)
    resolved_name = _resolve_unique_dir_name(base_name, jobs_cache_root, settings.output_dir)
    cache_job_dir = os.path.join(jobs_cache_root, resolved_name)
    os.makedirs(cache_job_dir)

    audio_filepath = _consolidate_inputs_into_cache_dir(
        cache_job_dir, job_id, settings, audio_filepath, youtube_url, job_manager
    )

    # Per-job styles: start with the shared defaults, override with any
    # custom images the user uploaded for this job (explicit user request,
    # 2026-08-15 - "so I can make it stand out"). karaoke-gen already
    # supports all three (intro.existing_image, karaoke.background_image,
    # end.existing_image are read directly by VideoGenerator/video.py) -
    # nothing to add there, just needed a per-job styles file instead of the
    # one shared settings.styles_json, since different jobs may want
    # different images. Written to cache_job_dir, not the Drive-facing
    # output dir - it's a working file, not a deliverable.
    with open(settings.styles_json) as f:
        styles = json.load(f)
    if start_image_path:
        styles["intro"]["existing_image"] = _normalize_image_to_png(start_image_path, cache_job_dir, "start_image")
    if lyrics_background_image_path:
        styles["karaoke"]["background_image"] = _normalize_image_to_png(
            lyrics_background_image_path, cache_job_dir, "lyrics_background_image"
        )
    if end_image_path:
        styles["end"]["existing_image"] = _normalize_image_to_png(end_image_path, cache_job_dir, "end_image")
    # Seconds of silence on the title and end screens: those clips are silent
    # video, so their length is the silence before and after the song.
    if intro_seconds is not None:
        styles["intro"]["video_duration"] = intro_seconds
    if end_seconds is not None:
        styles["end"]["video_duration"] = end_seconds
    _write_job_meta(cache_job_dir, output_resolution=output_resolution)
    job_styles_json = os.path.join(cache_job_dir, "styles.json")
    with open(job_styles_json, "w") as f:
        json.dump(styles, f)

    # Every upload_dir/<job_id>/ file (audio, moved earlier; any of the
    # three images, normalized just above) has now actually been consumed -
    # safe to clean up. upload_dir is purely transient staging; nothing
    # after this point should read from it again.
    job_upload_dir = os.path.join(settings.upload_dir, job_id)
    if os.path.isdir(job_upload_dir):
        shutil.rmtree(job_upload_dir, ignore_errors=True)

    _write_job_meta(
        cache_job_dir,
        artist=artist,
        title=title,
        base_name=base_name,
        created_at=datetime.now(timezone.utc).isoformat(),
    )

    # --- 1. Audio separation: the three croonify-style tracks ---
    # Runs before transcription (it used to run after) so Whisper can listen
    # to the isolated lead vocal instead of the full mix - see
    # settings.whisper_audio. Nothing here depends on the transcription.
    job_manager.set_stage(job_id, "separating audio")
    separation = separate_audio(
        logger=logger,
        cache_dir=settings.cache_dir,
        audio_filepath=audio_filepath,
        base_name=base_name,
        track_output_dir=cache_job_dir,
    )
    combined = separation.get("combined_instrumentals", {})
    backing_vocals_audio = next(iter(combined.values())) if combined else None
    clean_instrumental = separation.get("clean_instrumental", {}).get("instrumental")
    if not backing_vocals_audio and not clean_instrumental:
        raise RuntimeError("Audio separation did not produce an instrumental track")

    stem_audio = _stem_audio_from_separation(separation)

    _write_job_meta(
        cache_job_dir,
        audio_filepath=audio_filepath,
        backing_vocals_audio=backing_vocals_audio,
        clean_instrumental=clean_instrumental,
        stem_audio=stem_audio,
    )

    # What Whisper listens to. LyricsTranscriber itself must keep the original
    # track (it renders the lyrics video against it), so a stem is passed to
    # our own transcriber as an override. Falls back to the full mix when the
    # stem is missing or karaoke-gen's own Whisper is in use.
    whisper_audio_override = None
    if settings.whisper_audio == "lead_vocals":
        whisper_audio_override = stem_audio.get("audio_lead_vocals_only") or stem_audio.get("audio_vocals_only")
    elif settings.whisper_audio == "vocals":
        whisper_audio_override = stem_audio.get("audio_vocals_only")

    # --- 2. Lyrics timing: transcription + correction against pasted lyrics ---
    output_config = OutputConfig(
        output_styles_json=job_styles_json,
        output_dir=cache_job_dir,
        cache_dir=settings.cache_dir,
        fetch_lyrics=True,
        run_transcription=True,
        run_correction=True,
        enable_review=False,
        generate_plain_text=True,
        generate_lrc=True,
        generate_cdg=False,  # CDG is produced by KaraokeFinalise below, not here
        render_video=True,   # Produces the "(With Vocals)" reference video KaraokeFinalise needs
        add_countdown=False,
        # VideoGenerator's title/end screens are hardcoded to 4K (3840x2160,
        # see app/core/screens.py) - the karaoke video must match or
        # KaraokeFinalise's final ffmpeg concat fails ("Reinit context" /
        # exit 234, confirmed by running it: the default here is "360p").
        video_resolution="4k",
    )
    transcriber_config = TranscriberConfig(
        enable_local_whisper=True,
        local_whisper_model_size=settings.whisper_model_size,
        local_whisper_device=os.getenv("WHISPER_DEVICE"),
    )
    lyrics_providers = {
        "user_input": UserInputProvider(
            lyrics_text=lyrics_text,
            source_name="user_input",
            metadata={"title": title, "artist": artist},
        )
    }
    # faster-whisper prompted with the pasted lyrics, or None to fall back to
    # karaoke-gen's own local Whisper (configured by transcriber_config above).
    # Alignment listens to all the vocals: the lead/backing split moves group
    # choruses out of the lead stem, which squashed them.
    transcribers = build_transcribers(
        settings,
        lyrics_text,
        audio_override=whisper_audio_override,
        align_audio=stem_audio.get("audio_vocals_only"),
    )

    job_manager.set_stage(job_id, "transcribing")
    controller = LyricsTranscriber(
        audio_filepath=audio_filepath,
        artist=artist,
        title=title,
        transcriber_config=transcriber_config,
        lyrics_config=LyricsConfig(),
        output_config=output_config,
        lyrics_providers=lyrics_providers,
        transcribers=transcribers,
        # Explicit user request, 2026-08-15: "the lyrics file or typed lyrics
        # should be the source of truth" - karaoke-gen's own LyricsCorrector
        # builds final output from the transcription, only patching in
        # reference words it can confidently match; anything transcribed
        # that doesn't match (including whisper mishearing an instrumental
        # section as vocals) survives untouched into the final lyrics. This
        # builds output from the reference text instead, using the same
        # anchor-matching machinery only for timing. See
        # app/core/reference_first_corrector.py for the full rationale.
        corrector=ReferenceFirstCorrector(
            cache_dir=settings.cache_dir, logger=logging.getLogger("sinnamon_karaoke.correction")
        ),
    )
    # The `corrector=` kwarg above is NOT enough on its own - controller.py's
    # correct_lyrics() ignores self.corrector and always builds its own
    # internal LyricsCorrector for the real correction call (confirmed by
    # reading that method directly). This override actually makes the
    # injected ReferenceFirstCorrector run. See
    # app/core/reference_first_corrector.py:build_correct_lyrics_override.
    controller.correct_lyrics = build_correct_lyrics_override(controller)

    # No mid-job review step: process() still calls the library's own
    # _run_review(), which does nothing with enable_review=False (set above).
    # Lyrics are reviewed in the form before submitting, and timing is
    # corrected afterwards in the "Align lines" editor.

    result = controller.process()

    if not result.video_filepath:
        raise RuntimeError("Transcription did not produce a (With Vocals) reference video - cannot finalize")

    # KaraokeFinalise finds its inputs by scanning its cwd for files ending in
    # these exact suffixes - copy our outputs to those names if they differ.
    with_vocals_path = os.path.join(cache_job_dir, f"{base_name} (With Vocals).mkv")
    if os.path.abspath(result.video_filepath) != os.path.abspath(with_vocals_path):
        shutil.copy2(result.video_filepath, with_vocals_path)

    # --- 3. Title/end screens (required by KaraokeFinalise's video path) ---
    job_manager.set_stage(job_id, "generating title/end screens")
    generate_title_and_end_screens(
        logger=controller.logger,
        styles=styles,
        artist=artist,
        title=title,
        base_name=base_name,
        track_output_dir=cache_job_dir,
    )

    # --- 4/5. Finalize + copy deliverables to the Drive-facing output dir ---
    final_output_dir = os.path.join(settings.output_dir, resolved_name)
    os.makedirs(final_output_dir)
    outputs = _finalize_and_export(
        job_id=job_id,
        job_manager=job_manager,
        cache_job_dir=cache_job_dir,
        final_output_dir=final_output_dir,
        base_name=base_name,
        styles=styles,
        audio_filepath=audio_filepath,
        backing_vocals_audio=backing_vocals_audio,
        clean_instrumental=clean_instrumental,
        output_format=output_format,
        stem_audio=stem_audio,
    )

    _write_job_meta(cache_job_dir, output_format=output_format)

    return outputs


def reprocess_job(
    job_id: str,
    settings: Settings,
    job_manager: JobManager,
    cache_job_name: str,
    output_format: str,
    start_image_path: Optional[str] = None,
    end_image_path: Optional[str] = None,
) -> Dict[str, str]:
    """Re-runs title/end screens + finalize/export only, reusing a previous
    job's cached audio, separation, transcription, and lyrics-overlay video.

    Explicit user request (2026-08-15): avoid redoing the expensive steps
    (whisper transcription, audio separation) just to tweak start/end
    images or generate an additional output_format. Does NOT support
    changing the lyrics background image - that's baked into the cached
    "(With Vocals)" video during the original run's transcription/render
    step, which this does not repeat; changing it requires a genuinely new
    job.
    """
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", cache_job_name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise RuntimeError(f"No reprocessable job found named '{cache_job_name}' (missing {JOB_META_FILENAME})")
    with open(meta_path) as f:
        meta = json.load(f)

    artist, title, base_name = meta["artist"], meta["title"], meta["base_name"]
    audio_filepath = meta["audio_filepath"]
    backing_vocals_audio = meta.get("backing_vocals_audio")
    clean_instrumental = meta.get("clean_instrumental")
    stem_audio = meta.get("stem_audio")

    styles_path = os.path.join(cache_job_dir, "styles.json")
    with open(styles_path) as f:
        styles = json.load(f)
    if start_image_path:
        styles["intro"]["existing_image"] = _normalize_image_to_png(start_image_path, cache_job_dir, "start_image")
    if end_image_path:
        styles["end"]["existing_image"] = _normalize_image_to_png(end_image_path, cache_job_dir, "end_image")
    with open(styles_path, "w") as f:
        json.dump(styles, f)

    if start_image_path or end_image_path:
        job_upload_dir = os.path.join(settings.upload_dir, job_id)
        if os.path.isdir(job_upload_dir):
            shutil.rmtree(job_upload_dir, ignore_errors=True)

    job_manager.set_stage(job_id, "generating title/end screens")
    generate_title_and_end_screens(
        logger=logger,
        styles=styles,
        artist=artist,
        title=title,
        base_name=base_name,
        track_output_dir=cache_job_dir,
    )

    final_output_dir = os.path.join(settings.output_dir, cache_job_name)
    os.makedirs(final_output_dir, exist_ok=True)  # reprocessing reuses/overwrites the original run's output dir
    outputs = _finalize_and_export(
        job_id=job_id,
        job_manager=job_manager,
        cache_job_dir=cache_job_dir,
        final_output_dir=final_output_dir,
        base_name=base_name,
        styles=styles,
        audio_filepath=audio_filepath,
        backing_vocals_audio=backing_vocals_audio,
        clean_instrumental=clean_instrumental,
        output_format=output_format,
        stem_audio=stem_audio,
    )

    _write_job_meta(
        cache_job_dir,
        output_format=output_format,
        reprocessed_at=datetime.now(timezone.utc).isoformat(),
    )

    return outputs


def realign_job(
    job_id: str,
    settings: Settings,
    job_manager: JobManager,
    cache_job_name: str,
    offset_seconds: float,
    output_format: str,
) -> Dict[str, str]:
    """Shifts the cached lyric timing by a fixed offset and regenerates the
    lyrics-overlay video + finalized deliverables - explicit user request,
    2026-08-15: whisper's alignment sometimes has the very start of the
    lyrics land slightly before the vocals actually begin, even when the
    rest of the song stays well-aligned. This fixes exactly that without
    touching transcription (the words/text are already correct) or
    separation (audio, unaffected by timing).

    offset_seconds is the *total* offset from the original, never-shifted
    timing, not a delta from wherever it currently sits - repeated calls
    (nudge, listen, nudge again) always shift from a preserved pristine copy
    of the original .ass rather than compounding floating-point drift onto
    an already-shifted file, and offset_seconds=0 cleanly resets to the
    original.

    A uniform shift is correct here specifically because ASS \\k/\\kf
    karaoke-highlight values are durations relative to each line's own
    Start time, not absolute timestamps (see app/core/ass_timing.py) - only
    the Dialogue lines' Start/End move, nothing inside the text needs
    touching.
    """
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", cache_job_name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise RuntimeError(f"No realignable job found named '{cache_job_name}' (missing {JOB_META_FILENAME})")
    with open(meta_path) as f:
        meta = json.load(f)

    base_name = meta["base_name"]
    ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke).ass")
    original_ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke) (Original).ass")
    if not os.path.isfile(ass_path):
        raise RuntimeError(f"No cached lyric timing found for '{cache_job_name}' - cannot realign")
    if not os.path.isfile(original_ass_path):
        shutil.copy2(ass_path, original_ass_path)

    job_manager.set_stage(job_id, "shifting lyric timing")
    shift_ass_file(original_ass_path, ass_path, offset_seconds)

    outputs = _regenerate_lyrics_video_and_export(
        job_id=job_id,
        settings=settings,
        job_manager=job_manager,
        cache_job_name=cache_job_name,
        output_format=output_format,
    )

    _write_job_meta(
        cache_job_dir,
        offset_seconds=offset_seconds,
        realigned_at=datetime.now(timezone.utc).isoformat(),
    )

    return outputs


def _regenerate_lyrics_video_and_export(
    job_id: str,
    settings: Settings,
    job_manager: JobManager,
    cache_job_name: str,
    output_format: str,
) -> Dict[str, str]:
    """Re-renders the lyrics-overlay video from whatever the working
    (Karaoke).ass currently contains, then finalizes/exports - the shared
    tail used by both realign_job() (after a uniform shift) and
    regenerate_job() (after one or more per-line edit_line_timing() calls).
    Does not touch transcription, separation, or title/end screens.
    """
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", cache_job_name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    with open(meta_path) as f:
        meta = json.load(f)

    base_name = meta["base_name"]
    audio_filepath = meta["audio_filepath"]
    backing_vocals_audio = meta.get("backing_vocals_audio")
    clean_instrumental = meta.get("clean_instrumental")
    stem_audio = meta.get("stem_audio")
    ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke).ass")

    with open(os.path.join(cache_job_dir, "styles.json")) as f:
        styles = json.load(f)

    job_manager.set_stage(job_id, "re-rendering lyrics video")
    enable_vaapi_for_lyrics_video()
    video_gen = VideoGenerator(
        output_dir=cache_job_dir,
        cache_dir=settings.cache_dir,
        video_resolution=(3840, 2160),
        styles=styles,
        logger=logger,
    )
    # Writes directly to cache_job_dir/"{base_name} (With Vocals).mkv" - same
    # path _finalize_and_export()'s variant loop expects. Existing hardlinks
    # to the *old* content in each variant subdir won't pick up this new
    # content on their own (a hardlink follows the inode; whether writing
    # "in place" reuses it isn't something to rely on) - remove them so
    # fresh links get created below.
    video_gen.generate_video(ass_path=ass_path, audio_path=audio_filepath, output_prefix=base_name)

    # The CDG is generated from (Karaoke).lrc, which was written once at
    # transcription time and knows nothing about edits made to the .ass since.
    # Rebuild it from the .ass so a regenerated CDG gets the edited timing
    # too. The first time, keep the original aside: it supplies the text and
    # line breaks, and only the times are replaced.
    lrc_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke).lrc")
    original_lrc_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke) (Original).lrc")
    if os.path.isfile(lrc_path):
        if not os.path.isfile(original_lrc_path):
            shutil.copy2(lrc_path, original_lrc_path)
        ass_to_lrc(ass_path, lrc_path, structure_lrc_path=original_lrc_path)

    # KaraokeFinalise does not rebuild a CDG it already finds: if a variant
    # directory still holds (Karaoke).cdg and (Karaoke).mp3 from the last
    # run, it just zips those again (confirmed by a regenerate that produced
    # a byte-identical CDG after a timing edit). Remove them, and the .toml
    # they were composed from, so the CDG is generated from the new .lrc.
    stale_suffixes = (
        "(With Vocals).mkv",
        "(Karaoke).lrc",
        "(Karaoke).cdg",
        "(Karaoke).mp3",
        "(Karaoke).toml",
        "(Final Karaoke CDG).zip",
    )
    for variant_key in ("with_vocals", "backing_vocals", "no_vocals", "cdg_only", *STEM_VIDEO_VARIANTS.values()):
        for suffix in stale_suffixes:
            stale = os.path.join(cache_job_dir, variant_key, f"{base_name} {suffix}")
            if os.path.isfile(stale):
                os.remove(stale)

    final_output_dir = os.path.join(settings.output_dir, cache_job_name)
    os.makedirs(final_output_dir, exist_ok=True)
    outputs = _finalize_and_export(
        job_id=job_id,
        job_manager=job_manager,
        cache_job_dir=cache_job_dir,
        final_output_dir=final_output_dir,
        base_name=base_name,
        styles=styles,
        audio_filepath=audio_filepath,
        backing_vocals_audio=backing_vocals_audio,
        clean_instrumental=clean_instrumental,
        output_format=output_format,
        stem_audio=stem_audio,
    )

    _write_job_meta(cache_job_dir, output_format=output_format)

    return outputs


def edit_line_timing(
    cache_job_name: str, settings: Settings, line_index: int, new_start: float, new_end: float
) -> None:
    """Rescales one lyric line's timing in the cached working .ass file -
    the per-line waveform editor's save action. Fast/synchronous, no video
    regeneration (that's the separate explicit regenerate_job() step, so
    multiple line edits can accumulate before re-rendering).
    """
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", cache_job_name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise RuntimeError(f"No editable job found named '{cache_job_name}' (missing {JOB_META_FILENAME})")
    with open(meta_path) as f:
        meta = json.load(f)

    base_name = meta["base_name"]
    ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke).ass")
    original_ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke) (Original).ass")
    if not os.path.isfile(ass_path):
        raise RuntimeError(f"No cached lyric timing found for '{cache_job_name}' - cannot edit")
    if not os.path.isfile(original_ass_path):
        shutil.copy2(ass_path, original_ass_path)

    rescale_line(ass_path, ass_path, line_index, new_start, new_end)


def edit_word_timing(cache_job_name: str, settings: Settings, line_index: int, boundaries: List[float]) -> None:
    """Saves explicit per-word boundaries (absolute seconds, length =
    word-count + 1) for one line - the fix for trailing words whose \\k
    highlight duration gets stretched out past when the vocals actually
    stop (explicit user request, 2026-08-16, after the per-line rescale
    tool above turned out to still exhibit that: proportional rescaling
    keeps every word's *relative* share of the line, it doesn't let a
    single trailing word end early). boundaries[0] must equal the line's
    own Start (word 0 always starts there). See
    app/core/ass_timing.py:set_line_word_boundaries for why the last
    boundary is allowed to fall short of the line's End.
    """
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", cache_job_name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise RuntimeError(f"No editable job found named '{cache_job_name}' (missing {JOB_META_FILENAME})")
    with open(meta_path) as f:
        meta = json.load(f)

    base_name = meta["base_name"]
    ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke).ass")
    original_ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke) (Original).ass")
    if not os.path.isfile(ass_path):
        raise RuntimeError(f"No cached lyric timing found for '{cache_job_name}' - cannot edit")
    if not os.path.isfile(original_ass_path):
        shutil.copy2(ass_path, original_ass_path)

    lines = parse_ass_lines(ass_path)
    if line_index < 0 or line_index >= len(lines):
        raise RuntimeError(f"No line at index {line_index}")
    line_start = lines[line_index]["start"]
    boundaries_cs = [round((b - line_start) * 100) for b in boundaries]

    set_line_word_boundaries(ass_path, ass_path, line_index, boundaries_cs)


def edit_lines_timing(cache_job_name: str, settings: Settings, edits: List[dict]) -> None:
    """Saves the timing editor's changes: for each edited line its Start, End
    and word boundaries together. The first save keeps a copy of the original
    .ass; nothing is rendered until regenerate_job().
    """
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", cache_job_name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise RuntimeError(f"No editable job found named '{cache_job_name}' (missing {JOB_META_FILENAME})")
    with open(meta_path) as f:
        meta = json.load(f)

    base_name = meta["base_name"]
    ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke).ass")
    original_ass_path = os.path.join(cache_job_dir, f"{base_name} (Karaoke) (Original).ass")
    if not os.path.isfile(ass_path):
        raise RuntimeError(f"No cached lyric timing found for '{cache_job_name}' - cannot edit")
    if not os.path.isfile(original_ass_path):
        shutil.copy2(ass_path, original_ass_path)

    for edit in edits:
        set_line_timing(ass_path, ass_path, edit["index"], edit["start"], edit["end"], edit["words"])


def regenerate_job(
    job_id: str, settings: Settings, job_manager: JobManager, cache_job_name: str, output_format: str
) -> Dict[str, str]:
    """Re-renders video/CDG from whatever the working .ass currently
    contains, after one or more edit_line_timing() calls. Does not shift or
    rescale anything itself - see _regenerate_lyrics_video_and_export().
    """
    cache_job_dir = os.path.join(settings.cache_dir, "jobs", cache_job_name)
    meta_path = os.path.join(cache_job_dir, JOB_META_FILENAME)
    if not os.path.isfile(meta_path):
        raise RuntimeError(f"No regenerable job found named '{cache_job_name}' (missing {JOB_META_FILENAME})")

    return _regenerate_lyrics_video_and_export(
        job_id=job_id,
        settings=settings,
        job_manager=job_manager,
        cache_job_name=cache_job_name,
        output_format=output_format,
    )
