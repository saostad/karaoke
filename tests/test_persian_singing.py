from functools import lru_cache

import numpy as np

from karaoke import correct, memory, transcribe
from karaoke import persian_singing as ps
from karaoke.lyrics import Lyrics, from_plain_text


def test_edits_require_both_acoustic_and_lyric_support(monkeypatch):
    old, new = "روز من", "روز تو"
    row = (old, ps.letters_of(new), new, new)

    def cost(matrix, vocab, texts):
        return {t: 0 if t == ps.letters_of(new) else 30 for t in texts}

    monkeypatch.setattr(ps, "ctc_costs", cost)
    assert ps._corroborated(old, new, row, new, new, None, {}) == new
    assert ps._corroborated(old, old, row, new, new, None, {}) == old
    monkeypatch.setattr(ps, "ctc_costs", lambda m, v, t: {x: 0 for x in t})
    assert ps._corroborated(old, new, row, new, new, None, {}) == old


def test_empty_passages_and_unrelated_reference():
    heard = Lyrics([ps._line((2, 5), "امروز هوا خوبه")])
    wrong = from_plain_text("پرنده رفت")
    ref = from_plain_text(heard.plain_text())
    fixed = correct.fix(heard, correct.match(heard, ref))
    spans = [(0, 1), (2, 5)]
    raw = ["", heard.plain_text()]
    result = ps._checked_lines(spans, raw, ref, correct.MatchOptions(), 0.4)
    assert [line.text for line in result] == raw
    assert result[1].end == 5 and result[1].words[-1].line_end
    ctx = (spans, [(t, "", t, t) for t in raw], raw, [None] * 2, 6.0, set())
    assert ps.reconcile(heard, wrong, ctx, fixed, 0.85) is fixed
    out = ps.reconcile(heard, ref, ctx, fixed)
    assert out.lyrics.plain_text() == heard.plain_text()
    assert out.changes == [] and out.lyrics.timed


def test_conflicting_and_disjoint_edits():
    edits = [
        dict(start=a, end=b, words=[t]) for a, b, t in [(0, 1, "دو"), (1, 2, "روز"), (0, 2, "ماه")]
    ]
    idx = ps.select_edits(edits, [2.0, 2.0, 3.0])
    assert ps.apply(["یک", "سال"], edits, idx) == "دو روز"
    assert ps.Levenshtein.distance("بهار", "بهتر") == 1
    assert ps.Levenshtein.distance("", "ماه") == 3
    assert ps.settings()[0]["consensus"] == "vote5"


def test_local_route_and_empty_audio(monkeypatch):
    opts = transcribe.AsrOptions(
        "transformers", ps.MODEL_ID, "", "", "default", "fa", 1, False, "", "", 10, 0.1, 1.5, 28
    )
    monkeypatch.setattr(ps, "vocal_regions", lambda *a: [])
    monkeypatch.setattr(transcribe, "vocal_regions", lambda *a: [])
    out, model, stats = transcribe.transcribe(np.zeros(16000, np.float32), opts)
    assert model == ps.MODEL_ID and not out.lines and stats.emissions is None


def test_release_singing_model(monkeypatch):
    cached = lru_cache(1)(lambda: object())
    cached()
    monkeypatch.setattr(ps, "music_model", cached)
    memory._drop_caches()
    assert cached.cache_info().currsize == 0


def test_spelling_only_changes_with_context_and_preserves_endings():
    original = "گفت ازین خانه برو"
    proposal = "گفت از این خانه برو"
    anchor = ps._line((1, 5), original)
    anchor.words[1].line_end = True
    ps._proofread(
        [anchor], [(original, "", original, original)], [original], from_plain_text(proposal)
    )
    assert anchor.text == original
    ps._proofread(
        [anchor], [(proposal, "", proposal, proposal)], [proposal], from_plain_text(original)
    )
    assert anchor.text == proposal
    assert anchor.words[1].start == 2 and anchor.words[2].end == 3 and anchor.words[2].line_end
    assert not anchor.words[1].line_end
    assert list(ps._spelling_options("ماه")) == []
    assert list(ps._spelling_options("نمی")) == []


def test_realign_only_collapsed_region_preserves_words():
    em = ps.align.Emissions(
        np.zeros((200, 3), dtype=np.float32), 0.02, {"ا": 1, "ب": 2}, 0, None, ps.CTC
    )
    draft = Lyrics(
        [
            ps._line((0, 1), "اب"),
            ps._line((1, 1), "با"),
            ps._line((2, 3), "اب"),
            ps._line((3, 4), "با"),
        ]
    )
    stats = ps.align.AlignStats(3, [1])
    repaired, new_stats = ps.recover_timing(em, draft, stats)
    assert repaired.plain_text() == draft.plain_text()
    assert repaired.lines[-1] is draft.lines[-1]
    assert all(w.start < w.end for line in repaired.lines for w in line.words)
    assert not new_stats.kept_lines and new_stats.aligned_lines == 4


def test_word_reranking_keeps_each_unmatched_range():
    for left, right in [
        ([], ["b"]),
        (["a"], []),
        (["a"], ["a"]),
        (["a", "c", "x", "z"], ["a", "b", "x", "k", "z"]),
        (["b", "a", "a", "b"], ["a", "b", "b", "a"]),
    ]:
        spans = list(ps._ranges(left, right))
        result = list(left)
        for a, b, i, j in reversed(spans):
            result[a:b] = right[i:j]
        assert result == right


def test_short_passage_uses_song_recognizer_only_when_audible():
    rows = [("روز", "شب", "شب", "شب"), ("روز", "", "شب", "شب")]
    assert ps._for_duration(28, rows, ["روز", "روز"], ["روز", "روز"], []) == ["شب", "روز"]
    assert ps._for_duration(40, rows, ["روز", "روز"], [], []) == ["روز", "روز"]


def test_numeric_word_selector_resolves_conflicts_and_passes_silence(monkeypatch):
    rows = [("امروز", "امشب", "امشب", "امشب"), ("", "", "", "")]
    primary = ["امروز", ""]
    matrices = [np.zeros((50, 4)), np.zeros((50, 4))]
    monkeypatch.setattr(ps, "ctc_costs", lambda m, v, strings: {s: 0.0 for s in strings})

    def choose(scores):
        assert scores.shape[1] == ps._word_model().n == 83
        return np.ones(len(scores))

    class TestSelector:
        def predict(self, features):
            return choose(np.array(features))

    assert ps._revise_passages(rows, primary, primary, matrices, {}, TestSelector(), 0.0) == [
        "امشب",
        "",
    ]
    out = ps._for_duration(120, rows, primary, primary, matrices)
    assert out[1] == "" and out[0] in ("امشب", "امروز")


def test_whole_song_alignment_with_repeated_phrases_and_empty_edges():
    rng = np.random.default_rng(163)
    for _ in range(250):
        a, b = [rng.integers(0, 4, size=rng.integers(25)).tolist() for _ in range(2)]
        # Independent scalar reference for unit-cost word alignment.
        costs = list(range(len(a) + 1))
        for j, y in enumerate(b):
            row = [j + 1]
            for i, x in enumerate(a):
                row.append(min(row[-1] + 1, costs[i + 1] + 1, costs[i] + (x != y)))
            costs = row
        spans = list(ps._disagreements(a, b))
        assert sum(max(j - i, v - u) for i, j, u, v in spans) == costs[-1]
        result = a.copy()
        for i, j, u, v in reversed(spans):
            result[i:j] = b[u:v]
        assert result == b


def test_gap_edits_and_low_support_never_drop_a_passage(monkeypatch):
    spans = [(0, 2), (2, 4), (4, 6)]
    lines = [
        ps._line(span, text) for span, text in zip(spans, ["یک دو", "", "سه چهار"], strict=True)
    ]
    hidden = dict(start=2, end=2, words=["روز"])
    crossing = dict(start=1, end=3, words=["عصر"])
    change = dict(start=0, end=1, words=["ماه"])
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.24)

    def apply(e, limit=6, blocked=None):
        return ps._merge_matched(lines, spans, [e], [1.0], limit, blocked or set(), None)

    for e in (hidden, crossing, change):
        assert apply(e) == lines
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.25)
    assert apply(change, blocked={"ماه"}) == lines
    assert apply(change, limit=0.5) == lines
    revised = apply(change)
    assert revised[0].text == "ماه دو" and revised[0].end == 2
    assert lines[0].text == "یک دو"
    assert revised[1:] == lines[1:]


def test_boundary_insertion_needs_support_from_the_correct_side(monkeypatch):
    spans = [(0, 2), (2, 4)]
    lines = [ps._line(span, text) for span, text in zip(spans, ["یک دو", "سه چهار"], strict=True)]
    em = ps.align.Emissions(np.zeros((200, 1)), 0.02, {}, 0, None, ps.CTC)
    idx = [0, 2, 4]
    edit = dict(start=2, end=2, words=["روز"])
    monkeypatch.setattr(ps, "ctc_costs", lambda m, v, texts: dict.fromkeys(texts, 0))
    assert ps._boundary_insertion(lines, spans, idx, edit, em) is None
    monkeypatch.setattr(
        ps, "ctc_costs", lambda m, v, texts: {t: float(not t.startswith("روز")) for t in texts}
    )
    assert ps._boundary_insertion(lines, spans, idx, edit, em) == 1


def test_refinement_respects_filtered_passages_and_invalid_features(monkeypatch):
    spans = [(0, 1), (1, 3)]
    lines = [ps._line(span, text) for span, text in zip(spans, ["کوه", "ابر"], strict=True)]
    em = ps.align.Emissions(np.zeros((150, 1)), 0.02, {}, 0, None, ps.CTC)
    n = len(ps.settings()[0]["matched"]["weights"])
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: 0.1 if line.start == 0 else 0.8)

    def refine():
        return ps._refine_matched(lines, spans, None, [], [], [], em, 6, set())

    item = dict(start=0, end=1, words=["مه"])

    def fake(audible, *args):
        assert not audible[0].words and audible[1].text == "ابر"
        return [item], np.ones((1, n))

    monkeypatch.setattr(ps, "_match_options", fake)
    monkeypatch.setattr(
        ps, "settings", lambda: ({"matched": {"weights": [0] * n, "offset": 1, "margin": 0}},)
    )
    assert [line.text for line in refine()] == ["کوه", "مه"]
    monkeypatch.setattr(ps, "_match_options", lambda *args: ([item], np.full((1, n), np.nan)))
    assert refine() is lines
    monkeypatch.setattr(ps, "_match_options", lambda *args: ([item], np.ones((1, n + 1))))
    assert refine() is lines


def test_acoustic_model_rejects_incorrect_digest(monkeypatch):
    import pytest

    pytest.importorskip("safetensors.torch")
    monkeypatch.setattr(ps, "settings", lambda: ({"auxiliary": {"sha256": "bad"}},))
    with pytest.raises(ValueError, match="Incorrect Persian acoustic model"):
        ps._letter_weights.__wrapped__()


def test_acoustic_projection_shape_and_padding():
    import pytest

    torch = pytest.importorskip("torch")
    weights = ps._letter_weights()
    assert sum(v.numel() for v in weights.values()) == 574692
    states = [torch.zeros((1, 60, 1280)) for _ in range(2)]
    short = ps._project_letters(states, 32)
    assert short.shape == (32, 36) and np.isfinite(short).all()
    for h in states:
        h[:, 32:, 0] = 10.0
    np.testing.assert_array_equal(short, ps._project_letters(states, 32))


def test_only_first_encoder_pass_is_kept_and_error_removes_hooks(monkeypatch):
    from types import SimpleNamespace

    import pytest

    layers = [None] * 30
    observers = {}

    class Layer:
        def __init__(self, i):
            self.index = i

        def register_forward_hook(self, fn):
            observers[self.index] = fn
            return SimpleNamespace(remove=lambda: observers.pop(self.index))

    for i in (20, 28):
        layers[i] = Layer(i)
    encoder = SimpleNamespace(layers=layers)
    model = SimpleNamespace(model=SimpleNamespace(encoder=encoder))
    monkeypatch.setattr(ps.asr, "_hf_model", lambda opts: (None, model))
    monkeypatch.setattr(ps, "_project_letters", lambda values, n: ([v.tag for v in values], n))
    capture = []
    observe = ps._capture_letters(capture)
    with observe(None, np.zeros(3201)):
        for step in (0, 1, 2):
            for i, hook in observers.items():
                value = SimpleNamespace(shape=(1, 1500, 1280), tag=(step, i))
                hook(None, (), value if i == 20 else (value,))
    assert capture == [([(0, 20), (0, 28)], 11)] and not observers
    with pytest.raises(RuntimeError, match="model failure"), observe(None, np.zeros(320)):
        raise RuntimeError("model failure")
    assert len(capture) == 1 and not observers
    with observe(None, np.zeros(320)):
        pass
    assert capture[-1] is None and not observers


def test_acoustic_evidence_respects_silence_and_partial_passages():
    alphabet = ps.settings()[0]["auxiliary"]["alphabet"]
    text = "آسمان آبی روشن روز"
    chars = ps.letters_of(text)
    labels = np.zeros(2 * len(chars), np.int32)
    labels[::2] = [alphabet.index(c) for c in chars]
    signal = np.eye(len(alphabet))[labels] * 9
    quiet = np.zeros_like(signal)
    decision = ps._letter_decision
    assert decision(text, "", quiet, quiet, alphabet, text) == text
    assert decision(text, "", quiet, signal, alphabet, "") == text
    assert decision(text, "", quiet, quiet, alphabet, "") == ""
    assert decision("", text, quiet, signal, alphabet, "") == ""
    assert decision("", text, quiet, signal, alphabet, text) == text
    assert decision("", text, quiet, quiet, alphabet, text) == ""
    assert decision(text, "آبی", quiet, quiet, alphabet, text) == text
    assert decision(text, "".join(text.split()), quiet, quiet, alphabet, text) == text


def test_incomplete_letter_capture_retains_original():
    original = ["اول", "دوم"]
    spans = [(0, 1), (1, 2)]
    for states in ([], [np.ones(5)], [np.ones(5), None]):
        assert ps._rescore_letters(None, spans, [], [], original, states) == (original, None)


def test_short_take_skips_whole_song_single_passage_and_silence(monkeypatch):
    def unexpected(*args):
        raise AssertionError("Attempted extra decoding")

    monkeypatch.setattr(ps, "music_pass", unexpected)
    for wave, spans, words in [
        (np.zeros(28 * ps.SR + 1), [(0, 7), (18, 24)], ["یک", "دو"]),
        (np.zeros(ps.SR), [(0, 1)], ["یک"]),
        (np.zeros(ps.SR), [(0, 0.25), (0.5, 1)], ["", ""]),
    ]:
        assert ps._short_alternative(wave, None, None, spans, words, set()) is words


def test_repartition_cannot_drop_a_passage_or_introduce_bad_timing(monkeypatch):
    spans = [(0.0, 1.0), (2.0, 3.0)]
    old = ["سبز", "آبی"]
    text = "کوه دریا"
    good = Lyrics([ps._line(span, t) for span, t in zip(spans, text.split(), strict=True)])
    active = [good, ps.align.AlignStats(2, [])]
    monkeypatch.setattr(ps.align, "align", lambda *args: tuple(active))
    monkeypatch.setattr(ps, "recover_timing", lambda em, aligned, stats: (aligned, stats))
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: 0.7)

    def trial():
        return ps._split_reading(None, spans, old, text, 6.0, 3.0)

    assert trial() == text.split()
    active[0] = Lyrics([ps._line(spans[0], text)])
    assert trial() is old
    active[0] = good
    active[1] = ps.align.AlignStats(1, [1])
    assert trial() is old
    active[1] = ps.align.AlignStats(2, [])
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: 0.1)
    assert trial() is old


def test_pooling_accounts_for_every_nonletter_and_merges_variants():
    em = ps.align.Emissions(
        np.empty((3, 6)), 0.02, {"<pad>": 0, "|": 1, "ا": 2, "آ": 3, "ب": 4, "x": 5}, 0, 1, ps.CTC
    )
    alphabet = ["", "ا", "ب"]
    _, groups = ps._letter_columns(em, alphabet)
    scores = np.log(np.array([[0.1, 0.1, 0.1, 0.2, 0.3, 0.2]], dtype=np.float32))
    p = np.exp(ps._pool_letters(scores, groups))
    np.testing.assert_allclose(p, [[0.4, 0.3, 0.3]], atol=0.001)


def test_retain_vocal_requires_two_acoustic_checks(monkeypatch):
    phrase = ps._line((0, 3), "امروز هوا ابریه")
    matched = ps._line((0, 3), "فردا هوا بارونیه")
    em, probe = object(), object()
    ratios = {(em, matched.text): 0.1, (em, phrase.text): 0.25, (probe, phrase.text): 0.40}
    monkeypatch.setattr(ps.align, "heard_ratio", lambda source, line: ratios[source, line.text])
    assert ps._retain_vocal(matched, phrase, em, probe) is phrase
    assert ps._retain_vocal(ps.Line(), phrase, em, probe) is phrase
    ratios[em, phrase.text] = 0.24
    assert ps._retain_vocal(matched, phrase, em, probe) is matched
    ratios[em, phrase.text] = 0.9
    ratios[probe, phrase.text] = 0.39
    assert ps._retain_vocal(matched, phrase, em, probe) is matched


def test_retain_vocal_preserves_audible_match_and_ignores_short_fragments(monkeypatch):
    original = ps._line((1, 3), "این یک آزمون است")
    matched = ps._line((1, 3), "این یک امتحان است")
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: 0.25 if line is matched else 1)
    assert ps._retain_vocal(matched, original, None, None) is matched
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: 0 if line is matched else 1)
    for text in ("", "من", "من اینجا"):
        assert ps._retain_vocal(matched, ps._line((1, 3), text), None, None) is matched


def test_cached_decoder_reads_first_encoder_output_and_removes_hook(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    hooks = {}

    def layer(key):
        def watch(fn):
            hooks[key] = fn
            return SimpleNamespace(remove=lambda: hooks.pop(key))

        return SimpleNamespace(register_forward_hook=watch)

    encoder = layer("all")
    encoder.layers = [layer(i) for i in range(30)]
    model = SimpleNamespace(model=SimpleNamespace(encoder=encoder))
    monkeypatch.setattr(ps.asr, "_hf_model", lambda opts: (None, model))
    monkeypatch.setattr(ps, "_project_letters", lambda values, n: n)
    states, cache = [], []
    observe = ps._capture_letters(states, cache)
    with observe(None, np.zeros(16000)):
        for pass_num in range(2):
            for hook in hooks.values():
                value = Mock()
                value.shape = (1, 1500, 1280)
                value.detach.return_value.cpu.return_value = pass_num
                hook(None, (), (value,))
    assert states == [50] and cache == [(1.0, 0)] and not hooks
    with observe(None, np.zeros(16000)):
        pass
    assert states[-1] is None and cache[-1] is None and not hooks


def test_alternate_skips_missing_states_and_quiet_passages(monkeypatch):
    import pytest

    def unexpected(*args):
        pytest.fail("decoder must stay off")

    monkeypatch.setattr(ps, "_plain_readings", unexpected)
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.24)
    monkeypatch.setattr(ps, "_letter_columns", lambda *args: (None, None))
    original = ["یک دو سه چهار"]
    for cache in ([], [None], [object()]):
        out = ps._alternate_vote(None, [(0, 2)], [], None, [object()], original, cache, set())
        assert out is original


def test_substitutions_keep_unaffected_half_spaces_and_prohibit_insertions_and_drops():
    from types import SimpleNamespace

    alphabet = ps.settings()[0]["auxiliary"]["alphabet"]
    score = SimpleNamespace(predict=lambda x: np.ones(len(x)))
    p = np.zeros((80, len(alphabet)), np.float32)
    before = "هفته‌ها گذشت و باران آمد"

    def run(alt):
        return ps._whole_vote([before, before, before, before, alt], p, p, alphabet, score)

    assert run("هفته‌ها گذشت و برف آمد") == "هفته‌ها گذشت و برف آمد"
    assert run("هفته‌ها گذشت و باران باز آمد") == before
    assert run("هفته‌ها گذشت و آمد") == before
    assert run("هفته‌ها گذشت و باران آمد") == before


def test_alternate_checks_new_audio_support_and_banned_words(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(ps, "_letter_columns", lambda *args: (None, None))
    monkeypatch.setattr(ps, "_pool_letters", lambda x, *args: x)
    monkeypatch.setattr(ps, "_plain_readings", lambda cache, opts: {0: ""})
    before, after = "هوا امروز ابری بود", "هوا دیروز ابری بود"
    monkeypatch.setattr(ps, "_whole_vote", lambda *args: after)
    em = SimpleNamespace(logprobs=np.zeros((2, 2)), frame_sec=0.02)
    opts = SimpleNamespace(max_words_per_second=6)
    inputs = (opts, [(0, 2)], [("", "", "", "")], em, [em.logprobs], [before], [object()])
    monkeypatch.setattr(ps.align, "heard_ratio", lambda _, line: float(line.text == before))
    assert ps._alternate_vote(*inputs, set()) == [before]
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 1.0)
    assert ps._alternate_vote(*inputs, {"دیروز"}) == [before]
    assert ps._alternate_vote(*inputs, set()) == [after]
    assert inputs[5] == [before]


def test_context_aligns_similar_substitutions_around_an_extra_word():
    src = ["سبز", "باران"]
    dst = ["سبز", "و", "بارون"]
    assert ps._network_partitions(src, dst) == [(0, 1, 0, 1), (1, 1, 1, 2), (1, 2, 2, 3)]
    assert ps._network_partitions([], dst) == [(0, 0, i, i + 1) for i in range(3)]
    assert ps._network_partitions(src, []) == [(i, i + 1, 0, 0) for i in range(2)]


def test_context_leaves_empty_passages_alone():
    base = [["یک", "دو"], [], ["سه", "چهار"]]
    reads = [[line] * 4 for line in base]
    _, _, choices, _ = ps._sheet_choices(base, reads, ["یک", "پنج", "سه", "شش"])
    assert choices[0] and not choices[1] and choices[2]
    assert all(b - a < 2 and 0 <= a <= b <= 2 for items in choices for a, b, _, _ in items)


def test_inserting_inside_one_word_preserves_other_half_spaces():
    text = "خانه‌ها کتاب‌ها"
    edits = [{"start": 1, "end": 1, "words": ["کتاب"]}]
    assert (
        ps._display_changes(ps._spelling_tokens(text), text.split(), [2, 2], edits, [0])
        == "خانه کتاب ها کتاب‌ها"
    )
    edits[0].update(start=2, end=2)
    assert (
        ps._display_changes(ps._spelling_tokens(text), text.split(), [2, 2], edits, [0])
        == "خانه‌ها کتاب کتاب‌ها"
    )


def test_aligned_context_preserves_spelling_and_requires_sound(monkeypatch):
    text = "آزمون من امروز برگزار شد"
    signed = "آزمون من فردا برگزار شد"
    original = [ps._line((0, 4), text)]
    ref = from_plain_text(signed)
    rows = [(text, "", text, text)]
    z = np.zeros((8, 36))
    inputs = (original, [(0, 4)], rows, [text], ref, None)
    assert ps._context_match(*inputs, [None], 6, set()) is original
    monkeypatch.setattr(ps, "_letter_columns", lambda *args: (None, None))
    monkeypatch.setattr(ps, "_passage_letters", lambda *args: z)
    edit = {"start": 2, "end": 3, "words": ["فردا"]}
    monkeypatch.setattr(ps, "_network_edit", lambda *args: ([edit], np.ones((1, 126))))
    cfg = {**ps.settings()[0], "network": {"weights": [0] * 126, "offset": 1.0}}
    monkeypatch.setattr(ps, "settings", lambda: (cfg,))
    monkeypatch.setattr(ps.align, "heard_ratio", lambda _, line: float(line.text == text))
    assert ps._context_match(*inputs, [z], 6, set()) == original
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 1.0)
    assert ps._context_match(*inputs, [z], 6, {"فردا"}) == original
    assert ps._context_match(*inputs, [z], 0.5, set()) == original
    assert ps._context_match(*inputs, [z], 6, set())[0].text == signed
    assert original[0].text == text
    cfg["network"]["weights"] = [0] * 125
    assert ps._context_match(*inputs, [z], 6, set()) == original


def test_spacing_only_change_is_not_a_lyric_substitution():
    w = ["یک", "روز", "آبی"]
    alphabet = ps.settings()[0]["auxiliary"]["alphabet"]
    mat = np.zeros((25, len(alphabet)), np.float32)
    opts = [(0, 2, ("یکروز",), {0: (1, True)})]
    edits, _ = ps._network_edit(w, [w] * 4, opts, mat, mat, alphabet, (w, [], 0))
    assert not edits


def test_spacing_uses_only_exact_character_runs():
    left = ["کتابخانه", "بزرگ"]
    right = ["کتاب", "خانه", "بزرگ"]
    options = ps._boundary_options(left, [right, ["دفتر", "خانه", "بزرگ"]])
    assert options == {(0, 1, ("کتاب", "خانه")): {0: 0}}
    assert ps._boundary_options(right, [left]) == {(0, 2, ("کتابخانه",)): {0: 0}}


def test_spacing_protects_verb_prefixes():
    for prefix in ["می", "نمی"]:
        candidates, _ = ps._boundary_features([prefix + "نویسم"], [[prefix, "نویسم"]])
        assert not candidates
        candidates, _ = ps._boundary_features([prefix, "نویسم"], [[prefix + "نویسم"]])
        assert not candidates


def test_spacing_parameters_and_numeric_features():
    cfg = ps.settings()[0]["spacing"]
    for w in (["اتاق", "کار"], ["اتاقکار"], ["آ"], []):
        a = ps._spacing_scores(w, cfg["alphabet"])
        assert a.shape == (len("".join(w)), 4) and np.isfinite(a).all()
    q = ps._spacing_scores(["اتاق", "کار"], cfg["alphabet"])
    np.testing.assert_array_equal(q, ps._spacing_scores(["اتاقکار"], cfg["alphabet"]))
    changes, x = ps._lexical_spacing(["اتاقکار"], [["اتاق", "کار"]] * 5, q, cfg["expand"])
    assert changes and x.shape == (len(changes), cfg["selector"]["n"])
    assert np.isfinite(ps.Frozen(cfg["selector"]).predict(x)).all()


def test_spacing_file_identity(monkeypatch):
    import pytest

    monkeypatch.setattr(ps, "settings", lambda: ({"spacing": {"sha256": "bad"}},))
    with pytest.raises(ValueError, match="Incorrect Persian spacing model"):
        ps._spacing_weights.__wrapped__()


def test_spacing_rejects_other_edits_and_preserves_input(monkeypatch):
    text = "کتابخانه بزرگ"
    line = ps._line((0, 2), text)
    ref = from_plain_text("کتاب خانه بزرگ")
    args = ([line], [(0, 2)], [(text, "", text, text)], [text], ref, None)
    assert ps._matched_spacing(*args[:-2], None, None, 5, set()) == [line]
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 1.0)
    monkeypatch.setattr(ps.Frozen, "predict", lambda self, x: np.ones(len(x)))
    e = dict(start=0, end=1, words=["کتاب", "خانه"])
    monkeypatch.setattr(ps, "_lexical_spacing", lambda *args: ([e], np.ones((1, 91))))
    assert ps._matched_spacing(*args, 5, set())[0].text == "کتاب خانه بزرگ"
    assert ps._matched_spacing(*args, 1, set()) == [line]
    assert ps._matched_spacing(*args, 5, {"کتاب"}) == [line]
    e["words"] = ["دفتر", "خانه"]
    assert ps._matched_spacing(*args, 5, set()) == [line]
    assert line.text == text


def test_context_mask_direction_and_cross_line_neighbors():
    from types import SimpleNamespace

    tok = SimpleNamespace(cls_token_id=101, sep_token_id=102, mask_token_id=103)
    codes = {"یک": [4], "کتاب": [5, 6], "دفتر": [7], "خوب": [8]}
    blocks = [
        dict(texts=["یک"], opts=[]),
        dict(texts=["کتاب خوب"], opts=[dict(start=0, end=1, words=["دفتر"])]),
    ]
    ids, pairs = ps._mask_plans(blocks, tok, codes.get)
    assert ((101, 4, 103, 103, 8, 102), 2) in ids
    assert ((101, 4, 5, 103, 8, 102), 3) in ids
    assert ((101, 4, 103, 6, 8, 102), 2) not in ids
    assert [[t for _, t in group] for group in pairs[0][0]] == [[5, 6], [4, 8], []]


def test_context_only_proposes_substitutions(monkeypatch):
    initial = ["یک", "کتاب", "خوب"]
    readings = [["یک", "دفتر", "خوب"], ["یک", "خوب"], ["یک", "کتاب", "خوب", "بود"], initial]
    cfg = ps.settings()[0]
    alphabet = cfg["auxiliary"]["alphabet"]
    p = np.zeros((36, len(alphabet)))
    blocks = ps._audio_changes([initial], [readings], [(p, p)], alphabet)
    assert any(e["words"] == ["دفتر"] for e in blocks[0]["opts"])
    assert all(e["start"] < e["end"] and e["words"] for e in blocks[0]["opts"])
    x = np.array(blocks[0]["features"])
    assert x.shape[1] + 24 == cfg["word_context"]["model"]["n"] == 153
    assert np.isfinite(x).all()
    assert not ps._audio_changes([initial], [readings], [None], alphabet)[0]["opts"]


def test_word_context_guards_and_missing_checkpoint(monkeypatch):
    from types import SimpleNamespace

    opts = SimpleNamespace(device="cpu", max_words_per_second=4)
    t = "یک کتاب خوب"
    inputs = (opts, [(0, 3)], [(t, "", t, t)], None, [np.zeros((4, 2))], [t], {0: t}, set())

    def unavailable(*a):
        raise OSError("offline cache")

    monkeypatch.setattr(ps, "_context_model", unavailable)
    assert ps._word_context(*inputs[:-2], {}, set()) == [t]
    assert ps._word_context(*inputs[:4], [None], *inputs[5:]) == [t]
    monkeypatch.setattr(ps, "_letter_columns", lambda *a: (None, None))
    monkeypatch.setattr(ps, "_passage_letters", lambda *a: np.zeros((4, 2)))
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *a: 1.0)
    assert ps._word_context(*inputs) == [t]


def test_word_context_filters_suppressed_and_inaudible_choices(monkeypatch):
    from types import SimpleNamespace

    opts = SimpleNamespace(device="cpu", max_words_per_second=4)
    t = "یک کتاب خوب"
    u = "یک دفتر خوب"
    inputs = (opts, [(0, 3)], [(t, "", t, t)], None, [np.zeros((4, 2))], [t], {0: t})
    candidate = dict(opts=[dict(start=1, end=2, words=["دفتر"])], features=[np.ones(129)])
    monkeypatch.setattr(ps, "_letter_columns", lambda *a: (None, None))
    monkeypatch.setattr(ps, "_passage_letters", lambda *a: np.zeros((4, 2)))
    monkeypatch.setattr(ps, "_context_model", lambda device: (None, None))
    monkeypatch.setattr(ps, "_suggest_words", lambda *a: None)
    monkeypatch.setattr(ps, "_audio_changes", lambda *a: [candidate])
    monkeypatch.setattr(ps, "_mask_plans", lambda *a: ({}, []))
    monkeypatch.setattr(ps, "_mask_scores", lambda *a: np.ones((1, 24)))
    monkeypatch.setattr(ps.Frozen, "predict", lambda *a: np.ones(1))
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: float(line.text == t))
    assert ps._word_context(*inputs, set()) == [t]
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *a: 1.0)
    assert ps._word_context(*inputs, {"دفتر"}) == [t]
    assert ps._word_context(*inputs, set()) == [u]
    assert inputs[5] == [t]
    monkeypatch.setattr(ps, "_mask_scores", lambda *a: np.full((1, 24), np.nan))
    assert ps._word_context(*inputs, set()) == [t]


def test_context_model_release(monkeypatch):
    context = lru_cache(1)(lambda: object())
    context()
    monkeypatch.setattr(ps, "_context_model", context)
    memory._drop_caches()
    assert context.cache_info().currsize == 0


def test_word_boundary_search_never_edits_letters():
    w = ["اتاقکار", "کنار", "در"]
    reads = [["اتاق", "کار", "کنار", "در"]] * 5
    blocks = ps._segmentation_options([w], [reads], ps.settings()[0]["spacing"]["alphabet"])
    block = blocks[0]
    assert block["opts"] and all("".join(s.split()) == "".join(w) for s in block["texts"])
    assert all(len(x) == 40 for x in block["features"])
    x = np.zeros((1, 64))
    model = ps.settings()[0]["segmentation"]["model"]
    assert model["n"] == x.shape[1] and np.isfinite(ps.Frozen(model).predict(x)).all()


def test_boundary_recheck_respects_input_audio_and_suppression(monkeypatch):
    old = "کتابخانه بزرگ"
    new = "کتاب خانه بزرگ"
    reads = [[new.split()] * 5]
    entry = dict(start=0, end=1, words=["کتاب", "خانه"])

    def mock(*args):
        return [dict(opts=[entry], features=[np.ones(40)])]

    monkeypatch.setattr(ps, "_segmentation_options", mock)
    monkeypatch.setattr(ps, "_mask_plans", lambda *a: ({}, []))
    monkeypatch.setattr(ps, "_mask_scores", lambda *a: np.ones((1, 24)))
    monkeypatch.setattr(ps.Frozen, "predict", lambda *a: np.ones(1))
    args = ([old], reads, [(0, 2)], None)
    end = ((None, None), ps.settings()[0]["segmentation"]["model"], 0.1)
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: float(line.text == old))
    assert ps._resegment(*args, 3, set(), *end) == [old]
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *a: 1.0)
    assert ps._resegment(*args, 3, {"خانه"}, *end) == [old]
    assert ps._resegment(*args, 1, set(), *end) == [old]
    assert ps._resegment(*args, 3, set(), *end) == [new]
    entry["words"] = ["اتاق"]
    assert ps._resegment(*args, 3, set(), *end) == [old]
    assert args[0] == [old]


def test_matched_boundaries_keep_inaudible_lines_and_do_not_touch_files(monkeypatch):
    text = "کتابخانه بزرگ"
    ref = from_plain_text(text)
    line = ps._line((0, 2), text)
    args = ([line], ([text], "cpu"), [(text, "", text, text)], [(0, 2)])
    assert ps._matched_boundaries(*args, None, None, 3, set()) == [line]
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *a: 0.0)
    assert ps._matched_boundaries(*args, ref, None, 3, set()) == [line]
    assert line.text == text


def test_optional_boundary_model_can_be_missing(monkeypatch):
    from types import SimpleNamespace

    text = ["یک کتاب خوب"]

    def fail(device):
        raise OSError("offline")

    monkeypatch.setattr(ps, "_context_model", fail)
    assert ps._audio_boundaries(
        text, SimpleNamespace(device="cpu"), [], text, {0: text[0]}, [], None, set()
    ) == (text, None)
    assert ps._audio_boundaries(text, None, [], text, {}, [], None, set()) == (text, None)


def test_support_alignment_reconstructs_edit_cost():
    rng = np.random.default_rng(412)
    for _ in range(350):
        u, v = ["".join(rng.choice(list("abcd"), size=rng.integers(0, 40))) for _ in range(2)]
        words, gaps = ps._support_mapping(u, v)
        assert len(words) == len(u)
        seen = []
        cost = 0
        for i, j in enumerate(words):
            if j < 0:
                cost += 1
            else:
                seen.append(j)
                cost += int(u[i] != v[j])
        assert seen == sorted(seen)
        for pos, a, b in gaps:
            assert 0 <= pos <= len(u) and 0 <= a < b <= len(v)
            cost += b - a
            seen.extend(range(a, b))
        assert sorted(seen) == list(range(len(v)))
        assert cost == ps.Levenshtein.distance(u, v)


def test_acoustic_peak_confidence_handles_insertions_and_blank_audio():
    alphabet = ps.settings()[0]["auxiliary"]["alphabet"]
    x = np.zeros((48, len(alphabet)), dtype=np.float32)
    z = np.zeros_like(x)
    z[1:4, 2] = 6
    z[7, 2] = 5
    z[8:11, 1] = 5
    heard, weights, length = ps._peak_tracks(x, z, alphabet)[1]
    assert length.tolist() == [3, 1, 3] and heard == alphabet[2] * 2 + alphabet[1]
    assert 0 < min(weights) < max(weights) <= 1
    words = ["در", "خانه"]
    opts = [dict(start=1, end=1, words=["این"]), dict(start=0, end=1, words=[])]
    features = ps._peak_features(words, opts, [words] * 4, x, z, alphabet)
    assert features.shape == (2, 164) and np.isfinite(features).all()
    cfg = ps.settings()[0]["confidence"]
    assert len(cfg["weights"]) == 126 + features.shape[1] + 24 and cfg["cut"] == -0.1


def test_correction_needs_agreement_and_timing(monkeypatch):
    span = (0, 2)
    text = "در خانه"
    original = ps._line(span, text)
    x = np.zeros((1, 314))
    x[0, 0] = 1
    cfg = dict(offset=1.0, weights=np.zeros(314), cut=0.0)
    block = dict(opts=[dict(start=1, end=1, words=["این"])], features=x, texts=[text])

    def check(banned=None, rate=3):
        return ps._adjust_support(block, cfg, original, span, None, banned or set(), rate)

    monkeypatch.setattr(ps.align, "heard_ratio", lambda *a: 1.0)
    assert check().text == "در این خانه"
    assert check(rate=1) is original and check({"این"}) is original
    for col in (22, 26):
        x[0, col] = -1.0
        assert check() is original
        x[0, col] = 0.0
    monkeypatch.setattr(ps.align, "heard_ratio", lambda em, line: float(line.text == text))
    assert check() is original
    x[0, 26] = np.nan
    assert check() is original and original.text == text


def test_missing_or_invalid_states_preserve_match():
    lines = [ps._line((0, 3), "در خانه")]
    for states in (None, [], [None], [np.array([[np.nan]])]):
        assert (
            ps._check_matched_words(lines, [], [], [], None, 3, set(), None, states, ["در خانه"])
            is lines
        )


def test_signed_bucket_matches_training_for_persian_unicode():
    cases = ["abcd", "تست", "شروع", "پیشوند", "123456789"]
    assert [ps._character_bucket(key) for key in cases] == [
        (26474, 1),
        (11471, -1),
        (14443, -1),
        (23701, 1),
        (3198, -1),
    ]


def test_morphology_evidence_is_reversible_and_requires_identical_letters():
    w = ["در", "کتابخانه", "نشست"]
    e = {"start": 1, "end": 2, "words": ["کتاب", "خانه"]}
    v = ps.changed(w, e).split()
    r = {"start": 1, "end": 3, "words": ["کتابخانه"]}
    a = ps._character_evidence(w, e)
    b = ps._character_evidence(v, r)
    assert a and a == {k: -val for k, val in b.items()}
    assert ps._character_evidence(w, {**e, "words": ["جای"]}) == {}
    model = ps.settings()[0]["morphology"]
    assert len(model["characters"]) == 32768
    score = ps._morphology_scores(model, w, [e], np.zeros((1, 64)))
    reverse = ps._morphology_scores(model, v, [r], np.zeros((1, 64)))
    assert np.isfinite(score).all()
    np.testing.assert_allclose(score + reverse, 2 * model["offset"], atol=1e-10)


def test_boundary_model_can_run_without_optional_character_weights(monkeypatch):
    cfg = ps.settings()[0]
    monkeypatch.delitem(cfg, "morphology")
    monkeypatch.setattr(ps, "_segmentation_options", lambda *a: [dict(opts=[])])
    base = ["یک کتاب"]
    assert (
        ps._resegment(base, [[["یک", "کتاب"]] * 5], [(0, 2)], None, 3, set(), (None, None), None, 0)
        == base
    )


def test_sung_tail_requires_dense_sound_and_ignores_silence():
    from types import SimpleNamespace

    matrix = np.zeros((240, 3))
    em = SimpleNamespace(logprobs=matrix, frame_sec=0.05, blank_id=0, delim_id=1)
    assert ps._ending_regions(7.0, 12.0, em) == []
    matrix[145:170:2, 1] = 1
    assert ps._ending_regions(7.0, 12.0, em) == []
    matrix[145:170:2, 2] = 2
    spans = ps._ending_regions(7.0, 12.0, em)
    assert len(spans) == 1
    assert 7.0 <= spans[0][0] < spans[0][1] <= 12.0
    assert ps._ending_regions(9.5, 12.0, em) == []


def test_second_decoder_and_acoustic_support_required_for_final_words():
    text = "یک کتاب"
    alphabet = ["", *sorted(set(ps.letters_of(text)))]
    labels = [alphabet.index(c) for c in ps.letters_of(text)]
    p = np.eye(len(alphabet))[np.ravel([[0, k] for k in labels])]

    def ending(a, b, rate=4, banned=None, m=p):
        return ps._ending_text([a, b], m, m, alphabet, (0, 1), rate, banned or set())

    assert ending(text, text) == text
    assert not ending(text, "")
    assert not ending(text, "روز شنبه")
    assert not ending(text, text, m=np.zeros_like(p))
    assert not ending(text, text, rate=1)
    assert not ending(text, text, banned={"کتاب"})


def test_gap_review_does_not_run_without_context_or_good_states():
    src = ["یک کتاب"]
    assert ps._patch_gaps(src, [], {}, [], None, [], None, set()) is src
    assert ps._patch_gaps(src, [], {0: "یک"}, [], None, [None], None, set()) is src


def test_gap_model_numeric_export():
    cfg = ps.settings()[0]["gaps"]
    scores = ps.Frozen(cfg).predict(np.zeros((2, 314)))
    assert len(scores) == 2 and scores[0] == scores[1] and np.isfinite(scores).all()


def test_confirmed_ending_should_only_undo_a_match_introduced_repeat(monkeypatch):
    original = "اول متن همین سه کلمه"
    tail = "آخر همین بخش خوب"
    span = (0, 8)
    copy = ps._line((9, 12), tail)
    false_repeat = ps._line(span, original + " " + tail)
    sheet = from_plain_text(original + " " + tail)
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.8)
    recovered = ps._keep_single_ending(false_repeat, span, original, [copy], sheet, None)
    assert recovered.text == original
    assert (recovered.start, recovered.end) == span
    assert copy.text == tail and copy.start == 9
    assert false_repeat.text == original + " " + tail
    for voice, ref in [
        (false_repeat.text, sheet),
        (original, from_plain_text(original + " " + tail + " " + tail)),
        (original, from_plain_text("یک روز متفاوت " + tail)),
        ("متن کوتاه", sheet),
    ]:
        assert ps._keep_single_ending(false_repeat, span, voice, [copy], ref, None) is false_repeat


def test_weak_or_ambiguous_endings_keep_previous_match(monkeypatch):
    original, tail = "اول متن همین بخش", "کلمه های بعدی"
    span = (0, 8)
    sheet = from_plain_text(original + " " + tail)
    copy = ps._line((9, 12), tail)
    candidate = ps._line(span, original + " " + tail)
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.2)
    for extra in [[], [copy], [copy, copy]]:
        assert ps._keep_single_ending(candidate, span, original, extra, sheet, None) is candidate


def test_single_letter_costs_match_direct_alignment():
    import pytest

    for original in ["کتاب", "روز", "باران", "ب", ""]:
        base = "ب" + original + "ت"
        edits = []
        expected = []
        for i in range(len(original) + 1):
            for width, add in ((0, "ی"), (1, ""), (1, "ت")):
                if i + width > len(original):
                    continue
                choice = original[:i] + add + original[i + width :]
                if choice == original:
                    continue
                edits.append(ps._single_letter(1, original, choice))
                expected.append("ب" + choice + "ت")
        for target in ("", "ت", "یک کتاب", "ت" * 75, base[::-1]):
            scores = ps._distance_gains(base, target, edits)
            diff = ps.Levenshtein.distance(base, target)
            assert scores.tolist() == [diff - ps.Levenshtein.distance(t, target) for t in expected]
    with pytest.raises(ValueError):
        ps._single_letter(0, "روز", "کتاب")


def test_spelling_index_only_uses_one_changed_letter():
    class Tokens:
        @staticmethod
        def get_vocab():
            return {"کتاب": 1, "کباب": 2, "کتابی": 3, "تاب": 4, "##کتاب": 5, "a": 6}

    vocab, nearby = ps._spelling_index(Tokens())
    assert set(vocab.values()) == {1, 2, 3, 4}
    assert set(nearby("کتاب")) == {"کباب", "کتابی", "تاب"}


def test_letter_edit_guard_preserves_unheard_and_unsupported_words(monkeypatch):
    span = (0.0, 3.0)
    line = ps._line(span, "یک کتاب")
    features = np.zeros(338)
    features[0] = 1
    block = {
        "texts": [line.text],
        "opts": [dict(start=1, end=2, words=["کباب"])],
        "features": [features],
    }
    model = dict(weights=np.zeros(338), offset=2.0)

    def select(kind, banned=None):
        return ps._adjust_support(block, model, line, span, None, banned or set(), 4, spelling=kind)

    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.9)
    assert select("audio").text == "یک کباب"
    assert select("matched") is line
    features[296] = 1
    assert select("matched").text == "یک کباب"
    assert select("matched", {"کباب"}) is line
    features[26] = -1
    assert select("matched") is line
    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.1)
    assert select("audio") is line
    assert line.text == "یک کتاب"


def test_spelling_numeric_weights_and_missing_signals():
    cfg = ps.settings()[0]["neighbors"]
    for mode in ("matched", "audio"):
        model = cfg[mode]
        assert len(model["weights"]) == 338 and np.isfinite(model["weights"]).all()
        assert np.isfinite(model["offset"])
    src = [ps._line((0, 3), "یک کتاب")]
    assert ps._review_spelling(src, [], [""], [], None, [None], 3, set()) is src


def test_pair_classifier_export():
    pair = ps.settings()[0]["pairs"]
    assert len(pair["matched"]["weights"]) == 335
    score = ps.Frozen(pair["audio"]).predict(np.zeros((3, 335)))
    assert len(score) == 3 and np.isfinite(score).all()


def test_split_and_merge_require_two_letter_scores(monkeypatch):
    span = (0, 4)
    line = ps._line(span, "او کتابی دارد")
    feat = np.zeros(335)
    feat[0] = 2
    block = {
        "texts": [line.text],
        "opts": [dict(start=1, end=2, words=["کتاب", "و"])],
        "features": [feat],
    }
    model = dict(weights=np.zeros(335), offset=2.0)

    def select(rate=4, banned=None):
        return ps._adjust_support(
            block, model, line, span, None, banned or set(), rate, spelling="pair_matched"
        )

    monkeypatch.setattr(ps.align, "heard_ratio", lambda *args: 0.9)
    assert select().text == "او کتاب و دارد"
    assert select(rate=0.75) is line
    assert select(banned={"و"}) is line
    for idx in (22, 26):
        feat[idx] = -1
        assert select() is line
        feat[idx] = 0
    assert line.text == "او کتابی دارد"


def test_joint_proposals_preserve_exact_one_letter_distance(monkeypatch):
    class Tokens:
        @staticmethod
        def get_vocab():
            return {"کتاب": 1, "کتابی": 2, "تو": 3, "من": 4, "ما": 5, "نو": 6}

    vocab = ps._spelling_index(Tokens())
    signal = np.zeros((6, 3))
    for old, new in [
        (["من", "کتابنو"], ["من", "کتاب", "تو"]),
        (["من", "کتا", "پ"], ["من", "کتاب"]),
    ]:
        monkeypatch.setattr(ps, "_letter_path", lambda *args, row=new: "".join(row))
        rows = list(ps._pair_proposals([old], [(signal, signal)], [[new] * 4], [], vocab))
        assert rows[0]
        for (a, b, choice), features in rows[0].items():
            assert {b - a, len(choice)} == {1, 2}
            assert len(features) == 21
            assert ps.Levenshtein.distance("".join(old[a:b]), "".join(choice)) == 1
