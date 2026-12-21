import bisect
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from karaoke_gen.lyrics_transcriber.correction.anchor_sequence import AnchorSequenceFinder
from karaoke_gen.lyrics_transcriber.types import CorrectionResult, LyricsData, LyricsSegment, TranscriptionResult, Word


def _bare(word: str) -> str:
    return "".join(ch for ch in word.lower() if ch.isalnum())


def _interpolate_missing_times(
    ordered_word_ids: List[str],
    timing: Dict[str, Tuple[float, float]],
    fallback_start: float,
    fallback_end: float,
) -> Dict[str, Tuple[float, float]]:
    """Fills in (start, end) for every id in ordered_word_ids, linearly
    interpolating across the nearest anchored neighbors for ids missing from
    `timing` (before the first anchor, between two anchors, after the last
    anchor, or - degenerate case - no anchors matched at all).
    """
    result = dict(timing)
    known_indices = [i for i, wid in enumerate(ordered_word_ids) if wid in timing]

    if not known_indices:
        n = len(ordered_word_ids) or 1
        span = fallback_end - fallback_start
        for i, wid in enumerate(ordered_word_ids):
            result[wid] = (fallback_start + span * i / n, fallback_start + span * (i + 1) / n)
        return result

    first_idx = known_indices[0]
    first_start = timing[ordered_word_ids[first_idx]][0]
    span = first_start - fallback_start
    for i in range(first_idx):
        result[ordered_word_ids[i]] = (
            fallback_start + span * i / (first_idx + 1),
            fallback_start + span * (i + 1) / (first_idx + 1),
        )

    for a, b in zip(known_indices, known_indices[1:]):
        gap_words = b - a - 1
        if gap_words <= 0:
            continue
        t_a_end = timing[ordered_word_ids[a]][1]
        t_b_start = timing[ordered_word_ids[b]][0]
        span = t_b_start - t_a_end
        for k in range(1, gap_words + 1):
            idx = a + k
            result[ordered_word_ids[idx]] = (
                t_a_end + span * (k - 1) / gap_words,
                t_a_end + span * k / gap_words,
            )

    last_idx = known_indices[-1]
    last_end = timing[ordered_word_ids[last_idx]][1]
    remaining = len(ordered_word_ids) - last_idx - 1
    if remaining > 0:
        span = fallback_end - last_end
        for i in range(remaining):
            idx = last_idx + 1 + i
            result[ordered_word_ids[idx]] = (
                last_end + span * i / remaining,
                last_end + span * (i + 1) / remaining,
            )

    return result


def _drop_out_of_order_times(
    ordered_word_ids: List[str], timing: Dict[str, Tuple[float, float]]
) -> Tuple[Dict[str, Tuple[float, float]], int]:
    """Keeps only the matched words whose times run forwards, and returns
    them with the number dropped.

    The pasted lyrics are in the order they are sung, so a later word can
    never start before an earlier one. A match that breaks that is a wrong
    match: a repeated line tied to the wrong repeat, or to something Whisper
    invented (a real song, 2026-11-12: Whisper added one chorus line at the
    very end of the track, the first chorus was tied to it, and karaoke-gen
    then treated the 133 seconds before it as an instrumental and dropped
    every line in between).

    The words kept are the largest set that is in non-decreasing start
    order (longest non-decreasing subsequence), so one stray run of words is
    discarded rather than everything after it. Dropped words are timed by
    interpolation between their neighbours, like any other unmatched word.
    """
    matched = [wid for wid in ordered_word_ids if wid in timing]
    if len(matched) < 2:
        return dict(timing), 0

    starts = [timing[wid][0] for wid in matched]
    tails: List[float] = []  # tails[k]: smallest last start of a kept run of length k + 1
    tail_index: List[int] = []  # position in `matched` of that last word
    previous: List[int] = [-1] * len(matched)
    for i, start in enumerate(starts):
        k = bisect.bisect_right(tails, start)
        previous[i] = tail_index[k - 1] if k > 0 else -1
        if k == len(tails):
            tails.append(start)
            tail_index.append(i)
        else:
            tails[k] = start
            tail_index[k] = i

    keep = set()
    i = tail_index[-1]
    while i != -1:
        keep.add(i)
        i = previous[i]

    kept = {wid: timing[wid] for n, wid in enumerate(matched) if n in keep}
    return kept, len(matched) - len(kept)


class ReferenceFirstCorrector:
    """Drop-in replacement for karaoke_gen's LyricsCorrector (duck-typed to
    the same `.run()` interface - LyricsTranscriber's `corrector=` param is
    typed as Optional[LyricsCorrector] but doesn't enforce it at runtime).

    Explicit user request, 2026-08-15: karaoke-gen's own correction stage
    builds the final lyrics from the *transcription's* segments, using the
    reference lyrics only to fix individual words it can confidently match -
    any transcribed word it can't match (including whisper mishearing an
    instrumental section as vocals, or picking up ad-libs/background noise)
    passes through completely untouched into the final output. Confirmed by
    reading corrector.py directly: `_apply_all_corrections` deep-copies
    `primary_transcription.segments` as its base and only ever adds
    corrections *onto* that base - there's no mechanism to delete unmatched
    transcribed content. This is architecturally backwards from "the lyrics
    file or typed lyrics should be the source of truth" - it treats the
    reference as a patch on top of whisper's guess, not the other way round.

    This corrector flips that: the output is built entirely from the
    reference text (word-for-word, one segment per pasted line - reusing
    the same one-segment-per-line structure BaseLyricsProvider already
    builds from the pasted text, so line breaks are preserved for free as a
    side effect), using the *exact same* AnchorSequenceFinder karaoke-gen's
    own correction stage already uses to find high-confidence
    transcription<->reference word matches for *timing* only. Reference
    words with no confident anchor match get timing linearly interpolated
    between their nearest anchored neighbors, rather than being dropped or
    replaced with a hallucinated transcribed word.
    """

    def __init__(self, cache_dir: str, logger: Optional[logging.Logger] = None):
        self.logger = logger or logging.getLogger(__name__)
        self.anchor_finder = AnchorSequenceFinder(cache_dir=cache_dir, logger=self.logger)

    def run(
        self,
        transcription_results: List[TranscriptionResult],
        lyrics_results: Dict[str, LyricsData],
        metadata: Optional[Dict[str, Any]] = None,
        agentic_deadline: Optional[float] = None,
    ) -> CorrectionResult:
        if not transcription_results:
            raise ValueError("No primary transcription data available")
        if not lyrics_results:
            raise ValueError("ReferenceFirstCorrector requires reference lyrics (none provided)")

        primary_transcription_result = sorted(transcription_results, key=lambda x: x.priority)[0]
        primary_transcription = primary_transcription_result.result
        transcribed_text = " ".join(
            " ".join(w.text for w in segment.words) for segment in primary_transcription.segments
        )

        anchor_sequences = self.anchor_finder.find_anchors(
            transcribed_text, lyrics_results, primary_transcription_result
        )
        gap_sequences = self.anchor_finder.find_gaps(
            transcribed_text, anchor_sequences, lyrics_results, primary_transcription_result
        )

        # Single reference source in this app - see app/core/pipeline.py,
        # lyrics_providers is always exactly {"user_input": UserInputProvider(...)}.
        source_name = next(iter(lyrics_results))
        ref_data = lyrics_results[source_name]

        trans_words_by_id: Dict[str, Word] = {w.id: w for seg in primary_transcription.segments for w in seg.words}

        timing: Dict[str, Tuple[float, float]] = {}
        # Aligned lyrics come back as exactly the pasted words, so each takes
        # its own time. Anchor matching could tie repeated lines wrongly.
        heard = [w for seg in primary_transcription.segments for w in seg.words]
        pasted = [w for seg in ref_data.segments for w in seg.words]
        one_to_one = [_bare(w.text) for w in heard] == [_bare(w.text) for w in pasted]
        if one_to_one:
            timing = {ref.id: (w.start_time, w.end_time) for ref, w in zip(pasted, heard)}
        for scored in [] if one_to_one else anchor_sequences:
            anchor = scored.anchor
            ref_ids = anchor.reference_word_ids.get(source_name, [])
            trans_ids = anchor.transcribed_word_ids
            for ref_id, trans_id in zip(ref_ids, trans_ids):
                tw = trans_words_by_id.get(trans_id)
                if tw:
                    timing[ref_id] = (tw.start_time, tw.end_time)

        ordered_ref_word_ids = [w.id for seg in ref_data.segments for w in seg.words]
        timing, out_of_order = _drop_out_of_order_times(ordered_ref_word_ids, timing)
        if out_of_order:
            self.logger.warning(
                f"ReferenceFirstCorrector: {out_of_order} matched words were out of time order "
                "(wrong repeat, or words Whisper invented) and will be timed by interpolation instead."
            )
        anchored_word_count = len(timing)  # before interpolation fills in the rest
        all_trans_times = [t for w in trans_words_by_id.values() for t in (w.start_time, w.end_time)]
        fallback_start = min(all_trans_times) if all_trans_times else 0.0
        fallback_end = max(all_trans_times) if all_trans_times else 0.0
        self.logger.info(
            f"ReferenceFirstCorrector: {anchored_word_count}/{len(ordered_ref_word_ids)} reference words matched "
            f"via {len(anchor_sequences)} anchors; remaining timed by interpolation."
        )
        timing = _interpolate_missing_times(ordered_ref_word_ids, timing, fallback_start, fallback_end)

        corrected_segments: List[LyricsSegment] = []
        for seg in ref_data.segments:
            new_words = [
                Word(id=w.id, text=w.text, start_time=timing[w.id][0], end_time=timing[w.id][1])
                for w in seg.words
            ]
            if not new_words:
                continue
            corrected_segments.append(
                LyricsSegment(
                    id=seg.id,
                    text=seg.text,
                    words=new_words,
                    start_time=new_words[0].start_time,
                    end_time=new_words[-1].end_time,
                )
            )

        return CorrectionResult(
            original_segments=primary_transcription.segments,
            corrected_segments=corrected_segments,
            corrections=[],
            corrections_made=0,
            confidence=anchored_word_count / max(len(ordered_ref_word_ids), 1),
            reference_lyrics=lyrics_results,
            anchor_sequences=anchor_sequences,
            resized_segments=[],
            gap_sequences=gap_sequences,
            metadata={
                "correction_strategy": "reference_first",
                "anchor_sequences_count": len(anchor_sequences),
                "gap_sequences_count": len(gap_sequences),
                "reference_word_count": len(ordered_ref_word_ids),
            },
            correction_steps=[],
            word_id_map={},
            segment_id_map={},
        )


def build_correct_lyrics_override(controller) -> Callable[..., None]:
    """Replaces LyricsTranscriber.correct_lyrics() on a constructed controller
    instance.

    Confirmed by reading controller.py's correct_lyrics() directly: the
    `corrector=` constructor param is NOT used there - that method always
    constructs its own fresh `LyricsCorrector(...)` for the real correction
    call, ignoring `self.corrector` entirely (self.corrector is only read
    elsewhere, for `.anchor_finder` access during review-UI prep). So passing
    a ReferenceFirstCorrector as `corrector=` silently does nothing on its
    own - this override is the actual fix, replicating correct_lyrics()'s
    structure exactly but calling self.corrector.run(...) (the injected
    ReferenceFirstCorrector) instead of a fresh library LyricsCorrector.
    """

    def correct_lyrics(agentic_deadline: Optional[float] = None) -> None:
        controller.logger.info("Starting lyrics correction process (reference-first override)")

        if not controller.results.lyrics_results:
            controller.logger.warning("No reference lyrics available for correction - using raw transcription")
            if controller.results.transcription_results:
                sorted_results = sorted(controller.results.transcription_results, key=lambda x: x.priority)
                best_transcription = sorted_results[0]
                total_words = sum(len(segment.words) for segment in best_transcription.result.segments)
                controller.results.transcription_corrected = CorrectionResult(
                    original_segments=best_transcription.result.segments,
                    corrected_segments=best_transcription.result.segments,
                    corrections=[],
                    corrections_made=0,
                    confidence=1.0,
                    reference_lyrics={},
                    anchor_sequences=[],
                    gap_sequences=[],
                    resized_segments=[],
                    correction_steps=[],
                    word_id_map={},
                    segment_id_map={},
                    metadata={
                        "correction_type": "none",
                        "reason": "no_reference_lyrics",
                        "audio_filepath": controller.audio_filepath,
                        "anchor_sequences_count": 0,
                        "gap_sequences_count": 0,
                        "total_words": total_words,
                        "correction_ratio": 0.0,
                        "available_handlers": [],
                        "enabled_handlers": [],
                    },
                )
            return

        metadata = {
            "artist": controller.artist,
            "title": controller.title,
            "full_reference_texts": {
                source: lyrics.get_full_text() for source, lyrics in controller.results.lyrics_results.items()
            },
        }

        corrected_data = controller.corrector.run(
            transcription_results=controller.results.transcription_results,
            lyrics_results=controller.results.lyrics_results,
            metadata=metadata,
            agentic_deadline=agentic_deadline,
        )

        controller.results.transcription_corrected = corrected_data
        controller.logger.info("Lyrics correction completed (reference-first)")

    return correct_lyrics
