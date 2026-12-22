"""Which voice each engine starts on."""

import pytest

from readout.engine import EdgeTTSEngine, SayEngine


@pytest.mark.parametrize("voices, first", [
    (["Albert", "Karen", "Samantha"], "Samantha"),
    (["Albert", "Samantha (English (US))"], "Samantha (English (US))"),
    (["Samantha", "Samantha (Enhanced)"], "Samantha (Enhanced)"),
    (["Samantha (Enhanced)", "Samantha (Premium)"], "Samantha (Premium)"),
    (["Albert", "Bad News", "Karen"], "Karen"),  # never a joke voice
    (["Albert"], "Albert"),
    ([], ""),
])
def test_mac_voice(voices, first):
    assert SayEngine().default_voice(voices) == first


def test_other_engines_start_on_their_own_default():
    edge = EdgeTTSEngine()
    assert edge.default_voice(edge.list_voices()) == "en-US-AriaNeural"
    assert edge.default_voice(["en-GB-SoniaNeural"]) == "en-GB-SoniaNeural"
