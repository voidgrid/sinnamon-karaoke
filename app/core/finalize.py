import os
from typing import Any, Dict, Optional

from karaoke_gen.karaoke_finalise.karaoke_finalise import KaraokeFinalise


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

    finalise = KaraokeFinalise(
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
