"""Which voice each engine starts on, and where sentences fall in a passage."""

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from readout.engine import (EdgeTTSEngine, Engine, Interrupted, KokoroEngine,
                            SayEngine, _Interruptible, sentence_starts)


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


class FakeKokoro:
    """Every sound takes a tenth of a second; "?" is not one it knows."""

    has_timings = True
    during = staticmethod(lambda: None)  # what happens while it is speaking

    def __init__(self):
        self.tokenizer = self
        self.sess = self

    def run(self, outputs, inputs, options=None):
        self.during()
        if options.terminate:
            raise RuntimeError("Exiting due to terminate flag being set to true.")

    def phonemize(self, text, lang):
        return text

    def known(self, sounds):
        return sounds.replace("?", "")

    def create_timed(self, passage, voice, speed, is_phonemes, continuous):
        assert is_phonemes and continuous
        self.passage = passage
        self.sess.run(None, {})
        timed = [SimpleNamespace(start=i / 10) for i in range(len(passage))]
        return np.zeros(2400 * len(passage), np.float32), 24000, timed


@pytest.fixture
def engine():
    engine = KokoroEngine.__new__(KokoroEngine)
    Engine.__init__(engine)
    engine._kokoro = fake = FakeKokoro()
    fake.sess = engine._session = _Interruptible(fake)
    return engine


def test_an_urgent_passage_interrupts_another(engine):
    def click():
        engine._kokoro.during = lambda: None
        thread = threading.Thread(target=lambda: heard.append(
            engine.read(["now"], "v", 1.0, urgent=True)))
        thread.start()
        thread.join(5)

    heard = []
    engine._kokoro.during = click
    with pytest.raises(Interrupted):
        engine.read(["later"], "v", 1.0)
    assert len(heard) == 1  # the urgent one was not stopped along with it
    engine.read(["later"], "v", 1.0)  # and nothing is left stopped


def test_a_passage_that_is_not_urgent_waits_its_turn(engine):
    engine._kokoro.during = lambda: (setattr(engine._kokoro, "during", lambda: None),
                                     engine.read(["b"], "v", 1.0))
    engine.read(["a"], "v", 1.0)


def test_kokoro_reads_a_passage_in_one_go(engine):
    assert engine.whole_passages
    samples, starts = engine.read(["abc", "?", "de ?", "f"], "v", 1.0)
    assert engine._kokoro.passage == "abc de f"
    assert starts == pytest.approx([0, 0.4, 0.4, 0.7])
    assert samples.size == 8 * 2400

    samples, starts = engine.read(["?"], "v", 1.0)
    assert samples.size == 0 and starts == [0.0]


def test_sentence_starts_from_words():
    sentences = ["It was 1914.", "It was over.", "Yes."]
    words = [("It", .1), ("was", .2), ("nineteen fourteen", .3), ("It", 1.1),
             ("was", 1.2), ("over", 1.3), ("Yes", 2.0)]
    assert sentence_starts(sentences, words, 3.0) == [0.0, 1.1, 2.0]
    assert sentence_starts(sentences, [], 3.0) == [0.0, 3.0, 3.0]
