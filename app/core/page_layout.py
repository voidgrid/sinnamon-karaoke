"""Lyrics shown as pages that turn at the pauses in the singing.

karaoke-gen fills each line slot again as soon as it is free, so the next lines
print above the ones still being sung. Here a page stays until its last line is
sung and the next page's lines then appear together (user, 2026-12-19).

A page holds up to `max_visible_lines` lines (app/styles/default_styles.json).
Where it ends is chosen from the timing: as much warning as possible before the
next page's first word (at least WANTED_WARNING), then fewer very short pages,
then fewer page turns. A page never runs across an instrumental break.

This overrides two karaoke-gen methods at run time, like the other overrides
(checked against karaoke-gen 0.296.0).
"""

from karaoke_gen.lyrics_transcriber.output.ass.config import LineState, LineTimingInfo
from karaoke_gen.lyrics_transcriber.output.ass.lyrics_line import LyricsLine
from karaoke_gen.lyrics_transcriber.output.ass.lyrics_screen import LyricsScreen
from karaoke_gen.lyrics_transcriber.output.subtitles import SubtitlesGenerator

WANTED_WARNING = 1.0  # seconds between a page turn and its first word
BREAK_SECONDS = 5.0  # a longer silence always ends the page
SHORT_PAGE = 3  # pages with fewer lines than this are avoided
TURN_DELAY = 0.3  # after the last word, when there is room for it
LEAD_SECONDS = 5.0  # how early a page appears after a long silence


def split_pages(segments, max_lines, instrumental_times):
    """`segments` (in singing order) as a list of pages."""
    count = len(segments)

    def must_break(i):  # between segments i - 1 and i
        before, after = segments[i - 1].end_time, segments[i].start_time
        if after - before > BREAK_SECONDS:
            return True
        return any(before <= start and after >= end for start, end in instrumental_times)

    # best[i]: ((missing warning, penalty), end of the page starting at i)
    best = [((0.0, 0), count)] * (count + 1)
    for i in range(count - 1, -1, -1):
        options = []
        for j in range(i + 1, min(i + max_lines, count) + 1):
            if j - 1 > i and must_break(j - 1):
                break
            warning = WANTED_WARNING if j == count else segments[j].start_time - segments[j - 1].end_time
            missing = max(0.0, WANTED_WARNING - warning)
            later_missing, later_penalty = best[j][0]
            penalty = 1 + max(0, SHORT_PAGE - (j - i)) * 2
            options.append(((round(missing + later_missing, 2), penalty + later_penalty), j))
        best[i] = min(options)

    pages, i = [], 0
    while i < count:
        pages.append(segments[i : best[i][1]])
        i = best[i][1]
    return pages


def _create_lyric_screens(self, segments, instrumental_times):
    sung = [s for s in segments if not self._is_in_instrumental_section(s, instrumental_times)]
    pages = split_pages(sung, self.config.max_visible_lines, instrumental_times)
    screens = []
    for number, page in enumerate(pages):
        screen = LyricsScreen(
            video_size=self.video_resolution,
            line_height=self.config.line_height,
            config=self.config,
            logger=self.logger,
        )
        screen.lines = [LyricsLine(logger=self.logger, segment=s, screen_config=self.config) for s in page]
        first = page[0].start_time
        done = max(s.end_time for s in page)
        previous_done = max(s.end_time for s in pages[number - 1]) if number else None
        # None: after silence, decided when rendering (an instrumental card may set it).
        if previous_done is None or first - previous_done > BREAK_SECONDS:
            screen.appear = None
        else:
            screen.appear = max(previous_done, min(previous_done + TURN_DELAY, first))
        screen.end = done + self.config.post_roll_time
        if screens and screen.appear is not None:
            screens[-1].end = screen.appear  # the old page leaves as this one arrives
        screens.append(screen)
    return screens


def _as_ass_events(self, style, previous_active_lines=None, previous_instrumental_end=None, styles_by_singer=None):
    appear = self.appear
    if appear is None:
        first = self.lines[0].segment.start_time
        if previous_instrumental_end is not None:
            appear = previous_instrumental_end
        else:
            appear = max(0.0, first - LEAD_SECONDS)
            if previous_active_lines:
                appear = max(appear, max(end for end, _, _ in previous_active_lines))
    timing = LineTimingInfo(
        fade_in_time=appear,
        end_time=self.end,
        fade_out_time=self.end + self.config.fade_out_ms / 1000,
        clear_time=self.end + self.config.fade_out_ms / 1000,
    )
    # When the line before was last sung: decides where a lead-in is drawn.
    sung_until = max((end for end, _, _ in previous_active_lines), default=None) if previous_active_lines else None
    events, active_lines = [], []
    for line, y_position in zip(self.lines, self.position_strategy.calculate_line_positions()):
        state = LineState(text=line.segment.text, timing=timing, y_position=y_position)
        events.extend(
            line.create_ass_events(
                state=state,
                style=style,
                config=self.config,
                previous_end_time=sung_until,
                styles_by_singer=styles_by_singer,
            )
        )
        sung_until = line.segment.end_time + self.config.post_roll_time
        active_lines.append((self.end, y_position, line.segment.text))
    return events, active_lines


def install_page_layout() -> None:
    """Makes karaoke-gen lay lyrics out this way. Safe to call more than once."""
    SubtitlesGenerator._create_lyric_screens = _create_lyric_screens
    LyricsScreen.as_ass_events = _as_ass_events
