import os
from typing import Any, Dict

from karaoke_gen.karaoke_finalise.karaoke_finalise import KaraokeFinalise


def make_cdg_zip(
    logger,
    track_output_dir: str,
    selected_instrumental_file: str,
    cdg_styles: Dict[str, Any],
) -> str:
    """Builds the CDG+MP3 zip with KaraokeFinalise and nothing else.

    The finished MP4s are made by app/core/video_master.py; KaraokeFinalise's
    own video encodes are never run (they would repeat the same picture work
    for every variant). Its CDG step needs the same inputs process() gives it,
    so this follows the first half of its process() and stops after the zip.

    KaraokeFinalise is directory-convention-based: it expects the track's
    output directory as cwd and finds its inputs ("(With Vocals).mkv",
    "(Title).mov", "(Karaoke).lrc") by scanning it. os.chdir() is
    process-global, so this is only safe because JobManager runs one job at a
    time (max_workers=1, see app/core/jobs.py) - revisit if that changes.

    cdg_styles is required (KaraokeFinalise raises "CDG styles configuration
    is required" otherwise) - confirmed by an actual failed run.
    """
    if not cdg_styles:
        raise ValueError("cdg_styles is required to make a CDG")

    finalise = KaraokeFinalise(
        logger=logger,
        non_interactive=True,
        server_side_mode=True,
        enable_cdg=True,
        enable_txt=False,
        selected_instrumental_file=selected_instrumental_file,
        instrumental_format="flac",
        cdg_styles=cdg_styles,
    )

    original_cwd = os.getcwd()
    try:
        os.chdir(track_output_dir)
        finalise.validate_input_parameters_for_features()
        with_vocals_file = finalise.find_with_vocals_file()
        base_name, artist, title = finalise.get_names_from_withvocals(with_vocals_file)
        input_files = finalise.check_input_files_exist(base_name, with_vocals_file, selected_instrumental_file)
        output_files = finalise.prepare_output_filenames(base_name)
        finalise.create_cdg_zip_file(input_files, output_files, artist, title)
        return output_files["final_karaoke_cdg_zip"]
    finally:
        os.chdir(original_cwd)
