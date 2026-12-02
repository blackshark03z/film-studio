"""Pure unit tests for Muse onboarding-state detection and thread-load gating (ship1 D33/D34)."""

from muse_studio.core.headless_muse_client import THREAD_LOAD_MAX_S, THREAD_LOAD_MIN_S, thread_load_max_seconds
from muse_studio.core.muse_onboarding import (
    ONBOARDING_MARKERS,
    normalize_quotes,
    onboarding_state,
    onboarding_variant,
    thread_loaded,
)

REAL_VARIANT_1_UNONBOARDED = (
    "what\u2019s your name?\n\n"
    "6:41 PM\n"
    "You:\n\n"
    "AFP MUSE BATCH REQUEST 97afedc495dc\n"
    "Render all 6 shots ..."
)

REAL_VARIANT_2_UNONBOARDED = (
    "Chats\n"
    "Open chat and side chats\n"
    "Call\n"
    "Invite\n"
    "Muse\n"
    "6:05 PM\n\n"
    "Hey James, I\u2019m your personal agent, not just a regular assistant. "
    "I can help take things off your plate.\n\n"
    "What would you like to call me? You can always change this later.\n\n"
    "Bodhi\n"
    "Marigold\n"
    "Muse\n"
    "6:41 PM\n"
    "You:\n\n"
    "AFP MUSE BATCH REQUEST 3b6b08cef830\n"
)


def test_normalize_quotes_maps_all_apostrophes_and_lowercases():
    for ch in ("\u2019", "\u2018", "\u02bc", "\uff07", "'"):
        assert normalize_quotes(f"What{ch}s Your Name?") == "what's your name?"
    assert normalize_quotes("") == ""
    assert normalize_quotes(None) == ""
    assert ONBOARDING_MARKERS == ("what's your name", "what would you like to call me")


def test_variant_1_unonboarded_with_batch_turns_is_pending():
    assert onboarding_variant(REAL_VARIANT_1_UNONBOARDED) == "name"
    assert onboarding_state(REAL_VARIANT_1_UNONBOARDED) == "pending"

    multi_batch = (
        REAL_VARIANT_1_UNONBOARDED
        + "\n6:50 PM\nYou:\n\nAFP MUSE BATCH REQUEST 112233445566\nRender batch 2\n"
    )
    assert onboarding_state(multi_batch) == "pending"


def test_variant_1_answered_after_batch_turns():
    answered = REAL_VARIANT_1_UNONBOARDED + "\n6:55 PM\nYou:\n\nDirector\n"
    assert onboarding_variant(answered) == "name"
    assert onboarding_state(answered) == "answered"


def test_variant_2_unonboarded_and_answered_with_chips():
    assert onboarding_variant(REAL_VARIANT_2_UNONBOARDED) == "call_me"
    assert onboarding_state(REAL_VARIANT_2_UNONBOARDED) == "pending"

    answered = REAL_VARIANT_2_UNONBOARDED + "\n6:55 PM\nYou:\n\nMuse\n"
    assert onboarding_variant(answered) == "call_me"
    assert onboarding_state(answered) == "answered"


def test_ascii_apostrophe_variant_matches_typographic():
    ascii_pending = REAL_VARIANT_1_UNONBOARDED.replace("\u2019", "'")
    assert onboarding_variant(ascii_pending) == "name"
    assert onboarding_state(ascii_pending) == "pending"

    ascii_answered = ascii_pending + "\nYou:\n\nDirector\n"
    assert onboarding_state(ascii_answered) == "answered"


def test_no_marker_returns_none():
    body = "Chats\nMuse\n6:00 PM\nYou:\n\nHello there\n"
    assert onboarding_variant(body) is None
    assert onboarding_state(body) == "none"
    assert onboarding_state("") == "none"
    assert onboarding_state(None) == "none"


def test_last_marker_wins_in_two_step_onboarding():
    two_step_pending = (
        "What\u2019s your name?\n\nYou:\n\nDirector\n\n"
        "What would you like to call me? You can always change this later.\n\n"
        "Bodhi\nMarigold\nMuse\n"
    )
    assert onboarding_variant(two_step_pending) == "call_me"
    assert onboarding_state(two_step_pending) == "pending"

    two_step_done = two_step_pending + "\nYou:\n\nMuse\n"
    assert onboarding_variant(two_step_done) == "call_me"
    assert onboarding_state(two_step_done) == "answered"


def test_long_non_batch_turn_does_not_count_as_name_answer():
    long_line = "x" * 41
    body = f"What's your name?\n\nYou:\n\n{long_line}\n"
    assert onboarding_state(body) == "pending"


def test_thread_loaded_heuristics():
    assert thread_loaded("Message\nSend") is False
    assert thread_loaded("") is False
    assert thread_loaded("   \n  ") is False
    assert thread_loaded("a" * 250) is True
    assert thread_loaded("What\u2019s your name?") is True
    assert thread_loaded("What would you like to call me?") is True
    assert thread_loaded("You:\n\nhi") is True


def test_thread_load_max_seconds_env_parsing():
    assert thread_load_max_seconds({}) == THREAD_LOAD_MAX_S
    assert thread_load_max_seconds({"AFP_THREAD_LOAD_MAX_S": "20"}) == 20.0
    assert thread_load_max_seconds({"AFP_THREAD_LOAD_MAX_S": "120"}) == 120.0
    for below in ("0", "-5", "1", "4.9", "5"):
        assert thread_load_max_seconds({"AFP_THREAD_LOAD_MAX_S": below}) == THREAD_LOAD_MIN_S
    for invalid in ("", "abc", "nan", "inf", "-inf"):
        assert thread_load_max_seconds({"AFP_THREAD_LOAD_MAX_S": invalid}) == THREAD_LOAD_MAX_S


def test_keyframe_relay_header_is_not_an_answer():
    # Codex review 4105a973 #1: any AFP relay header (keyframe batches too) is not a name answer.
    body = "Muse\nwhat’s your name?\n\n6:41 PM\nYou:\n\nAFP MUSE KEYFRAME BATCH 3b6b08cef830\nRender stills\n"
    assert onboarding_state(body) == "pending"


def test_user_quoting_the_question_keeps_earlier_answer():
    # Codex review 4105a973 #5: a later quote of the marker in a user turn must not reset the answer.
    body = ("What would you like to call me?\nBodhi\nMarigold\nMuse\nYou:\n\nMuse\nGreat!\n"
            "You:\n\nWhat would you like to call me?\n")
    assert onboarding_state(body) == "answered"


def test_thread_wait_timeout_refuses_before_attach_and_checks_challenges(monkeypatch):
    # ship1 D47: an attach after a timeout reached Muse without the zip; a timeout must refuse (NOT_SENT).
    import pytest
    import asyncio
    from muse_studio.core import headless_muse_client as H

    calls = {"check": 0}

    class _Loc:
        async def inner_text(self, timeout=None):
            return "Message"

    class _Page:
        def locator(self, sel):
            return _Loc()

    class _Client:
        async def _check_page_errors(self, page, account_id):
            calls["check"] += 1

    monkeypatch.setenv(H.THREAD_LOAD_MAX_S_ENV, "5")
    monkeypatch.setattr(H, "THREAD_LOAD_POLL_S", 0.0)
    receipt = {}
    with pytest.raises(H.ThreadNotLoadedException):
        asyncio.run(H.HeadlessMuseClient._wait_for_thread_loaded(_Client(), _Page(), "acc_x", receipt))
    assert receipt["thread_wait_timeout"] is True
    # Not a session fault: the account must not be marked ERROR by the SessionInvalidException handler.
    assert not issubclass(H.ThreadNotLoadedException, H.SessionInvalidException)
    assert receipt["thread_body_chars"] == len("Message")
    assert calls["check"] >= 1


def test_thread_wait_propagates_challenge_block(monkeypatch):
    import asyncio
    import pytest
    from muse_studio.core import headless_muse_client as H

    class _Blocked(Exception):
        pass

    class _Client:
        async def _check_page_errors(self, page, account_id):
            raise _Blocked("BLOCKED: challenge")

    with pytest.raises(_Blocked):
        asyncio.run(H.HeadlessMuseClient._wait_for_thread_loaded(_Client(), object(), "acc_x", {}))


def test_batch_turn_before_late_name_answer_counts_as_answered():
    # ship1 D34 (live read 2026-12-02): relay batch sent while the question was open, then the name typed later.
    body = ("What would you like to call me? You can always change this later.\n\nBodhi\nMarigold\nMuse\n6:41 PM\n"
            "You:\n\nAFP MUSE BATCH REQUEST 3b6b08cef830\nRender all 6 shots\n\n7:01 PM\n"
            "You:\n\nMuse\n\nMuse it is. I like it.\n")
    assert onboarding_state(body) == "answered"
    assert onboarding_state(body.split("7:01 PM")[0]) == "pending"


def test_quoted_question_is_not_an_answer():
    # Codex review r2 #1.
    assert onboarding_state("What's your name?\nYou:\nWhat's your name?\n") == "pending"


def test_inline_user_message_labels_count_as_answers():
    # ship1 D52 (acc_b55c66c4, 2026-12-02): user turns rendered as "User message: X"; both questions answered.
    body = ("Muse\nAssistant message: Hey! I\u2019m your personal agent.\n"
            "Assistant message: Before we get started, what\u2019s your name?\n"
            "User message: AFP MUSE BATCH REQUEST d6c2384ae3de\nRender all 5 shots\n"
            "Assistant message: I can't run batch d6c2384ae3de yet\n"
            "User message: Director\n"
            "Assistant message: What would you like to call me? You can always change this later.\n"
            "User message: Muse\n\nMuse it is. I like it.\n"
            "You:\n\nAFP MUSE BATCH REQUEST f8b44bf5645a\n")
    assert onboarding_state(body) == "answered"
    pending = body.split("User message: Director")[0]
    assert onboarding_state(pending) == "pending"
    assert onboarding_variant(pending) == "name"


def test_user_message_label_on_its_own_line():
    body = "What's your name?\nUser message:\n\nDirector\n"
    assert onboarding_state(body) == "answered"
    assert onboarding_state("What's your name?\nUser message: AFP MUSE KEYFRAME BATCH 1\n") == "pending"
