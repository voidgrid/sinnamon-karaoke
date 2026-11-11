import os
from typing import Any, Dict

from karaoke_gen.video_generator import VideoGenerator


def generate_title_and_end_screens(
    logger, styles: Dict[str, Any], artist: str, title: str, base_name: str, track_output_dir: str
) -> None:
    """Generates the "(Title).mov"/"(End).mov" files KaraokeFinalise requires
    when rendering a full video. These are a separate step from the lyrics
    transcription's own "(With Vocals)" video - not produced by
    LyricsTranscriber.process() at all.

    Note: karaoke_gen.pipeline.stages.screens.ScreensStage exists but calls a
    VideoGenerator API (generate_title_screen/generate_end_screen, kwarg-based
    constructor) that doesn't exist on the real class - confirmed broken by
    direct introspection of the installed package. Call the real
    create_title_video/create_end_video methods directly instead.
    """
    video_gen = VideoGenerator(
        logger=logger,
        ffmpeg_base_command="ffmpeg -y -hide_banner -nostats -loglevel error",
        render_bounding_boxes=False,
        # _create_video_from_image always reads back "{noext}.png" regardless of
        # these flags - it's only actually written to disk when output_png=True.
        # Confirmed by reading _save_output_files/_create_video_from_image directly
        # after this exact mismatch caused "No such file" on the first real run.
        output_png=True,
        output_jpg=True,
    )

    intro_style = styles.get("intro", {})
    video_gen.create_title_video(
        artist=artist,
        title=title,
        format=intro_style,
        output_image_filepath_noext=os.path.join(track_output_dir, f"{base_name} (Title)"),
        output_video_filepath=os.path.join(track_output_dir, f"{base_name} (Title).mov"),
        existing_title_image=intro_style.get("existing_image"),
        intro_video_duration=intro_style.get("video_duration", 3),
    )

    end_style = styles.get("end", {})
    video_gen.create_end_video(
        artist=artist,
        title=title,
        format=end_style,
        output_image_filepath_noext=os.path.join(track_output_dir, f"{base_name} (End)"),
        output_video_filepath=os.path.join(track_output_dir, f"{base_name} (End).mov"),
        existing_end_image=end_style.get("existing_image"),
        end_video_duration=end_style.get("video_duration", 3),
    )
