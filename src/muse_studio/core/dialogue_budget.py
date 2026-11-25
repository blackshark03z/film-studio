"""One spoken-word budget for a dialogue clip (Phase 3A).

The screenplay compiler's capacity check, the preproduction chunker prompt and the script ingestor's line splitter all
derive their limit from the constants below: a 10 s clip, a 0.5 s listening start, a 1.0 s speech tail, native speech at
2.4 words/s and a 0.3 s pause between sentences (B14 Todd measured ~2.2 words/s incl. one sentence pause). A line that
needs more time than ``capacity_s()`` is OVER_CAPACITY and must be split before render.
"""

import math

CLIP_S = 10.0
SPEECH_WORDS_PER_S = 2.4
SENTENCE_PAUSE_S = 0.3
SPEECH_START_S = 0.5
SPEECH_TAIL_S = 1.0


def capacity_s(clip_s: float = CLIP_S) -> float:
    """Seconds of a clip that can carry speech (start and tail excluded)."""
    return round(clip_s - SPEECH_START_S - SPEECH_TAIL_S, 2)


def speech_s(words: int, sentences: int = 1) -> float:
    """Estimated spoken length of ``words`` words in ``sentences`` sentences."""
    return round(words / SPEECH_WORDS_PER_S + SENTENCE_PAUSE_S * max(0, sentences - 1), 2)


def max_words(clip_s: float = CLIP_S, sentences: int = 1) -> int:
    """Most words that fit the clip when the line has ``sentences`` sentences (20 for one sentence in a 10 s clip)."""
    room = capacity_s(clip_s) - SENTENCE_PAUSE_S * max(0, sentences - 1)
    return max(0, math.floor(round(room * SPEECH_WORDS_PER_S, 6)))


DIALOGUE_MAX_WORDS = max_words()
