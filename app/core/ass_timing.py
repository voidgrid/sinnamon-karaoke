import re
from typing import List, TypedDict

# Confirmed by reading a real generated .ass file's [Events] Format line
# directly, not assumed: "Format: Layer, Style, Start, End, MarginV, Text".
# The per-syllable {\k}/{\kf} values inside Text are durations relative to
# the line's own Start time (how libass's karaoke wipe effect works), not
# absolute timestamps - only each Dialogue line's Start/End need to move for
# a uniform time shift; nothing inside Text does.
_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{2})$")
_KARAOKE_TAG_RE = re.compile(r"\{\\k[f]?(\d+)\}")
_ASS_OVERRIDE_TAG_RE = re.compile(r"\{[^}]*\}")


class AssLine(TypedDict):
    index: int
    start: float
    end: float
    text: str


class AssWord(TypedDict):
    word_index: int
    text: str
    start: float
    end: float


def _parse_ass_time(t: str) -> float:
    m = _ASS_TIME_RE.match(t.strip())
    if not m:
        raise ValueError(f"Unrecognized ASS timestamp: {t!r}")
    h, mm, ss, cs = (int(x) for x in m.groups())
    return h * 3600 + mm * 60 + ss + cs / 100


def _format_ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h, rem = divmod(seconds, 3600)
    mm, rem = divmod(rem, 60)
    ss = int(rem)
    cs = round((rem - ss) * 100)
    if cs == 100:
        cs = 0
        ss += 1
        if ss == 60:
            ss = 0
            mm += 1
            if mm == 60:
                mm = 0
                h += 1
    return f"{int(h)}:{int(mm):02d}:{ss:02d}.{cs:02d}"


def shift_ass_file(src_path: str, dest_path: str, offset_seconds: float) -> None:
    """Shifts every Dialogue line's Start/End by offset_seconds, writing the
    result to dest_path (may be the same as src_path). Negative offsets are
    clamped at 0:00:00.00, not allowed to go negative.
    """
    with open(src_path, encoding="utf-8") as f:
        lines = f.readlines()

    out_lines = []
    for line in lines:
        if line.startswith("Dialogue:"):
            prefix, rest = line.split(":", 1)
            parts = rest.split(",", 5)  # Layer, Style, Start, End, MarginV, Text
            if len(parts) == 6:
                parts[2] = _format_ass_time(_parse_ass_time(parts[2]) + offset_seconds)
                parts[3] = _format_ass_time(_parse_ass_time(parts[3]) + offset_seconds)
                line = prefix + ":" + ",".join(parts)
        out_lines.append(line)

    with open(dest_path, "w", encoding="utf-8") as f:
        f.writelines(out_lines)


def _dialogue_parts(line: str):
    """Splits a raw `Dialogue: ...` line into its 6 fields (Layer, Style,
    Start, End, MarginV, Text), or None if it isn't a well-formed Dialogue
    line. Text may itself contain commas, hence split(",", 5).
    """
    if not line.startswith("Dialogue:"):
        return None
    _, rest = line.split(":", 1)
    parts = rest.split(",", 5)
    if len(parts) != 6:
        return None
    return parts


def parse_ass_lines(ass_path: str) -> List[AssLine]:
    """Returns one entry per Dialogue line, in file order, with 0-based
    `index` matching the position used by rescale_line()/edit_line_timing().
    """
    with open(ass_path, encoding="utf-8") as f:
        raw_lines = f.readlines()

    result: List[AssLine] = []
    for raw in raw_lines:
        parts = _dialogue_parts(raw)
        if parts is None:
            continue
        plain_text = _ASS_OVERRIDE_TAG_RE.sub("", parts[5]).strip()
        result.append(
            AssLine(
                index=len(result),
                start=_parse_ass_time(parts[2]),
                end=_parse_ass_time(parts[3]),
                text=plain_text,
            )
        )
    return result


def rescale_line(ass_path: str, dest_path: str, line_index: int, new_start: float, new_end: float) -> None:
    """Rewrites only the Dialogue line at line_index (0-based, matching
    parse_ass_lines()'s indexing): sets its Start/End to the new values, and
    proportionally rescales its {\\k}/{\\kf} word-duration tags so their sum
    still exactly equals the new (End - Start) in centiseconds. Every other
    line is left untouched. Raises ValueError if there is no such line.
    """
    with open(ass_path, encoding="utf-8") as f:
        raw_lines = f.readlines()

    new_start = max(0.0, new_start)
    new_end = max(new_start, new_end)
    new_duration_cs = round((new_end - new_start) * 100)

    line_no, parts = _find_dialogue_parts(raw_lines, line_index)

    old_start = _parse_ass_time(parts[2])
    old_end = _parse_ass_time(parts[3])
    old_duration_cs = round((old_end - old_start) * 100)
    factor = (new_duration_cs / old_duration_cs) if old_duration_cs > 0 else 1.0

    tag_positions = list(_KARAOKE_TAG_RE.finditer(parts[5]))
    if tag_positions:
        new_durations = [max(0, round(int(m.group(1)) * factor)) for m in tag_positions]
        drift = new_duration_cs - sum(new_durations)
        new_durations[-1] = max(0, new_durations[-1] + drift)

        text = parts[5]
        for m, new_dur in reversed(list(zip(tag_positions, new_durations))):
            # Replace only the digits (group 1) in place, keeping the
            # \k vs \kf prefix and trailing "}" exactly as they were.
            text = text[: m.start(1)] + str(new_dur) + text[m.end(1) :]
        parts[5] = text

    parts[2] = _format_ass_time(new_start)
    parts[3] = _format_ass_time(new_end)
    raw_lines[line_no] = "Dialogue:" + ",".join(parts)

    with open(dest_path, "w", encoding="utf-8") as f:
        f.writelines(raw_lines)


def _find_dialogue_parts(raw_lines: List[str], line_index: int):
    """Returns (file_line_number, parts) for the Dialogue line at
    line_index, or raises ValueError if there's no such line.
    """
    dialogue_seen = -1
    for i, raw in enumerate(raw_lines):
        parts = _dialogue_parts(raw)
        if parts is None:
            continue
        dialogue_seen += 1
        if dialogue_seen == line_index:
            return i, parts
    raise ValueError(f"No Dialogue line at index {line_index}")


def parse_line_words(ass_path: str, line_index: int) -> List[AssWord]:
    """Returns one entry per {\\k}/{\\kf} tag in the given line, in order,
    with absolute start/end times (line.start + cumulative prior
    durations). word_index is 0-based within the line - the id used by
    set_line_word_boundaries()/edit_word_timing().
    """
    with open(ass_path, encoding="utf-8") as f:
        raw_lines = f.readlines()
    _, parts = _find_dialogue_parts(raw_lines, line_index)

    line_start = _parse_ass_time(parts[2])
    text = parts[5]
    tags = list(_KARAOKE_TAG_RE.finditer(text))

    words: List[AssWord] = []
    cumulative_cs = 0
    for i, m in enumerate(tags):
        dur_cs = int(m.group(1))
        text_start = m.end()
        text_end = tags[i + 1].start() if i + 1 < len(tags) else len(text)
        word_text = _ASS_OVERRIDE_TAG_RE.sub("", text[text_start:text_end]).strip()
        words.append(
            AssWord(
                word_index=i,
                text=word_text,
                start=line_start + cumulative_cs / 100,
                end=line_start + (cumulative_cs + dur_cs) / 100,
            )
        )
        cumulative_cs += dur_cs
    return words


def set_line_word_boundaries(ass_path: str, dest_path: str, line_index: int, boundaries_cs: List[int]) -> None:
    """Rewrites the {\\k}/{\\kf} tag durations for one line directly from an
    explicit list of boundaries (length = word count + 1, in centiseconds
    relative to the line's own Start; boundaries_cs[0] must be 0 since word
    0 always starts exactly at Start - matches how karaoke_gen already
    exports it, no separate leading-silence tag). Word i's new duration is
    boundaries_cs[i+1] - boundaries_cs[i].

    Deliberately does NOT require the last boundary to equal the line's own
    (End - Start) duration - unlike rescale_line(), which always stretches
    word timings to exactly fill the line span. This is the fix for
    "trailing words stretched out after the vocals actually end": leaving
    boundaries_cs[-1] short of the line's full duration means the karaoke
    wipe finishes early and the rest of the line just sits static
    (un-animating) until the Dialogue event's own End - instead of the
    highlight visibly crawling across dead air. Only this line's Text is
    touched; its own Start/End are untouched (that's rescale_line()'s job).
    """
    with open(ass_path, encoding="utf-8") as f:
        raw_lines = f.readlines()
    line_no, parts = _find_dialogue_parts(raw_lines, line_index)

    tag_positions = list(_KARAOKE_TAG_RE.finditer(parts[5]))
    if len(tag_positions) != len(boundaries_cs) - 1:
        raise ValueError(f"Expected {len(tag_positions)} word boundaries (+1), got {len(boundaries_cs) - 1}")

    new_durations = [max(0, boundaries_cs[j + 1] - boundaries_cs[j]) for j in range(len(tag_positions))]

    text = parts[5]
    for m, new_dur in reversed(list(zip(tag_positions, new_durations))):
        text = text[: m.start(1)] + str(new_dur) + text[m.end(1) :]
    parts[5] = text
    raw_lines[line_no] = "Dialogue:" + ",".join(parts)

    with open(dest_path, "w", encoding="utf-8") as f:
        f.writelines(raw_lines)


_LRC_WORD_RE = re.compile(r"^\[\d{2}:\d{2}\.\d{3}\]1:(/?)(.*)$")


def _format_lrc_time(seconds: float) -> str:
    total_ms = max(0, round(seconds * 1000))
    minutes, ms = divmod(total_ms, 60000)
    return f"{minutes:02d}:{ms // 1000:02d}.{ms % 1000:03d}"


def _read_lrc_words(lrc_path: str) -> List[tuple]:
    """Returns (starts_line, text) for every word line of a MidiCo-style .lrc,
    in order. text keeps its trailing space, exactly as written.
    """
    words = []
    with open(lrc_path, encoding="utf-8") as f:
        for raw in f:
            m = _LRC_WORD_RE.match(raw.rstrip("\n"))
            if m and m.group(2).strip():
                words.append((m.group(1) == "/", m.group(2)))
    return words


def ass_to_lrc(ass_path: str, lrc_path: str, structure_lrc_path: str = "") -> int:
    """Rebuilds the word-timestamp .lrc that the CDG is generated from, using
    the word start times in an .ass file. Returns the number of words written.

    The .lrc is written once, at transcription time, and the timing editors
    only change the .ass - so without this, a CDG regenerated after edits
    still has the original timing.

    Format (what karaoke-gen writes and its CDG step parses): a "[re:MidiCo]"
    header, then one line per word, "[MM:SS.mmm]1:word ", with "/" in front
    of the first word of each lyric line and no trailing space on the last.

    {\\k} tags with no text after them are lead-ins and gaps: they advance the
    clock but are not words. The format has no word end times, so a word that
    was set to end early in the .ass still runs to the next word in the CDG.

    If structure_lrc_path (the job's original .lrc) has the same number of
    words, its text and line breaks are kept and only the times are replaced:
    the .ass can split one lyric line across several display lines, and those
    splits should not become new lines in the CDG. Otherwise the .ass lines
    are used as they are.
    """
    with open(ass_path, encoding="utf-8") as f:
        raw_lines = f.readlines()

    timed = []  # (start_seconds, starts_line, text)
    for raw in raw_lines:
        parts = _dialogue_parts(raw)
        if parts is None:
            continue
        line_start = _parse_ass_time(parts[2])
        text = parts[5]
        tags = list(_KARAOKE_TAG_RE.finditer(text))
        cumulative_cs = 0
        first_in_line = True
        for i, m in enumerate(tags):
            text_end = tags[i + 1].start() if i + 1 < len(tags) else len(text)
            word = _ASS_OVERRIDE_TAG_RE.sub("", text[m.end():text_end]).strip()
            if word:
                timed.append((line_start + cumulative_cs / 100, first_in_line, word))
                first_in_line = False
            cumulative_cs += int(m.group(1))

    if not timed:
        raise ValueError(f"No timed words found in {ass_path}")

    structure = _read_lrc_words(structure_lrc_path) if structure_lrc_path else []
    out = ["[re:MidiCo]\n"]
    if len(structure) == len(timed):
        for (start, _, _), (starts_line, text) in zip(timed, structure):
            out.append(f"[{_format_lrc_time(start)}]1:{'/' if starts_line else ''}{text}\n")
    else:
        for i, (start, starts_line, word) in enumerate(timed):
            last_in_line = i + 1 == len(timed) or timed[i + 1][1]
            prefix = "/" if starts_line else ""
            space = "" if last_in_line else " "
            out.append(f"[{_format_lrc_time(start)}]1:{prefix}{word}{space}\n")

    with open(lrc_path, "w", encoding="utf-8") as f:
        f.writelines(out)
    return len(timed)
