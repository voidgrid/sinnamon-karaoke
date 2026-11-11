import logging
from typing import Optional, Tuple

import lyricsgenius
from karaoke_gen.lyrics_transcriber.lyrics.base_lyrics_provider import LyricsProviderConfig
from karaoke_gen.lyrics_transcriber.lyrics.lrclib import LRCLIBProvider
from karaoke_gen.lyrics_transcriber.lyrics.musixmatch import MusixmatchProvider

from app.config import Settings

logger = logging.getLogger(__name__)


# Genius's search is fuzzy and occasionally matches something completely
# unrelated that happens to be tagged as a "song" on their platform (Genius
# annotates all sorts of text, not just lyrics) - confirmed by a real search
# returning a 123,000-character SCP Foundation wiki index instead of lyrics.
# karaoke-gen's own GeniusProvider guards against this with a 3000-char cap
# ("typical songs are 1000-4000 chars"); reproducing that same sanity check
# here since bypassing GeniusProvider (see _fetch_genius) means we lost it.
# Looser than karaoke-gen's 3000 to tolerate longer songs, but still well
# below "obviously not lyrics" territory.
_MAX_PLAUSIBLE_LYRICS_LENGTH = 8000


def _fetch_genius(artist: str, title: str, token: str) -> Optional[str]:
    """Calls lyricsgenius directly rather than going through karaoke-gen's own
    GeniusProvider wrapper - that wrapper passes a `verbose` kwarg to
    lyricsgenius.Genius() that the installed lyricsgenius version (3.12.2) no
    longer accepts (`TypeError: Genius.__init__() got an unexpected keyword
    argument 'verbose'`, confirmed by a real 500 on the first live Genius
    search on Idoru). karaoke-gen pins lyricsgenius loosely enough that this
    can drift out of sync again, so going straight to the library sidesteps
    being hostage to karaoke-gen's wrapper staying compatible with whatever
    lyricsgenius version actually gets resolved.
    """
    client = lyricsgenius.Genius(
        token,
        remove_section_headers=True,
        skip_non_songs=True,
        timeout=10,
        retries=3,
        sleep_time=1,
    )
    song = client.search_song(title, artist)
    if not song or not song.lyrics:
        return None
    if len(song.lyrics) > _MAX_PLAUSIBLE_LYRICS_LENGTH:
        logger.warning(
            f"Genius match for {artist} - {title} was {len(song.lyrics)} chars - "
            "almost certainly a bad match, not real lyrics. Discarding."
        )
        return None
    return song.lyrics


def search_lyrics(artist: str, title: str, settings: Settings) -> Tuple[str, str]:
    """Tries lyrics providers in order, returns the first hit as
    (text, source_name).

    Genius goes through lyricsgenius directly (see _fetch_genius). LRCLib and
    Musixmatch go through karaoke-gen's own bundled provider classes
    (karaoke-gen ships Genius/LRCLib/Musixmatch/Spotify support natively) -
    not scrapers we wrote. LRCLib needs no credentials at all (free,
    community-run) so it always runs; Genius/Musixmatch are skipped entirely
    when their credentials aren't configured, rather than making a doomed API
    call.

    Order: Genius first when available (generally the most complete/accurate
    lyrics), then LRCLib (free fallback, decent for obscure tracks since it's
    crowdsourced rather than curated), then Musixmatch last (needs a paid-tier
    RapidAPI key for most songs in practice).

    Like every other lyrics source in this app, the result is meant to be
    reviewed/edited in the UI before submission, not trusted blindly - these
    providers can still return incomplete lyrics (BaseLyricsProvider caps
    LRCLib/Musixmatch results at 3000 chars) or, same as any source, not
    fully spell out a repeated chorus.
    """
    if settings.genius_api_token:
        try:
            text = _fetch_genius(artist, title, settings.genius_api_token)
        except Exception:
            logger.exception(f"Genius lookup failed for {artist} - {title}")
        else:
            if text:
                return text, "genius"

    config = LyricsProviderConfig(rapidapi_key=settings.rapidapi_key or None, cache_dir=settings.cache_dir)
    providers = [("lrclib", LRCLIBProvider(config, logger))]
    if settings.rapidapi_key:
        providers.append(("musixmatch", MusixmatchProvider(config, logger)))

    for name, provider in providers:
        try:
            result = provider.fetch_lyrics(artist, title)
        except Exception:
            logger.exception(f"Lyrics provider {name} failed for {artist} - {title}")
            continue
        if result:
            return result.get_full_text(), name

    raise LookupError(f"No lyrics found for '{artist} - {title}' from any configured provider")
