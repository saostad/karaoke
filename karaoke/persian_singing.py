"""Persian singing recognizer. Frozen numeric selector, local inference only.

Audio recognition uses the vocal waveform and other recognizers' proposals.
Optional automatic lyric matching checks a separate reference against the vocals.
No training transcripts or song vocabulary are shipped with the selectors.
"""

from __future__ import annotations

import itertools
import json
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import replace
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import align, correct
from . import transcribe as asr
from .lyrics import Line, Lyrics, Word, bare_word
from .vocals import split_long, vocal_regions

MODEL_ID = "saostad/persian-karaoke-asr"
GIVIA = "givia/whisper-large-v3-turbo-persian"
TARANEH = "areffarhadi/Taraneh-WMedium"
MUSIC_REV = "09b6de55ecb64bb450360dbd30a7d3d88d08165b"
CTC = "jonatasgrosman/wav2vec2-large-xlsr-53-persian"
SR = 16000
HOP = SR // 20
CONFIGS = {"breath": (12, True)}


class Levenshtein:
    """Bit-parallel unit edit distance for short normalized passages."""

    @staticmethod
    def distance(a, b):
        if len(a) > len(b):
            a, b = b, a
        if not a:
            return len(b)
        bits = {}
        for i, ch in enumerate(a):
            bits[ch] = bits.get(ch, 0) | (1 << i)
        high = 1 << (len(a) - 1)
        score = len(a)
        pos, neg = -1, 0
        for token in b:
            equal = bits.get(token, 0)
            match = equal | neg
            change = (((equal & pos) + pos) ^ pos) | equal
            plus = neg | ~(change | pos)
            minus = change & pos
            score += bool(plus & high) - bool(minus & high)
            plus = (plus << 1) | 1
            pos = (minus << 1) | ~(match | plus)
            neg = plus & match
        return score

    @staticmethod
    def normalized_similarity(a, b):
        return 1.0 - Levenshtein.distance(a, b) / max(len(a), len(b), 1)


def letters_of(s):
    s = s.lower().translate(str.maketrans("يكأإآؤى", "یکاااوی"))
    return "".join(c for c in s if c.isalnum())


def hits(em, start=0, end=None):
    last = None
    out = []
    lo = max(0, int(start / em.frame_sec))
    hi = None if end is None else int(end / em.frame_sec) + 1
    for k in em.logprobs[lo:hi].argmax(axis=1).tolist():
        if k != last and k not in (em.blank_id, em.delim_id):
            out.append(k)
        last = k
    return out


def supported(text, heard, threshold):
    """Normalized letter agreement with independent greedy Persian CTC output."""
    letters = letters_of(text)
    if not letters:
        return False
    return Levenshtein.normalized_similarity(letters, heard) >= threshold


def trim_loops(text, heard):
    """Remove a third or later consecutive copy only when it conflicts with the audio."""
    words = text.split()
    norm = list(map(letters_of, words))
    for size in range(1, 5):
        i = 2 * size
        while i + size <= len(words):
            pattern = norm[i - size : i]
            if norm[i - 2 * size : i - size] == pattern == norm[i : i + size]:
                before = Levenshtein.distance("".join(norm), heard)
                shorter = norm[:i] + norm[i + size :]
                after = Levenshtein.distance("".join(shorter), heard)
                if before - after >= max(1, 0.45 * len("".join(pattern))):
                    del words[i : i + size]
                    norm = shorter
                    continue
            i += 1
    return " ".join(words)


def word_list(text):
    return [w for w in text.split() if letters_of(w)]


def revise(anchor, alternative, heard, other, weight, margin):
    """Consider differences between complete words, keeping the anchor in a tie.

    Test each replacement in context. Score it by edit distance to the two
    other observations, without access to any lyric reference.
    """
    from difflib import SequenceMatcher

    source = word_list(anchor)
    target = word_list(alternative)
    if not source or not target:
        return anchor
    other = letters_of(other)

    def cost(seq):
        key = letters_of(" ".join(seq))
        return Levenshtein.distance(key, heard) + weight * Levenshtein.distance(key, other)

    edits = SequenceMatcher(
        None, list(map(letters_of, source)), list(map(letters_of, target)), autojunk=False
    )
    current = source
    distance = cost(current)
    for op, a, b, c, d in reversed(edits.get_opcodes()):
        if op == "equal":
            continue
        candidate = current[:a] + target[c:d] + current[b:]
        diff = Levenshtein.distance(
            letters_of(" ".join(source[a:b])), letters_of(" ".join(target[c:d]))
        )
        if diff == 0:
            continue
        score = cost(candidate)
        if distance - score > margin * diff:
            current = candidate
            distance = score
    return " ".join(current) if current is not source else anchor


def boundaries(x, config, uniform=False):
    """Find a lowest-cost path through quiet cuts. Every sample belongs to one piece.

    Sample the loudness every 50 ms. Score a boundary on both an 80 ms core
    and a half-second neighbourhood to distinguish a breath from a zero crossing.
    Keep at least two seconds on each side of an internal boundary.
    """
    cap, gap_bonus = CONFIGS[config]
    n = len(x)
    if n == 0:
        raise ValueError("Empty passage")
    if n <= 4 * SR or (not gap_bonus and n <= cap * SR):
        return [0, n]
    ticks = np.arange(2 * SR, n - 2 * SR + 1, HOP)
    energy = np.empty(n + 1, dtype=np.float64)
    energy[0] = 0
    np.cumsum(np.square(x, dtype=np.float64), out=energy[1:])

    def rms(radius):
        return np.sqrt((energy[ticks + radius] - energy[ticks - radius]) / (2 * radius))

    core = rms(round(0.04 * SR))
    wide = rms(round(0.25 * SR))
    peak = max(1e-6, float(np.percentile(core, 95)))
    # A quiet cut costs less than a loud one. A strong gap may justify a cut
    # even if the entire passage is below the maximum length.
    quiet = np.clip(-np.log10(np.maximum(1e-6, core / peak)) / 2, 0, 1)
    gap = np.clip(-np.log10(np.maximum(1e-6, wide / peak)) / 2, 0, 1)
    boundary_cost = 2.1 - 1.1 * quiet - 0.45 * gap
    if gap_bonus and peak > 1e-5:
        boundary_cost -= 1.3 * np.clip((gap - 0.50) / 0.4, 0, 1)
    points = np.r_[0, ticks, n]
    cost = np.full(len(points), np.inf)
    cost[0] = 0
    back = np.zeros(len(points), dtype=int)
    target = cap * 0.77
    for j, point in enumerate(points[1:], 1):
        start = np.searchsorted(points, point - cap * SR)
        stop = np.searchsorted(points, point - 2 * SR, side="right")
        length = (point - points[start:stop]) / SR
        trial = cost[start:stop] + 0.55 * ((length - target) / target) ** 2
        index = int(np.argmin(trial))
        cost[j] = trial[index] + (boundary_cost[j - 1] if j <= len(ticks) else 0.0)
        back[j] = start + index
    if not np.isfinite(cost[-1]):
        raise ValueError("No valid cut")
    cuts = [n]
    j = len(points) - 1
    while j:
        j = int(back[j])
        cuts.append(int(points[j]))
    if uniform:
        return [round(i * n / (len(cuts) - 1)) for i in range(len(cuts))]
    return cuts[::-1]


def frame_slices(matrix, windows, seconds):
    dt = seconds / len(matrix)
    return [matrix[max(0, int(a / dt)) : int(b / dt)] for a, b, _ in windows]


def normalized_probs(logp, vocab):
    """Fold the word boundary into blank and aggregate equivalent Persian characters."""
    cols = {}
    for c, i in vocab.items():
        label = letters_of(c) if len(c) == 1 else ""
        cols.setdefault(label, []).append(i)
    if set(range(logp.shape[1])) != {i for col in cols.values() for i in col}:
        raise ValueError("Wrong frame vocabulary")
    symbols = [""] + sorted(set(cols) - {""})
    result = np.empty((len(logp), len(cols)), np.float32)
    for k, s in enumerate(symbols):
        idx = cols[s]
        result[:, k] = (
            logp[:, idx[0]] if len(idx) == 1 else np.logaddexp.reduce(logp[:, idx], axis=1)
        )
    return result, {s: i for i, s in enumerate(symbols)}


def ctc_costs(logp, vocab, texts):
    """Exact forward CTC loss relative to the greedy path. Preserve letter repeats."""
    import torch

    if not len(logp):
        return {s: 25.0 * len(s) for s in texts}
    matrix, codec = normalized_probs(logp, vocab)
    paths = {}
    for key in texts:
        ids = tuple(codec[c] for c in key if c in codec)
        paths.setdefault(ids, []).append(key)
    possible = [
        p for p in paths if len(p) + sum(a == b for a, b in itertools.pairwise(p)) <= len(logp)
    ]
    # Unknown letters and infeasible paths must not get a zero cost.
    cost = {s: 25.0 * len(s) + len(logp) for s in texts}
    if possible:
        x = torch.from_numpy(matrix)
        n = len(possible)
        targets = torch.tensor([i for row in possible for i in row], dtype=torch.long)
        losses = torch.nn.functional.ctc_loss(
            x[:, None, :].expand(-1, n, -1),
            targets,
            [len(x)] * n,
            list(map(len, possible)),
            blank=0,
            reduction="none",
        )
        for p, value in zip(possible, losses.tolist(), strict=True):
            for key in paths[p]:
                cost[key] = float(
                    value + matrix.max(1).sum(dtype=np.float64) + 15.0 * (len(key) - len(p))
                )
    return cost


def loop_count(s):
    """Number of characters copied beyond a second consecutive occurrence."""
    return max([0] + [len(m[0]) - 2 * len(m[1]) for m in re.finditer(r"(.{2,28}?)\1{2,}", s)])


SOURCES = ("stock", "adapted", "whole", "base", "cut", "short", "dual")

COLUMNS = (
    "ctc",
    "heard",
    "length",
    "loops",
    "size",
    "size_relative",
    "end",
    "begin",
    "replace_all",
    "deletion",
    "insertion",
    "density",
    "duration",
    "cost",
    "target_cost",
    "heard_distance",
    "length_deficit",
    "previous_empty",
    "repeat_context",
    "motif_support",
    "agreement",
)


def variants(texts):
    """Propose whole-word changes. Retain provenance even if multiple sources agree."""
    anchor = word_list(texts["current"])
    left = list(map(letters_of, anchor))
    proposals = {}

    def add(a, b, words, src):
        key = "".join(map(letters_of, words))
        if key == "".join(left[a:b]):
            return
        pos = (a, b, key)
        if pos not in proposals:
            proposals[pos] = {"start": a, "end": b, "words": words, "sources": []}
        if src not in proposals[pos]["sources"]:
            proposals[pos]["sources"].append(src)

    for src in SOURCES:
        if src not in texts:
            continue
        alt = word_list(texts[src])
        right = list(map(letters_of, alt))
        if "".join(left) == "".join(right):
            continue
        add(0, len(left), alt, src)
        ops = SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
        for op, a, b, c, d in ops:
            if op != "equal":
                add(a, b, alt[c:d], src)
    return anchor, list(proposals.values())


def changed(anchor, edit):
    return " ".join(anchor[: edit["start"]] + edit["words"] + anchor[edit["end"] :])


def select_edits(edits, gains):
    """Exact weighted interval scheduling. Inserts reserve their boundary, too."""
    intervals = []
    for i, (edit, gain) in enumerate(zip(edits, gains, strict=True)):
        if not np.isfinite(gain) or gain <= 0:
            continue
        a, b = edit["start"], edit["end"]
        if a < 0 or b < a:
            raise ValueError("Bad word span")
        start, end = (2 * a, 2 * a) if a == b else (2 * a + 1, 2 * b - 1)
        intervals.append((end, start, i, float(gain)))
    intervals.sort()
    ends = [i[0] for i in intervals]
    best = [(0.0, [])]
    for _, start, i, w in intervals:
        value, ids = best[bisect_left(ends, start)]
        best.append((value + w, ids + [i]) if value + w > best[-1][0] else best[-1])
    return best[-1][1]


def apply(anchor, edits, indices):
    if not indices:
        return " ".join(anchor)
    result = []
    at = 0
    for i in indices:
        edit = edits[i]
        if edit["start"] < at:
            raise ValueError("Conflicting edits")
        result += anchor[at : edit["start"]] + edit["words"]
        at = edit["end"]
    return " ".join(result + anchor[at:])


def motifs(texts):
    """Support for a phrase recurring in other passages, counted once per passage."""
    counts = Counter()
    for t in texts:
        seen = set()
        for name in ("stock", "adapted", "whole", "cut"):
            key = letters_of(t.get(name, ""))
            seen.update(key[i : i + 6] for i in range(len(key) - 5))
        counts.update(seen)
    return counts


def evidence(texts, heard, logp, vocab, counts):
    anchor, edits = variants(texts)
    if not edits:
        return {"anchor": anchor, "edits": [], "x": [], "sizes": []}
    keys = {k: letters_of(t) for k, t in texts.items()}
    before = keys["current"]
    candidates = [letters_of(changed(anchor, e)) for e in edits]
    lp = ctc_costs(logp, vocab, list(dict.fromkeys([*keys.values(), *candidates])))
    score = Levenshtein.distance
    dist = {k: score(before, s) for k, s in keys.items()}
    heard_base = score(before, heard)
    loops = loop_count(before)
    sec = max(1, len(logp) / 50.0)
    z = max(6, len(heard), len(before))

    def support(x):
        return sum(counts.get(x[i : i + 6], 0) >= 2 for i in range(len(x) - 5))

    prior = support(before)
    x = []
    sizes = []
    for e, after in zip(edits, candidates, strict=True):
        n = max(1, score(before, after))
        a, b = e["start"], e["end"]
        deleted = letters_of(" ".join(anchor[a:b]))
        inserted = letters_of(" ".join(e["words"]))
        context = before.replace(deleted, "", 1) if deleted else before
        row = [
            (lp[after] - lp[before]) / n,
            (score(after, heard) - heard_base) / n,
            (len(after) - len(before)) / n,
            (loop_count(after) - loops) / n,
            np.log1p(n),
            n / z,
            float(b == len(anchor)),
            float(a == 0),
            float(a == 0 and b == len(anchor)),
            float(not inserted),
            float(a == b),
            len(heard) / sec,
            sec,
            lp[before] / z,
            lp[after] / z,
            heard_base / z,
            (len(heard) - len(before)) / z,
            float(not before),
            float(len(inserted) >= 4 and inserted in context)
            - float(len(deleted) >= 4 and deleted in context),
            (support(after) - prior) / n,
            len(e["sources"]),
        ]
        if len(row) != len(COLUMNS):
            raise ValueError("Unlabeled features")
        for src in SOURCES:
            if src not in texts:
                continue
            source = keys[src]
            row += [
                float(src in e["sources"]),
                (score(after, source) - dist[src]) / n,
                dist[src] / z,
                lp[source] / z,
                len(source) / z,
                score(heard, source) / z,
            ]
        sizes.append(n)
        x.append([round(float(np.clip(v, -50, 50)), 5) for v in row])
    return {"anchor": anchor, "edits": edits, "x": x, "sizes": sizes}


def predict(rows, model):
    x = [f for items in rows.values() for t in items for f in t["x"]]
    stream = iter(model.predict(np.array(x)).tolist() if x else [])
    return {sid: [[next(stream) for _ in t["edits"]] for t in items] for sid, items in rows.items()}


def transcript(item, pred, margin):
    gains = [-(change + margin) * n for change, n in zip(pred, item["sizes"], strict=True)]
    return apply(item["anchor"], item["edits"], select_edits(item["edits"], gains))


class Frozen:
    """Purely numeric, forward-only traversal. No pickle or training examples."""

    def __init__(self, data):
        self.offset = data["offset"]
        self.n = data["n"]
        self.trees = data["trees"]
        for tree in self.trees:
            if not tree:
                raise ValueError("Empty decision tree")
            for i, node in enumerate(tree):
                if len(node) == 1:
                    continue
                if len(node) != 4 or not (
                    0 <= node[0] < self.n and i < node[2] < len(tree) and i < node[3] < len(tree)
                ):
                    raise ValueError("Invalid decision tree")

    def predict(self, x):
        x = np.asarray(x, dtype=np.float64)
        if x.ndim != 2 or x.shape[1] != self.n or not np.isfinite(x).all():
            raise ValueError("Unexpected selector features")
        result = np.full(len(x), self.offset, dtype=np.float64)
        for j, row in enumerate(x.tolist()):
            for tree in self.trees:
                node = tree[0]
                while len(node) != 1:
                    node = tree[node[2] if row[node[0]] <= node[1] else node[3]]
                result[j] += node[0]
        return result


def restore_omission(text, cut, heard, matrix, vocab):
    """Accept substantial extra material only with strong independent audio support."""
    current, alternate = letters_of(text), letters_of(cut)
    extra = len(alternate) - len(current)
    if extra < max(8, 0.20 * len(alternate)) or not len(matrix):
        return text
    distance = Levenshtein.distance(heard, alternate)
    if distance > 0.35 * max(len(heard), len(alternate)):
        return text
    if Levenshtein.distance(heard, current) - distance < 0.5 * extra:
        return text
    costs = ctc_costs(matrix, vocab, [current, alternate])
    if costs[current] - costs[alternate] >= 2 * extra:
        return cut
    return text


def proposals(row):
    stock, heard, whole, cut = row
    guarded = trim_loops(stock, heard)
    base = guarded if supported(guarded, heard, 0.2) else ""

    def combine(phrase):
        music = trim_loops(phrase, heard)
        if not base:
            return stock if music and stock and supported(stock, letters_of(music), 0.72) else ""
        if not music or not supported(music, letters_of(base), 0.42):
            return base
        return revise(music, base, heard, "", 0.0, 0)

    if not whole:
        dual = cut
    elif whole == cut or not cut:
        dual = whole
    else:
        dual = revise(whole, cut, heard, base, 0.5 if base else 0, 0)
    return {
        "stock": stock,
        "current": combine(whole),
        "base": base,
        "whole": trim_loops(whole, heard),
        "empty": "",
        "cut": trim_loops(cut, heard),
        "short": combine(cut),
        "dual": combine(dual),
    }


def rerank(row, selected, quick, matrix, vocab, method):
    """Combine a trimmed edit prediction with independent letter and sequence evidence."""
    if method == "efficient":
        return selected
    g, h, t, c = row
    candidates = list(dict.fromkeys([selected, quick, g, t, c]))
    keys = {x: letters_of(x) for x in candidates}
    costs = ctc_costs(matrix, vocab, list(dict.fromkeys(keys.values())))
    votes = [keys[x] for x in (g, t, c)]
    weights = {"vote5": (1, 1, 1, 2), "vote10": (1, 0, 1, 1.5)}[method]

    def loss(x):
        text = keys[x]
        dist = Levenshtein.distance
        metrics = (
            sum(dist(text, v) for v in votes) / 3,
            dist(text, h),
            costs[text] / 5,
            dist(text, keys[selected]),
        )
        return sum(w * m for w, m in zip(weights, metrics, strict=True))

    return min(candidates, key=loss)


@lru_cache(maxsize=1)
def settings():
    doc = json.loads(Path(__file__).with_name("persian_selector.json").read_bytes())
    if (doc["version"], doc["model"], doc["taraneh"], doc["acoustic"]) != (1, GIVIA, TARANEH, CTC):
        raise ValueError("Unexpected selector file")
    return doc, Frozen(doc["efficient"]), Frozen(doc["fast"])


def choose(rows, matrices, flags, *, restored=None):
    doc, learned, quick = settings()
    vocab = doc["vocab"]
    texts = [proposals(row) for row in rows]

    def propose(values, tree, margin):
        count = motifs(values)
        items = [
            evidence(t, r[1], m, vocab, count)
            for t, r, m in zip(values, rows, matrices, strict=True)
        ]
        predictions = predict({"song": items}, tree)["song"]
        return [transcript(item, p, margin) for item, p in zip(items, predictions, strict=True)]

    primary = propose(texts, learned, doc["rule"]["margin"])
    if doc["consensus"] == "efficient":
        return primary
    basic = [{k: v for k, v in t.items() if k not in ("cut", "short", "dual")} for t in texts]
    light = propose(basic, quick, doc["margin"])
    output = []
    for row, m, flag, y, z in zip(rows, matrices, flags, primary, light, strict=True):
        if flag:
            y = restore_omission(y, row[3], row[1], m, vocab)
        if restored is not None:
            restored.append(y)
        output.append(rerank(row, y, z, m, vocab, doc["consensus"]))
    return output


@lru_cache(maxsize=1)
def music_model(device):
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    kw = {"revision": MUSIC_REV}
    proc = WhisperProcessor.from_pretrained(TARANEH, **kw)
    dtype = torch.float16 if device in ("mps", "cuda") else torch.float32
    model = WhisperForConditionalGeneration.from_pretrained(TARANEH, dtype=dtype, **kw)
    return proc, model.requires_grad_(False).eval().to(device)


def music_pass(clips, device):
    if not clips:
        return []
    import torch

    proc, model = music_model(device)
    order = sorted(range(len(clips)), key=lambda i: len(clips[i]))
    output = [""] * len(clips)
    for start in range(0, len(order), 8):
        batch = order[start : start + 8]
        inputs = proc(
            [clips[i] for i in batch],
            sampling_rate=SR,
            return_attention_mask=True,
            return_tensors="pt",
        )
        with torch.inference_mode():
            ids = model.generate(
                input_features=inputs.input_features.to(device, model.dtype),
                attention_mask=inputs.attention_mask.to(device),
                language="fa",
                task="transcribe",
                num_beams=1,
                do_sample=False,
                return_timestamps=False,
                max_new_tokens=240,
            )
        for i, t in zip(batch, proc.batch_decode(ids, skip_special_tokens=True), strict=True):
            output[i] = t.strip()
    return output


def _ranges(left, right):
    """Return local Levenshtein disagreements, grouping adjacent operations."""
    if not left or not right:
        if left or right:
            yield 0, len(left), 0, len(right)
        return
    table = [list(range(len(right) + 1))]
    for i, x in enumerate(left):
        prev = table[-1]
        row = [i + 1]
        for j, y in enumerate(right):
            row.append(min(row[-1] + 1, prev[j + 1] + 1, prev[j] + (x != y)))
        table.append(row)
    i, j = len(left), len(right)
    spans = []
    end_i, end_j = i, j
    while i or j:
        if i and j and left[i - 1] == right[j - 1]:
            if i != end_i or j != end_j:
                spans.append((i, end_i, j, end_j))
            i -= 1
            j -= 1
            end_i, end_j = i, j
        elif i and j and table[i][j] == table[i - 1][j - 1] + 1:
            i -= 1
            j -= 1
        elif i and table[i][j] == table[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1
    if end_i or end_j:
        spans.append((0, end_i, 0, end_j))
    yield from reversed(spans)


def _tokens(text):
    return [" ".join(_spelling_tokens(w)) for w in text.split()]


def _lexical_rows(rows, primary, restored, matrices, vocab):
    dist = Levenshtein.distance
    docs = [[r[0] for r in rows], [r[2] for r in rows], [r[3] for r in rows], restored, primary]
    texts = [" " + " ".join(_spelling_tokens(" ".join(doc))) + " " for doc in docs]
    letters = [letters_of(t) for t in texts]
    for k, (row, y, m) in enumerate(zip(rows, primary, matrices, strict=True)):
        heard = row[1]
        originals = [doc[k] for doc in docs]
        readings = [_tokens(v) for v in originals]
        w = readings[-1]
        words = y.split()
        groups = {}
        for source, v in enumerate(readings[:-1]):
            if v == w or max(len(v), len(w)) > 160:
                continue
            after = originals[source].split()
            spans = list(_ranges(w, v))
            spans.extend(
                (a, b, c, d)
                for tag, a, b, c, d in SequenceMatcher(None, w, v, autojunk=False).get_opcodes()
                if tag != "equal"
            )
            spans.append((0, len(w), 0, len(v)))
            for a, b, c, d in spans:
                if w[a:b] == v[c:d]:
                    continue
                change, support = groups.setdefault(
                    (a, b, tuple(v[c:d])), ({"start": a, "end": b, "words": after[c:d]}, set())
                )
                support.add(source)
        if not groups:
            yield words, [], []
            continue
        now = letters_of(y)
        targets = [letters_of(changed(words, e)) for e, src in groups.values()]
        keys = [letters_of(x) for x in originals] + [heard]
        costs = ctc_costs(m, vocab, list(dict.fromkeys([*keys, *targets])))
        base_letters = [dist(p, now) for p in keys]
        base_words = [dist(p, w) for p in readings]
        edits = []
        features = []
        for (e, src), alt in zip(groups.values(), targets, strict=True):
            a, b = e["start"], e["end"]
            old = w[a:b]
            new = _tokens(" ".join(e["words"]))
            proposed = w[:a] + new + w[b:]
            size = max(len(old), len(new), 1)
            n = max(dist(now, alt), 1)
            acoustic = (costs[now] - costs[alt]) / n
            agrees = [(d - dist(p, alt)) / n for p, d in zip(keys, base_letters, strict=True)]
            trade = [
                (d - dist(p, proposed)) / size for p, d in zip(readings, base_words, strict=True)
            ]
            x = [
                acoustic,
                *agrees,
                *trade,
                *[int(j in src) for j in range(5)],
                len(src),
                size,
                n,
                len(old),
                len(new),
                len(new) - len(old),
                len(alt) - len(now),
                int(alt == now),
                a == 0,
                b == len(w),
                a == 0 and b == len(w),
                len(heard),
                len(heard) - len(now),
                len(m) / 50,
                len(w),
                len(now),
                len(now) / max(1, len(m)),
                costs[now] / max(1, len(now)),
                Levenshtein.normalized_similarity(now, heard),
                Levenshtein.normalized_similarity(alt, heard),
                acoustic / 4 + agrees[-1],
            ]

            def context(q, w=w, a=a, b=b):
                phrase = " ".join(q)
                around = " ".join(w[max(0, a - 2) : a] + q + w[b : b + 2])
                chars = letters_of(around)
                return [
                    *(int(bool(phrase) and " " + phrase + " " in t) for t in texts),
                    *(int(bool(around) and " " + around + " " in t) for t in texts),
                    *(t.count(chars) if chars else 0 for t in letters),
                ]

            before = context(old)
            after = context(new)
            x.extend([*before, *after, *[q - p for p, q in zip(before, after, strict=True)]])
            if not np.isfinite(x).all():
                continue
            edits.append(e)
            features.append(x)
        yield words, edits, features


def _revise_passages(rows, primary, restored, matrices, vocab, model, margin):
    out = []
    for words, edits, x in _lexical_rows(rows, primary, restored, matrices, vocab):
        if not edits:
            out.append(" ".join(words))
            continue
        scores = model.predict(x)
        gains = [
            (v - margin) * max(1, len(e["words"]), e["end"] - e["start"]) ** 0.8
            for v, e in zip(scores, edits, strict=True)
        ]
        out.append(apply(words, edits, select_edits(edits, gains)))
    return out


@lru_cache(maxsize=1)
def _word_model():
    return Frozen(settings()[0]["lexical"])


def _for_duration(duration, rows, first, restored, matrices):
    # Full songs and brief isolated extracts have different error patterns.
    # A lone short passage has no context for recurrence features.
    if len(first) != len(restored):
        return first
    if duration <= 28:
        return [
            row[2] if supported(row[2], row[1], 0.20) else original
            for original, row in zip(first, rows, strict=True)
        ]
    doc = settings()[0]
    return _revise_passages(
        rows, first, restored, matrices, doc["vocab"], _word_model(), doc["lexical_margin"]
    )


def recognize(wave, opts):
    """Run the original Givia path once, then rescore words before lyric lookup."""
    regions = vocal_regions(wave, SR, opts.vad_threshold, opts.vad_min_gap)
    spans = split_long(wave, SR, regions, opts.chunk_seconds)
    states = []
    # Two full context windows are needed to use recording-level evidence.
    enabled = len(wave) > 56 * SR and "auxiliary" in settings()[0] and bool(spans)
    # Bound the host-side encoder cache for very long recordings.
    cache = (
        []
        if enabled and "alternate" in settings()[0] and opts.hf_timestamps and len(spans) <= 48
        else None
    )
    draft, _, stats = asr.transcribe(
        wave,
        replace(opts, model_hf=GIVIA),
        passage_hook=_capture_letters(states, cache) if enabled else None,
    )
    if not spans:
        return draft, MODEL_ID, stats
    primary = {line.start: line.text for line in draft.lines}
    if len(primary) != len(draft.lines) or not set(primary) <= {round(a, 3) for a, _ in spans}:
        raise ValueError("Givia passage boundaries changed")
    em = align.compute_emissions(wave, CTC, opts.device, 30)
    if em.vocab != settings()[0]["vocab"]:
        raise ValueError("Acoustic vocabulary changed")
    letters = {i: s for s, i in em.vocab.items() if len(s) == 1}
    clips = [wave[int(a * SR) : int(b * SR)] for a, b in spans]
    whole = music_pass(clips, opts.device)
    pieces = []
    plans = []
    for clip in clips:
        at = boundaries(clip, "breath")
        start = len(pieces)
        if len(at) > 2:
            pieces.extend(clip[i:j] for i, j in itertools.pairwise(at))
        plans.append((start, len(pieces)))
    shorter = music_pass(pieces, opts.device)
    rows = []
    for (a, b), t, (i, j) in zip(spans, whole, plans, strict=True):
        h = letters_of("".join(letters.get(k, "") for k in hits(em, a, b)))
        rows.append(
            (primary.get(round(a, 3), ""), h, t, " ".join(shorter[i:j]).strip() if i < j else t)
        )
    matrix = frame_slices(
        em.logprobs, [(round(a, 3), round(b, 3), "") for a, b in spans], len(wave) / SR
    )
    restored = []
    first = choose(rows, matrix, [i < j for i, j in plans], restored=restored)
    original = _for_duration(len(wave) / SR, rows, first, restored, matrix)
    bounds = [(round(a, 3), round(b, 3)) for a, b in spans]
    output, probe = _rescore_letters(em, bounds, rows, [i < j for i, j in plans], original, states)
    lines = []
    stats.empty_chunks = []
    banned = set(asr._suppress_list(opts))
    output = _short_alternative(wave, opts, em, bounds, output, banned)
    segment_meta = None
    match_draft = None
    previous_voice = None
    ending = []
    if cache is not None and probe is not None:
        plain = {}
        output = _alternate_vote(opts, bounds, rows, em, states, output, cache, banned, plain=plain)
        cache.clear()
        # Matched lyrics were trained and validated with the pre-context reading.
        match_draft = []
        for (a, b), text, row in zip(spans, output, rows, strict=True):
            valid = [w for w in text.split() if bare_word(w) and w not in banned]
            match_draft.append(
                " ".join(valid) if len(valid) <= (b - a) * opts.max_words_per_second else row[0]
            )
        output = _word_context(opts, bounds, rows, em, states, match_draft, plain, banned)
        output, segment_meta = _audio_boundaries(
            output, opts, rows, match_draft, plain, bounds, em, banned
        )
        if segment_meta is not None and "gaps" in settings()[0]:
            previous_voice = output
            output = _patch_gaps(output, rows, plain, bounds, em, states, opts, banned)
            before_spelling = output
            before_pairs = output
            if "neighbors" in settings()[0] and plain:
                drafts = [plain.get(i, "") for i in range(len(output))]
                vocab = []
                checked = _review_spelling(
                    [_line(span, t) for span, t in zip(bounds, output, strict=True)],
                    rows,
                    drafts,
                    bounds,
                    em,
                    states,
                    opts.max_words_per_second,
                    banned,
                    device=opts.device,
                    cache=vocab,
                )
                before_pairs = [line.text for line in checked]
                if vocab and "pairs" in settings()[0]:
                    checked = _review_spelling(
                        checked,
                        rows,
                        drafts,
                        bounds,
                        em,
                        states,
                        opts.max_words_per_second,
                        banned,
                        device=opts.device,
                        pairs=True,
                        cache=vocab,
                    )
                output = [line.text for line in checked]
            ending = _sung_ending(wave, bounds[-1][1], opts, em, banned)
    lookup_draft = []
    for (a, b), text, row, old in zip(spans, output, rows, first, strict=True):
        previous = [w for w in old.split() if bare_word(w) and w not in banned]
        if len(previous) > (b - a) * opts.max_words_per_second:
            previous = row[0].split()
        lookup_draft.append(" ".join(previous))
        tokens = [w for w in text.split() if bare_word(w) and w not in banned]
        if len(tokens) > (b - a) * opts.max_words_per_second:
            tokens = row[0].split()
            stats.implausible_chunks.append((round(a, 1), round(b, 1)))
        if not tokens:
            stats.empty_chunks.append((round(a, 1), round(b, 1)))
            continue
        step = (b - a) / len(tokens)
        lines.append(
            Line(
                [
                    Word(w, round(a + i * step, 3), round(a + (i + 1) * step, 3))
                    for i, w in enumerate(tokens)
                ]
            )
        )
    stats.emissions = em
    if len(restored) == len(spans):
        # The linear matched selector was trained on the previous audio draft.
        earlier = []
        for text, (a, b), row in zip(original, spans, rows, strict=True):
            words = [w for w in text.split() if bare_word(w) and w not in banned]
            earlier.append(
                " ".join(words) if len(words) <= (b - a) * opts.max_words_per_second else row[0]
            )
        stats.singing = (
            bounds,
            rows,
            restored,
            matrix,
            opts.max_words_per_second,
            banned,
            lookup_draft,
            em,
            probe,
            earlier,
            states if probe is not None else None,
            match_draft,
            segment_meta,
        )
        if previous_voice is not None:
            stats.singing += ((previous_voice, ending),)
            if "neighbors" in settings()[0]:
                stats.singing += (before_spelling,)
                if "pairs" in settings()[0]:
                    stats.singing += (before_pairs,)
            lines.extend(ending)
            stats.chunks += len(ending)
    return Lyrics(lines), MODEL_ID, stats


def _line(span, text, template=None):
    """Spread words over a vocal passage for the aligner. Carry over known line ends."""
    a, b = span
    tokens = text.split()
    if not tokens:
        return Line()
    dt = (b - a) / len(tokens)
    words = [
        Word(t, round(a + i * dt, 3), round(a + (i + 1) * dt, 3)) for i, t in enumerate(tokens)
    ]
    if template:
        match = SequenceMatcher(None, [w.text for w in template.words], tokens, autojunk=False)
        for i, j, n in match.get_matching_blocks():
            for k in range(n):
                words[j + k].line_end = template.words[i + k].line_end
    return Line(words)


def _checked_lines(bounds, values, reference, opts, threshold):
    """A merged passage changes the index mapping. Fall back to its input in that case."""
    raw = [_line(span, t) for span, t in zip(bounds, values, strict=True)]
    lyric = Lyrics([line for line in raw if line.words])
    if not lyric.lines:
        return raw
    matched = correct.match(lyric, reference, opts)
    if matched.score < threshold:
        return None
    fixed = correct.fix(lyric, matched, opts).lyrics.lines
    if len(fixed) != len(lyric.lines):
        return raw
    it = iter(fixed)
    return [next(it) if line.words else line for line in raw]


def _corroborated(anchor, alternative, row, primary, restored, matrix, vocab):
    """Require agreement with the other lyric match and an independent vocal score."""
    g, h, t, c = row
    words, edits = variants(
        {
            "current": anchor,
            "stock": alternative,
            "whole": t,
            "cut": c,
            "short": primary,
            "base": g,
            "dual": restored,
        }
    )
    before = letters_of(anchor)
    if not edits:
        return anchor
    targets = [letters_of(changed(words, e)) for e in edits]
    scores = ctc_costs(matrix, vocab, list(dict.fromkeys([before, *targets])))
    dist = Levenshtein.distance

    def gain(target):
        n = dist(before, target)
        if n == 0:
            return 0

        def delta(value):
            x = letters_of(value)
            return round((dist(before, x) - dist(target, x)) / n, 3)

        acoustic = round((scores[before] - scores[target]) / n, 3)
        support = 0.3 * (acoustic / 5 + delta(h)) + 0.2 * (delta(t) + delta(c))
        return (min(delta(alternative), support) - 0.8) * n

    return apply(words, edits, select_edits(edits, [gain(p) for p in targets]))


def reconcile(heard, reference, singing, fallback, threshold=0.4):
    """Only called on automatically found lyrics. Keep user-supplied lyrics on their own path."""
    bounds, rows, restored, matrices, max_rate, banned, *earlier = singing
    # Keep the matched confidence model on its training input. Reattach independently
    # confirmed audio beyond the final detected passage after matching the main body.
    spelling_context = []
    previous_voice, ending = earlier[7] if len(earlier) > 7 else (None, [])
    by_start = {
        line.start: line.text for line in heard.lines if not ending or line.start < ending[0].start
    }
    if not set(by_start).issubset({a for a, _ in bounds}):
        return fallback
    # Word-level reranking improves the audio transcript, but has no measured
    # benefit on matched songs. Retain the original second match for that path.
    published = [by_start.get(a, "") for a, _ in bounds]
    primary = earlier[0] if earlier else published
    assisted = earlier[5] if len(earlier) > 5 and earlier[5] is not None else published
    first = _checked_lines(
        bounds, [r[0] for r in rows], reference, correct.MatchOptions(), threshold
    )
    second = _checked_lines(
        bounds,
        primary,
        reference,
        correct.MatchOptions(min_line_score=0.30, max_added_words=3, max_extra_letters=4),
        threshold,
    )
    if first is None or second is None:
        return fallback
    output = []
    candidates = []
    vocab = settings()[0]["vocab"]
    for span, row, x, y, z, rest, m in zip(
        bounds, rows, first, primary, second, restored, matrices, strict=True
    ):
        text = _corroborated(x.text, z.text, row, y, rest, m, vocab)
        candidates.append(_line(span, text, x))
    _proofread(candidates, rows, primary, reference)
    if len(earlier) > 1:
        probe = earlier[2] if len(earlier) > 2 else None
        baseline = earlier[3] if len(earlier) > 3 else published
        candidates = _refine_matched(
            candidates,
            bounds,
            reference,
            second,
            baseline,
            rows,
            earlier[1],
            max_rate,
            banned,
            probe=probe,
        )
        if probe is not None:
            candidates = [
                _retain_vocal(line, _line(span, text), earlier[1], probe)
                for span, line, text in zip(bounds, candidates, assisted, strict=True)
            ]
            if len(earlier) > 4:
                candidates = _context_match(
                    candidates,
                    bounds,
                    rows,
                    assisted,
                    reference,
                    earlier[1],
                    earlier[4],
                    max_rate,
                    banned,
                )
                candidates = _matched_spacing(
                    candidates, bounds, rows, assisted, reference, earlier[1], max_rate, banned
                )
                if len(earlier) > 6:
                    candidates = _matched_boundaries(
                        candidates,
                        earlier[6],
                        rows,
                        bounds,
                        reference,
                        earlier[1],
                        max_rate,
                        banned,
                        earlier[4],
                        published if previous_voice is None else previous_voice,
                        reuse=spelling_context if len(earlier) > 8 else None,
                    )
    spoken = earlier[8] if len(earlier) > 8 else published
    if ending:
        candidates[-1] = _keep_single_ending(
            candidates[-1], bounds[-1], spoken[-1], ending, reference, earlier[1]
        )
    if spelling_context:
        vocab = []
        candidates = _review_spelling(
            candidates,
            rows,
            spoken,
            bounds,
            earlier[1],
            earlier[4],
            max_rate,
            banned,
            reference=reference,
            info=spelling_context[0],
            cache=vocab,
        )
        if vocab and len(earlier) > 9:
            candidates = _review_spelling(
                candidates,
                rows,
                earlier[9],
                bounds,
                earlier[1],
                earlier[4],
                max_rate,
                banned,
                reference=reference,
                info=spelling_context[0],
                pairs=True,
                cache=vocab,
            )
    changes = []
    for (a, b), y, line in zip(bounds, published, candidates, strict=True):
        if len(line.words) > max_rate * (b - a) or any(w.text in banned for w in line.words):
            return fallback
        if line.words:
            output.append(line)
        if line.text != y:
            changes.append(correct.Change(a, y, line.text))
    if not output:
        return fallback
    return correct.Fixed(Lyrics(output + ending), changes, fallback.unmatched_words)


# Form variants are limited to common colloquial contractions and extra ezafe endings.
# A general deletion of final heh can remove a lexical letter or a copula.
def _spelling_options(w):
    short = {
        "تورو": "تو رو",
        "ازین": "از این",
        "ازون": "از اون",
        "بیما": "بی ما",
        "بیمن": "بی من",
        "بیتو": "بی تو",
        "باتو": "با تو",
        "بامن": "با من",
    }
    if w in short:
        yield short[w]
    if w.endswith("ه") and w[:-1] in {
        "پیش",
        "مثل",
        "مال",
        "شوق",
        "من",
        "خود",
        "توی",
        "روی",
        "جای",
        "زیر",
        "کنار",
        "بدون",
        "وسط",
        "طرف",
        "سمت",
        "تحت",
        "بین",
        "پشت",
        "دور",
        "بالای",
        "برای",
        "سر",
        "رویای",
        "خاطر",
        "جلوی",
        "بعد",
        "نزدیک",
        "مقابل",
        "همراه",
        "قلب",
        "جون",
        "رنگ",
        "عشق",
        "نور",
        "دست",
        "حس",
        "صدای",
        "اسم",
        "شهر",
        "عزیز",
        "بوی",
        "لب",
        "دل",
    }:
        yield w[:-1]
    if w.endswith(("خوایی", "بیایی", "نیایی")):
        yield w[:-1]
    reduced = re.sub(r"(.)\1{2,}", r"\1", w)
    if w != reduced:
        yield reduced


def _spelling_tokens(text):
    import unicodedata

    text = unicodedata.normalize("NFC", text).translate(str.maketrans("يكأإؤئ", "یکااوی"))
    return re.findall(r"[\w]+", re.sub("[ً-ٰٟـ]", "", text))


def _proofread(lines, rows, primary, reference):
    """Repair isolated words only when the neighbouring words agree in multiple readings."""
    readings = [" ".join(row[k] for row in rows) for k in (0, 2, 3)]
    readings.extend([reference.plain_text(), " ".join(primary)])
    sources = [_spelling_tokens(r) for r in readings]
    text = [" " + " ".join(seq) + " " for seq in sources]
    output = [w for line in lines for w in line.words]
    tokens = []
    spans = []
    for w in output:
        start = len(tokens)
        tokens.extend(_spelling_tokens(w.text))
        spans.append((start, len(tokens)))
    for w, (i, j) in zip(output, spans, strict=True):
        if j != i + 1 or i == 0 or j == len(tokens) or tokens[i] != w.text:
            continue
        a, b = tokens[i - 1], tokens[j]
        old = f" {a} {w.text} {b} "
        before = sum(old in r for r in text)
        if before > 2:
            continue
        for new in _spelling_options(w.text):
            # Never rewrite from a repeated noise token or an isolated alternative.
            if len(new) < 2:
                continue
            phrase = f" {a} {new} {b} "
            seen = [phrase in r for r in text]
            if (
                sum(seen) >= 2
                and sum(seen[:3]) >= 1
                and sum(seen) > before
                and (sum(seen[:3]) >= 2 or seen[-1])
            ):
                w.text = new
                break
    for line in lines:
        if any(" " in w.text for w in line.words):
            # Split compound words without losing end-of-line hints.
            fresh = []
            for w in line.words:
                if " " not in w.text:
                    fresh.append(w)
                else:
                    words = _line((w.start, w.end), w.text).words
                    words[-1].line_end = w.line_end
                    fresh.extend(words)
            line.words = fresh


def recover_timing(em, timed, stats):
    """Retry collapsed words with their neighbours, without changing any lexical decisions."""
    if em.model_id != CTC or em.edges is not None:
        return timed, stats
    lines = list(timed.lines)
    kept = set(stats.kept_lines)
    ranges = []
    for index, line in enumerate(lines):
        if not any(
            w.start is not None and w.end is not None and w.end <= w.start for w in line.words
        ):
            continue
        start, end = max(0, index - 1), min(len(lines), index + 2)
        if ranges and start <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], end)
        else:
            ranges.append((start, end))
    for start, end in ranges:
        first = round(np.ceil(lines[start - 1].end / em.frame_sec)) if start else 0
        last = int(lines[end].start / em.frame_sec) if end < len(lines) else len(em.logprobs)
        text = Lyrics(
            [
                Line([Word(w.text, line_end=w.line_end) for w in line.words])
                for line in lines[start:end]
            ]
        )
        size = sum(len(em.tokens(w.text)) + 1 for line in text.lines for w in line.words)
        if last <= first or (last - first) * (2 * size + 1) > 64_000_000:
            continue
        clip = replace(em, logprobs=em.logprobs[first:last])
        try:
            retry, _ = align.align(clip, text, -4.0)
        except RuntimeError:
            continue
        for line in retry.lines:
            for w in line.words:
                w.start = round(w.start + first * em.frame_sec, 3)
                w.end = round(w.end + first * em.frame_sec, 3)
        if any(
            w.end <= w.start or w.end - w.start > 10 for line in retry.lines for w in line.words
        ):
            continue
        if start and retry.lines[0].start < lines[start - 1].end:
            continue
        if end < len(lines) and retry.lines[-1].end > lines[end].start:
            continue
        lines[start:end] = retry.lines
        kept.difference_update(range(start, end))
    return Lyrics(lines), replace(
        stats, aligned_lines=len(lines) - len(kept), kept_lines=sorted(kept)
    )


def _matched_runs(a, b):
    """Alignment from unit Levenshtein row differences, with common edges trimmed."""
    prefix = 0
    while prefix < min(len(a), len(b)) and a[prefix] == b[prefix]:
        prefix += 1
    end_a, end_b = len(a), len(b)
    while min(end_a, end_b) > prefix and a[end_a - 1] == b[end_b - 1]:
        end_a -= 1
        end_b -= 1
    x, y = a[prefix:end_a], b[prefix:end_b]
    masks = {}
    for k, t in enumerate(x):
        masks[t] = masks.get(t, 0) | (1 << k)
    pos, neg = -1, 0
    matrix = [(pos, neg)]
    for t in y:
        same = masks.get(t, 0)
        joined = neg | same
        diagonal = (((same & pos) + pos) ^ pos) | same
        plus = ((neg | ~(diagonal | pos)) << 1) | 1
        minus = (pos & diagonal) << 1
        pos, neg = minus | ~(joined | plus), plus & joined
        matrix.append((pos, neg))
    i, j = len(x), len(y)
    path = []
    while i and j:
        bit = 1 << (i - 1)
        if matrix[j][0] & bit:
            i -= 1
        elif matrix[j - 1][1] & bit:
            j -= 1
        else:
            i -= 1
            j -= 1
            if x[i] == y[j]:
                path.append((prefix + i, prefix + j))
    runs = []
    if prefix:
        runs.append([0, 0, prefix])
    for i, j in reversed(path):
        if runs and i == runs[-1][0] + runs[-1][2] and j == runs[-1][1] + runs[-1][2]:
            runs[-1][2] += 1
        else:
            runs.append([i, j, 1])
    if end_a < len(a):
        runs.append([end_a, end_b, len(a) - end_a])
    return runs


def _disagreements(a, b):
    i, j = 0, 0
    for p, q, n in _matched_runs(a, b):
        if i != p or j != q:
            yield i, p, j, q
        i, j = p + n, q + n
    if (i, j) != (len(a), len(b)):
        yield i, len(a), j, len(b)


def _heard_letters(em):
    symbols = {j: letters_of(t) for t, j in em.vocab.items() if len(t) == 1}
    seq = em.logprobs.argmax(1)
    hits = np.flatnonzero((seq != em.blank_id) & np.r_[True, seq[1:] != seq[:-1]])
    letters, frames = [], []
    for j in hits:
        s = symbols.get(seq[j])
        if s:
            letters.extend(s)
            frames.extend([int(j)] * len(s))
    return "".join(letters), frames


def _match_options(lines, reference, alt, published, rows, em):
    """Propose changes to automatic lyrics, retaining their passage and word indices."""
    current = [line.text.split() for line in lines]
    words = [word for group in current for word in group]
    docs = [
        reference.plain_text(),
        " ".join(line.text for line in alt),
        " ".join(published),
        *(" ".join(row[j] for row in rows) for j in (0, 2, 3)),
    ]
    if not words or not len(em.logprobs) or len(words) > 650 or max(map(len, docs)) > 7000:
        return [], []

    def tokens(s):
        return [t for t in _spelling_tokens(s) if letters_of(t)]

    original = tokens(" ".join(words))
    raw_offsets = np.cumsum([0, *[len(tokens(w)) for w in words]]).tolist()
    if len(set(raw_offsets)) != len(raw_offsets) or raw_offsets[-1] != len(original):
        return [], []
    lookup = {v: i for i, v in enumerate(raw_offsets)}
    streams = [tokens(x) for x in docs]
    if max(map(len, streams)) > 900:
        return [], []
    texts = [" " + " ".join(x) + " " for x in streams]
    letters = [letters_of(t) for t in texts]
    proposals = {}
    for j, stream in enumerate(streams):
        for a, b, c, d in _disagreements(original, stream):
            if a not in lookup or b not in lookup:
                continue
            if max(b - a, d - c) > 24:
                continue
            swapped = [bare_word(x) for x in stream[c:d]]
            if any(not x or not re.fullmatch("[آ-غف-ی‌ً-ٟ]+", x) for x in swapped):
                continue
            proposals.setdefault((a, b, tuple(swapped)), set()).add(j)
    if not proposals or len(proposals) > 450:
        return [], []
    heard, frames = _heard_letters(em)
    raw = letters_of("".join(original))
    if not heard or not raw or len(raw) > 4000 or len(heard) > 5000:
        return [], []
    offsets = np.cumsum([0, *[len(letters_of(w)) for w in original]]).tolist()
    anchors = []
    for i, j, n in _matched_runs(raw, heard):
        if n >= 4:
            anchors.extend((i + k, j + k) for k in range(1, n))
    distances = [Levenshtein.distance(x, original) for x in streams]
    features, edits = [], []
    for (a, b, proposed), sources in proposals.items():
        start, end = offsets[a], offsets[b]
        old = raw[start:end]
        new = letters_of("".join(proposed))
        if max(len(old), len(new)) > 100:
            continue
        n = Levenshtein.distance(old, new)
        size = max(b - a, len(proposed))
        p, q = next(((i, j) for i, j in reversed(anchors) if i <= start - 6), (0, 0))
        x, y = next(((i, j) for i, j in anchors if i >= end + 6), (len(raw), len(heard)))
        lo = (frames[q - 1] + frames[q] + 1) // 2 if q else 0
        hi = (frames[y - 1] + frames[y] + 1) // 2 if y < len(frames) else len(em.logprobs)
        if hi <= lo or hi - lo > 3000 or x - p > 280:
            continue
        left = raw[p:x]
        right = raw[p:start] + new + raw[end:x]
        observed = heard[q:y]
        signal = 0.0
        if n:
            score = ctc_costs(em.logprobs[lo:hi], em.vocab, [left, right])
            signal = (score[left] - score[right]) / n
        if not np.isfinite(signal):
            continue
        dist = Levenshtein.distance
        vote = (dist(left, observed) - dist(right, observed)) / max(1, n)
        after = list(proposed)
        replacement = original[:a] + after + original[b:]
        support = [
            (v - dist(t, replacement)) / size for v, t in zip(distances, streams, strict=True)
        ]

        def context(z, a=a, b=b, start=start, end=end):
            g = " ".join(z)
            phrase = " ".join(original[max(0, a - 1) : a] + z + original[b : b + 1])
            chars = letters_of(phrase)
            return [
                *(int(" " + phrase + " " in t) for t in texts),
                *(int(bool(g) and " " + g + " " in t) for t in texts),
                *(int(bool(chars) and chars in t) for t in letters),
                int(bool(chars) and (chars in raw[:start] or chars in raw[end:])),
                sum(t in ("می", "نمی", "ها", "و", "رو", "تو", "های") for t in z),
            ]

        before, later = context(original[a:b]), context(after)
        extra = [
            len(sources),
            sum(j in sources for j in range(2, 6)),
            len(proposed),
            b - a,
            size,
            len(proposed) - (b - a),
            n,
            len(new) - len(old),
            len(new),
            len(old),
            int(n == 0),
            int(a == 0),
            int(b == len(original)),
            min(a, len(original) - b),
            signal,
            vote,
            signal * 0.15 + 0.45 * vote,
            Levenshtein.normalized_similarity(left, observed),
            Levenshtein.normalized_similarity(right, observed),
            len(observed) - len(left),
            hi - lo,
            Levenshtein.normalized_similarity(old, new),
        ]
        features.append(
            [
                *extra,
                *[int(j in sources) for j in range(len(docs))],
                *support,
                *before,
                *later,
                *[v - u for u, v in zip(before, later, strict=True)],
            ]
        )
        edits.append({"start": lookup[a], "end": lookup[b], "words": list(proposed)})
    return edits, features


def _boundary_insertion(lines, spans, boundaries, e, em):
    """Require positive acoustic evidence in an adjacent audible passage."""
    a = e["start"]
    first = boundaries.index(a)
    if not first or first == len(lines) or not lines[first].words or len(e["words"]) > 8:
        return None
    gain = []
    for k in (first - 1, first):
        orig = lines[k].text
        extra = " ".join(e["words"])
        new = orig + " " + extra if k < first else extra + " " + orig
        i, z = spans[k]
        m = em.logprobs[max(0, int(i / em.frame_sec)) : int(z / em.frame_sec) + 1]
        src, dst = letters_of(orig), letters_of(new)
        costs = ctc_costs(m, em.vocab, [src, dst])
        gain.append(costs[src] - costs[dst])
    if max(gain) <= 0 or not np.isfinite(gain).all():
        return None
    return first - 1 + int(gain[1] > gain[0])


def _merge_matched(lines, spans, edits, scores, max_rate, banned, em):
    """Apply only edits that fit an audible passage. Protect the later timing check."""
    boundaries = np.cumsum([0, *[len(line.words) for line in lines]]).tolist()
    residents = {}
    for index in select_edits(edits, scores):
        e = edits[index]
        a, b = e["start"], e["end"]
        if a == b and a in boundaries[1:-1]:
            which = _boundary_insertion(lines, spans, boundaries, e, em)
        else:
            which = next(
                (
                    k
                    for k in range(len(lines))
                    if boundaries[k] <= a and b <= boundaries[k + 1] and lines[k].words
                ),
                None,
            )
        if which is None:
            continue
        start = boundaries[which]
        residents.setdefault(which, []).append((a - start, b - start, e["words"]))
    output = list(lines)
    for k, corrections in residents.items():
        original = lines[k]
        words = original.text.split()
        for a, b, t in reversed(corrections):
            words[a:b] = t
        text = " ".join(words)
        if (
            not words
            or len(words) > (spans[k][1] - spans[k][0]) * max_rate
            or any(w in banned for w in words)
            or len(letters_of(text)) > 1.8 * len(letters_of(original.text)) + 10
        ):
            continue
        candidate = _line(spans[k], text, original)
        if align.heard_ratio(em, candidate) >= 0.25:
            output[k] = candidate
    return output


def _refine_matched(
    lines, spans, reference, second, published, rows, em, max_rate, banned, *, probe=None
):
    """Check automatic matched lyrics across the song using a frozen linear predictor."""
    config = settings()[0]
    model = config["auxiliary"]["matched"] if probe is not None else config.get("matched")
    if not model or em.model_id != CTC or not em.transcribes:
        return lines
    audible = [
        line if line.words and align.heard_ratio(em, line) >= 0.25 else Line() for line in lines
    ]
    edits, features = _match_options(
        audible, reference, second, published, rows, probe if probe is not None else em
    )
    if not edits:
        return lines
    x = np.asarray(features, dtype=float)
    weights = np.asarray(model["weights"], dtype=float)
    if weights.shape != (x.shape[1],) or not np.isfinite(x).all():
        return lines
    scores = (x @ weights + model["offset"] - model["margin"]) * x[:, 4] ** 0.8
    if not np.isfinite(scores).all():
        return lines
    merged = _merge_matched(audible, spans, edits, scores, max_rate, banned, em)
    if probe is not None:
        previous = _refine_matched(
            lines, spans, reference, second, published, rows, em, max_rate, banned
        )
        # Large changes relative to the earlier correction can pull a repeated
        # verse into the wrong timing interval. Keep the prior line in that case.
        merged = [
            prev
            if abs(len(line.words) - len(prev.words)) > max(4, 0.25 * len(prev.words))
            else line
            for line, prev in zip(merged, previous, strict=True)
        ]
    return [
        proposal if proposal.words else original
        for proposal, original in zip(merged, lines, strict=True)
    ]


@lru_cache(maxsize=1)
def _letter_weights():
    """Only load the small numerical head. No other model is reloaded."""
    import hashlib

    from safetensors.torch import load

    cfg = settings()[0]["auxiliary"]
    data = Path(__file__).with_name("persian_acoustic.safetensors").read_bytes()
    if hashlib.sha256(data).hexdigest() != cfg["sha256"]:
        raise ValueError("Incorrect Persian acoustic model")
    weights = load(data)
    if weights["mix.4.bias"].numel() != len(cfg["alphabet"]):
        raise ValueError("Incorrect Persian acoustic vocabulary")
    return weights


def _project_letters(states, n):
    """Map 20 ms Givia frames to Persian letter scores, with zero padding after the audio."""
    import torch
    from torch.nn import functional as fn

    w = _letter_weights()

    def linear(x, name):
        return fn.linear(x, w[name + ".weight"], w[name + ".bias"])

    def standardize(x, name):
        return fn.layer_norm(x, (192,), w[name + ".weight"], w[name + ".bias"])

    def conv(x, name, pad, groups):
        return fn.conv1d(x, w[name + ".weight"], w[name + ".bias"], padding=pad, groups=groups)

    with torch.inference_mode():
        inp = torch.cat(
            [fn.layer_norm(state[0, :n].float(), (1280,)).half() for state in states], dim=-1
        )
        padded = fn.pad(inp.cpu().float(), (0, 0, 0, 2))
        x = fn.gelu(standardize(linear(padded, "project.1"), "project.2"))
        context = conv(fn.gelu(conv(x.T[None], "time.0", 2, 192)), "time.2", 0, 1)
        x = standardize(x + context[0].T, "mix.0")
        return linear(fn.gelu(linear(x, "mix.1")), "mix.4")[:n].half().float().numpy()


def _capture_letters(output, encoded=None):
    from contextlib import contextmanager

    @contextmanager
    def first_pass(opts, piece):
        """Observe the first decode of each passage while transcribe holds the model lock."""
        _, model = asr._hf_model(opts)
        enc = model.model.encoder
        found = {}
        handles = []

        def capture(position):
            def observe(module, args, value):
                # Whisper timestamp decoding can re-encode a suffix. Only the
                # first invocation covers the entire piece on its original time grid.
                if position not in found:
                    found[position] = value if hasattr(value, "shape") else value[0]

            return observe

        try:
            if encoded is not None:
                handles.append(enc.register_forward_hook(capture(0)))
            for position in (21, 29):
                handles.append(enc.layers[position - 1].register_forward_hook(capture(position)))
            yield
        finally:
            for handle in handles:
                handle.remove()
        if encoded is not None:
            value = found.pop(0, None)
            complete = value is not None and tuple(value.shape) == (1, 1500, 1280)
            encoded.append((len(piece) / SR, value.detach().cpu()) if complete else None)
        n = (len(piece) + 319) // 320
        if (
            0 < n <= 1500
            and len(found) == 2
            and all(tuple(t.shape) == (1, 1500, 1280) for t in found.values())
        ):
            output.append(_project_letters([found[21], found[29]], n))
        else:
            output.append(None)

    return first_pass


def _letter_path(matrix, alphabet):
    seq = matrix.argmax(1)
    hits = np.flatnonzero((seq != 0) & np.r_[True, seq[1:] != seq[:-1]])
    return "".join(alphabet[j] for j in seq[hits])


def _letter_decision(old, new, p, z, alphabet, primary):
    """Reject spacing-only rewrites and compare both spellings with two acoustic readings."""
    if old == new:
        return old
    left, right = (letters_of("".join(_spelling_tokens(t))) for t in (old, new))
    n = Levenshtein.distance(left, right)
    if not n or max(len(left), len(right)) > 480:
        return old
    # Keep conflicting passages. To restore a missing passage, require a
    # transcript from Givia and strong support from both acoustic mixtures.
    if not old or not new:
        if new != primary or not np.isfinite(z).all() or not np.isfinite(p).all():
            return old
        paths = [_letter_path(w * p + z, alphabet) for w in (0.22, 0.4)]
        if (
            not old
            and len(right) >= 6
            and all(Levenshtein.distance(right, h) <= 0.25 * len(right) for h in paths)
        ):
            return new
        # Only suppress dense hallucinations if Givia was silent and both
        # readings found fewer than one letter per four proposed letters.
        if (
            not new
            and len(left) >= 12
            and all(
                len(h) < 0.25 * len(left) and Levenshtein.distance(left, h) > 0.75 * len(left)
                for h in paths
            )
        ):
            return new
        return old
    if not left or not right or (len(right) < 0.65 * len(left) and new != primary):
        return old
    vocab = {c: i for i, c in enumerate(alphabet)}

    def support(lp, scale):
        costs = ctc_costs(lp, vocab, [left, right])
        h = _letter_path(lp, alphabet)
        gap = (costs[left] - costs[right]) / n
        hit = (Levenshtein.distance(left, h) - Levenshtein.distance(right, h)) / n
        return 0.6 * hit + 0.4 * np.clip(gap / scale, -1, 1)

    value = 0.25 * support(p, 5) + 0.75 * support(0.22 * p + z, 2)
    # Large rewrites require positive evidence. Keep the same timing windows.
    minimum = 0 if n > 0.35 * max(len(left), len(right)) else -0.2
    return new if np.isfinite(value) and value > minimum else old


def _rescore_letters(em, spans, rows, flags, original, states):
    """Generate a second audio reading while preserving the original alignment emissions."""
    if not states or len(states) != len(spans) or any(z is None for z in states):
        return original, None
    alphabet = settings()[0]["auxiliary"]["alphabet"]
    cols, by_label = _letter_columns(em, alphabet)
    shifted = em.logprobs.astype(np.float32, copy=True)
    evidence = []
    fused = []
    observed = []
    for z, (a, b), row in zip(states, spans, rows, strict=True):
        pos = (a + 0.02 * (np.arange(len(z)) + 0.5)) / em.frame_sec
        window = em.logprobs[np.clip(pos.astype(int), 0, len(shifted) - 1)]
        p = _pool_letters(window, by_label)
        if not (np.isfinite(p).all() and np.isfinite(z).all()):
            return original, None
        evidence.append(p)
        combo = p + 2.5 * z
        new = np.full((len(p), len(cols)), -40.0, dtype=np.float32)
        for j, ix in enumerate(by_label):
            new[:, ix[0]] = combo[:, j]
        new -= np.logaddexp.reduce(new, axis=1, keepdims=True)
        observed.append((row[0], _letter_path(combo, alphabet), row[2], row[3]))
        fused.append(new)
        i = max(0, int(a / em.frame_sec))
        j = min(len(shifted), int(b / em.frame_sec))
        frame = (np.arange(i, j) + 0.5) * em.frame_sec
        idx = np.clip(((frame - a) * 50).astype(int), 0, len(z) - 1)
        shifted[i:j] += (2.5 * z[idx])[:, cols]
    restored = []
    first = choose(observed, fused, flags, restored=restored)
    revised = _for_duration(len(shifted) * em.frame_sec, observed, first, restored, fused)
    output = [
        _letter_decision(old, new, p, z, alphabet, row[0])
        for old, new, p, z, row in zip(original, revised, evidence, states, rows, strict=True)
    ]
    if not any(output):
        output = original
    shifted -= np.logaddexp.reduce(shifted, axis=1, keepdims=True)
    return output, replace(em, logprobs=shifted)


def _split_reading(em, spans, old, text, max_rate, duration):
    """Keep original windows. Reject a proposal if it loses a passage or fails timing."""
    from .lyrics import from_plain_text

    try:
        candidate, _ = align.align(em, from_plain_text(text), -4.0)
    except RuntimeError:
        return old
    groups = [[] for _ in spans]
    for line in candidate.lines:
        for word in line.words:
            center = (word.start + word.end) * 0.5
            i = min(
                range(len(spans)),
                key=lambda j, mid=center: max(0, spans[j][0] - mid, mid - spans[j][1]),
            )
            groups[i].append(word.text)
    if any(
        (was and not words) or len(words) > max_rate * (b - a)
        for was, words, (a, b) in zip(old, groups, spans, strict=True)
    ):
        return old
    parts = [" ".join(words) for words in groups]
    draft = Lyrics([_line(span, t) for span, t in zip(spans, parts, strict=True) if t])
    if not draft.lines or any(align.heard_ratio(em, line) < 0.25 for line in draft.lines):
        return old
    timed, stats = align.align(em, draft, -4.0, align.PASSAGE_PAD_S)
    timed, stats = recover_timing(em, timed, stats)
    if stats.kept_lines:
        return old
    end = 0.0
    for line in timed.lines:
        for w in line.words:
            if not (end <= w.start < w.end <= duration + 0.005 and w.end - w.start <= 10):
                return old
            end = w.end
    return parts


def _short_alternative(wave, opts, em, bounds, original, banned):
    """Use an uncut short take to check words on opposite sides of a vocal gap."""
    if (
        len(wave) > 28 * SR
        or len(bounds) < 2
        or not any(original)
        or "auxiliary" not in settings()[0]
    ):
        return original
    import torch

    text = music_pass([wave], opts.device)[0]
    tokens = text.split()
    if (
        not tokens
        or len(tokens) > opts.max_words_per_second * len(wave) / SR
        or any(w in banned or not bare_word(w) for w in tokens)
    ):
        return original
    before, after = letters_of(" ".join(original)), letters_of(text)
    if not before or not after or before == after or max(len(before), len(after)) > 480:
        return original
    # Only run the extra encoder pass when the two readings disagree.
    givia = replace(opts, model_hf=GIVIA)
    states = []
    with asr._lock, torch.inference_mode(), _capture_letters(states)(givia, wave):
        proc, net = asr._hf_model(givia)
        features = proc(wave, sampling_rate=SR, return_tensors="pt").input_features
        net.model.encoder(features.to(opts.device, net.dtype))
    if not states or states[0] is None:
        return original
    z = states[0]
    positions = (0.02 * (np.arange(len(z)) + 0.5)) / em.frame_sec
    window = em.logprobs[np.clip(positions.astype(int), 0, len(em.logprobs) - 1)]
    alphabet = settings()[0]["auxiliary"]["alphabet"]
    vocab = {c: i for i, c in enumerate(alphabet)}
    _, groups = _letter_columns(em, alphabet)
    scores = 0.4 * _pool_letters(window, groups) + z
    if not np.isfinite(scores).all():
        return original
    heard = _letter_path(scores, alphabet)
    costs = ctc_costs(scores, vocab, [before, after])
    edits = Levenshtein.distance(before, after)
    gain = (Levenshtein.distance(before, heard) - Levenshtein.distance(after, heard)) / edits
    change = (costs[before] - costs[after]) / (2 * edits)
    if 0.6 * gain + 0.4 * np.clip(change, -1, 1) > 0:
        return _split_reading(em, bounds, original, text, opts.max_words_per_second, len(wave) / SR)
    return original


def _letter_columns(em, alphabet):
    cols = [0] * len(em.vocab)
    for c, i in em.vocab.items():
        if len(c) == 1 and letters_of(c) in alphabet:
            cols[i] = alphabet.index(letters_of(c))
    by_label = [[i for i, j in enumerate(cols) if j == k] for k in range(len(alphabet))]
    return cols, by_label


def _pool_letters(window, by_label):
    return (
        np.stack(
            [
                np.logaddexp.reduce(window[:, ix], axis=1) if len(ix) > 1 else window[:, ix[0]]
                for ix in by_label
            ],
            axis=-1,
        )
        .astype(np.float16)
        .astype(np.float32)
    )


def _retain_vocal(matched, raw, em, probe):
    """Keep an audible phrase if the matched version would fail the timing filter."""
    if (
        len(raw.words) < 3
        or matched.text == raw.text
        or (matched.words and align.heard_ratio(em, matched) >= 0.25)
    ):
        return matched
    if align.heard_ratio(em, raw) >= 0.25 and align.heard_ratio(probe, raw) >= 0.40:
        return raw
    return matched


def _plain_readings(cache, opts):
    """Run only the decoder a second time with the existing Persian encoder states."""
    import torch
    from transformers.generation.utils import GenerationMixin
    from transformers.modeling_outputs import BaseModelOutput

    with asr._lock, torch.inference_mode():
        proc, model = asr._hf_model(replace(opts, model_hf=GIVIA))
        cfg = model.generation_config
        if not (
            getattr(cfg, "no_timestamps_token_id", None)
            and "<|fa|>" in (getattr(cfg, "lang_to_id", None) or {})
            and "transcribe" in (getattr(cfg, "task_to_id", None) or {})
        ):
            return {}
        prompt = [
            cfg.decoder_start_token_id,
            cfg.lang_to_id["<|fa|>"],
            cfg.task_to_id["transcribe"],
            cfg.no_timestamps_token_id,
        ]
        blocked = sorted(
            set(
                (cfg.suppress_tokens or [])
                + list(range(cfg.no_timestamps_token_id + 1, model.config.vocab_size))
            )
        )
        results = {}
        keys = sorted(cache, key=lambda k: cache[k][0])
        for i in range(0, len(keys), 8):
            ids = keys[i : i + 8]
            limit = min(245, max(26, round(7 * max(cache[k][0] for k in ids) + 12)))
            inputs = torch.cat([cache[k][1] for k in ids]).to(opts.device, dtype=model.dtype)
            hidden = BaseModelOutput(last_hidden_state=inputs)
            tokens = GenerationMixin.generate(
                model,
                encoder_outputs=hidden,
                decoder_input_ids=torch.tensor([prompt] * len(ids), device=opts.device),
                suppress_tokens=blocked,
                num_beams=1,
                do_sample=False,
                max_new_tokens=limit,
                use_cache=True,
            )
            for k, text in zip(
                ids, proc.batch_decode(tokens, skip_special_tokens=True), strict=True
            ):
                results[k] = text.strip()
        return results


def _whole_vote(texts, p, z, alphabet, selector):
    """Rank substitutions from four readings and preserve untouched words."""
    norm = [_spelling_tokens(t) for t in texts]
    base, *alternatives = norm
    original = texts[0].split()
    widths = [len(_spelling_tokens(word)) for word in original]
    if sum(widths) != len(base) or not all(widths):
        return texts[0]
    key = letters_of
    dist = Levenshtein.distance
    raw = key("".join(base))
    if not 1 <= len(raw) <= 360 or len(base) < 4:
        return texts[0]
    variants = {}
    for src, v in enumerate(alternatives):
        if len(v) > max(len(base) * 2, 18):
            continue
        for a, b, i, j in _disagreements(base, v):
            if i == j or a == b or max(b - a, j - i) > 6:
                continue
            replacement = tuple(v[i:j])
            if max(len("".join(base[a:b])), len("".join(replacement))) > 28:
                continue
            variants.setdefault((a, b, replacement), set()).add(src)
    if not variants:
        return texts[0]
    edits = [dict(start=a, end=b, words=list(t)) for a, b, t in variants]
    candidates = [base] + [changed(base, e).split() for e in edits]
    spellings = [key("".join(v)) for v in candidates]
    acoustics = _vocal_scores(p, z, alphabet, spellings)
    letters = [key("".join(t)) for t in alternatives]
    wd = [dist(base, t) for t in alternatives]
    cd = [dist(raw, t) for t in letters]
    docs = [" " + " ".join(v) + " " for v in alternatives]
    features = []
    for idx, ((a, b, t), sources) in enumerate(variants.items(), 1):
        n = max(b - a, len(t))
        delta = dist(raw, spellings[idx])
        k = max(delta, 1)
        wg = [(d - dist(candidates[idx], q)) / n for d, q in zip(wd, alternatives, strict=True)]
        cg = [(d - dist(spellings[idx], q)) / k for d, q in zip(cd, letters, strict=True)]
        before = " " + " ".join(base[max(0, a - 1) : b + 1]) + " "
        after = " " + " ".join([*base[max(0, a - 1) : a], *t, *base[b : b + 1]]) + " "
        votes = [int(after in seq) - int(before in seq) for seq in docs]
        x = [
            n,
            delta,
            int(not delta),
            len(t),
            b - a,
            len(t) - (b - a),
            len(spellings[idx]) - len(raw),
            len(sources),
            int(a == 0),
            int(b == len(base)),
            min(a, len(base) - b),
            0,
            0,
            int("می" in t or "نمی" in t),
            int("می" in base[a:b] or "نمی" in base[a:b]),
        ]
        for scores, scale in acoustics:
            step = (scores[0][1] - scores[idx][1]) / k
            gain = (scores[0][0] - scores[idx][0]) / k
            x.extend(
                [
                    gain,
                    np.clip(step / scale, -1, 1),
                    np.clip(step, -12, 12),
                    0.6 * gain + 0.4 * np.clip(step / scale, -1, 1),
                    scores[0][0] / len(raw),
                ]
            )
        for signal in (wg, cg, votes):
            x.extend([*signal, float(np.mean(signal)), min(signal), max(signal)])
        features.append(x)
    x = np.asarray(features, dtype=float)
    if not np.isfinite(x).all():
        return texts[0]
    gains = (selector.predict(x) - 0.30) * x[:, 0] ** 0.72
    gains[(x[:, 2] > 0) & (x[:, 0] > 2)] = 0.0
    selected = select_edits(edits, gains)
    if sum(x[q, 0] for q in selected) > max(2, len(base) * 0.4):
        return texts[0]
    if sum(x[q, 2] for q in selected) > 1:
        selected = [q for q in selected if not x[q, 2]]
    if not selected:
        return texts[0]
    return _display_changes(base, original, widths, edits, selected)


def _display_changes(base, original, widths, edits, selected):
    # A half-space can yield two scoring tokens inside one displayed word.
    # Expand just the words that overlap a correction.
    touched = {i for j in selected for i in range(edits[j]["start"], edits[j]["end"])}
    inserts = {edits[j]["start"] for j in selected if edits[j]["start"] == edits[j]["end"]}
    display = []
    index = 0
    for word, n in zip(original, widths, strict=True):
        if touched.isdisjoint(range(index, index + n)) and inserts.isdisjoint(
            range(index + 1, index + n)
        ):
            display.extend([word] + [""] * (n - 1))
        else:
            display.extend(base[index : index + n])
        index += n
    return " ".join(apply(display, edits, selected).split())


def _alternate_vote(opts, bounds, rows, em, states, output, cache, banned, *, plain=None):
    """Check audible phrases only. Never use the untimed decoder by itself."""
    if (
        not cache
        or len(cache) != len(output)
        or len(states) != len(output)
        or any(t is None for t in cache)
    ):
        return output
    cfg = settings()[0]
    if "alternate" not in cfg:
        return output
    alphabet = cfg["auxiliary"]["alphabet"]
    selector = Frozen(cfg["alternate"])
    _, columns = _letter_columns(em, alphabet)
    keep = {}
    for k, (span, text, state) in enumerate(zip(bounds, output, states, strict=True)):
        if (
            state is not None
            and len(text.split()) >= 4
            and align.heard_ratio(em, _line(span, text)) >= 0.25
        ):
            keep[k] = cache[k]
    if not keep:
        return output
    readings = _plain_readings(keep, opts)
    if plain is not None:
        plain.update(readings)
    result = list(output)
    for k, alt in readings.items():
        a, b = bounds[k]
        z = states[k]
        p = _passage_letters(a, z, em, columns)
        if not np.isfinite(p).all() or not np.isfinite(z).all():
            continue
        g, _, t, c = rows[k]
        proposed = _whole_vote([output[k], g, t, c, alt], p, z, alphabet, selector)
        w = proposed.split()
        if (
            proposed == output[k]
            or not 3 <= len(w) <= (b - a) * opts.max_words_per_second
            or any(q in banned or not bare_word(q) for q in w)
        ):
            continue
        if align.heard_ratio(em, _line((a, b), proposed)) >= 0.25:
            result[k] = proposed
    return result


def _vocal_scores(p, z, alphabet, spellings):
    dist = Levenshtein.distance
    vocab = {c: i for i, c in enumerate(alphabet)}
    acoustics = []
    for matrix, scale in ((p, 5.0), (0.4 * p + z, 2.0), (0.22 * p + z, 2.0)):
        heard = _letter_path(matrix, alphabet)
        # Bound CTC working memory on long, highly disputed passages.
        costs = {}
        forms = list(dict.fromkeys(spellings))
        for begin in range(0, len(forms), 24):
            costs.update(ctc_costs(matrix, vocab, forms[begin : begin + 24]))
        acoustics.append(([(dist(v, heard), costs[v]) for v in spellings], scale))
    return acoustics


def _passage_letters(a, z, em, columns):
    pos = (a + 0.02 * (np.arange(len(z)) + 0.5)) / em.frame_sec
    matrix = em.logprobs[np.clip(pos.astype(int), 0, len(em.logprobs) - 1)]
    return _pool_letters(matrix, columns)


def _network_partitions(x, y):
    """Align substitutions first by how closely their spellings match."""
    m, n = len(x), len(y)
    M = np.zeros((m + 1, n + 1))
    step = np.zeros((m + 1, n + 1), int)
    M[:, 0] = np.arange(m + 1)
    M[0, :] = np.arange(n + 1)
    for i, old in enumerate(x, 1):
        for j, new in enumerate(y, 1):
            dist = Levenshtein.distance(old, new) / max(len(old), len(new))
            choices = [
                M[i - 1, j - 1] + (0.57 + 0.85 * dist if dist else 0.0),
                M[i - 1, j] + 1,
                M[i, j - 1] + 1,
            ]
            M[i, j] = min(choices)
            step[i, j] = choices.index(M[i, j])
    i = m
    j = n
    chunks = []
    while i or j:
        op = 1 if j == 0 else 2 if i == 0 else step[i, j]
        u = i - int(op != 2)
        v = j - int(op != 1)
        chunks.append((u, i, v, j))
        i, j = u, v
    return chunks[::-1]


def _network_propose(forms):
    pivot = forms[0]
    alts = forms[1:]
    opts = defaultdict(dict)
    for q, alt in enumerate(alts):
        for a, b, i, j in _disagreements(pivot, alt):
            if max(b - a, j - i) > 16:
                continue
            base = pivot[a:b]
            other = alt[i:j]
            parts = _network_partitions(base, other)
            for h in range(len(parts)):
                for u in range(h + 1, min(len(parts), h + 5) + 1):
                    m, _, p, _ = parts[h]
                    _, n, _, r = parts[u - 1]
                    if m == n and (r - p > 3 or len(parts) > 7):
                        continue
                    if p == r and (n - m > 3 or len(parts) > 7):
                        continue
                    if (
                        u - h > 1
                        and u - h != len(parts)
                        and not (m == n or p == r or n - m != r - p)
                    ):
                        continue
                    if n - m == r - p and pivot[a + m : a + n] == other[p:r]:
                        continue
                    if max(len("".join(base[m:n])), len("".join(other[p:r]))) > 30:
                        continue
                    opts[(a + m, a + n, tuple(other[p:r]))][q] = (
                        len(parts),
                        h == 0 and u == len(parts),
                    )
    return opts


def _sheet_choices(lines, reads, sheet):
    # Align neighboring words across the entire song before mapping them to vocal passages.
    docs = [sum(lines, []), *[sum(pieces, []) for pieces in zip(*reads, strict=True)], sheet]
    options = _network_propose(docs)
    starts = np.cumsum([0] + list(map(len, lines))).tolist()
    edits = [[] for line in lines]
    for (a, b, v), src in options.items():
        for k, w in enumerate(lines):
            lo = starts[k]
            hi = starts[k + 1]
            if a < lo:
                break
            if b <= hi and w and b - a < len(w):
                edits[k].append((a - lo, b - lo, v, src))
    phrases = []
    for seq in docs:
        count = Counter()
        for n in range(1, 7):
            count.update(tuple(seq[i : i + n]) for i in range(len(seq) - n + 1))
        phrases.append(count)
    return docs[0], starts, edits, phrases


def _network_context(song, phrases, start, end, new):
    word = tuple(song[start:end])
    for left, right in [(0, 0), (1, 0), (0, 1), (1, 1), (2, 2)]:
        prefix = tuple(song[max(0, start - left) : start])
        suffix = tuple(song[end : end + right])
        diff = []
        for q, w in enumerate(phrases):
            b0 = w[prefix + word + suffix]
            b1 = w[prefix + new + suffix]
            diff.append(int(b1 > 0) - int(b0 > 0))
            if q in (0, 5):
                yield from (min(b0, 5), min(b1, 5), min(b1, 5) - min(b0, 5))
        yield from diff
        yield sum(diff[1:5])


def _network_edit(base, readings, options, p, z, alphabet, context):
    """Measure each edit with three letter models, four transcripts and song context."""
    dist = Levenshtein.distance
    song, phrases, lo = context
    choices = [base] + [base[:a] + list(v) + base[b:] for a, b, v, src in options]
    spell = [letters_of("".join(t)) for t in choices]
    letters = spell[0]
    scores = _vocal_scores(p, z, alphabet, spell)
    rawchars = [letters_of("".join(t)) for t in readings]
    w0 = [dist(base, t) for t in readings]
    c0 = [dist(letters, t) for t in rawchars]
    features = []
    edits = []
    for idx, (a, b, v, src) in enumerate(options, 1):
        before = letters_of("".join(base[a:b]))
        after = letters_of("".join(v))
        delta = dist(before, after)
        if not delta or not 0 < len(spell[idx]) <= 400:
            continue
        n = max(b - a, len(v))
        f = [
            n,
            delta,
            0,
            b - a,
            len(v),
            len(v) - (b - a),
            len(after) - len(before),
            len(src),
            int(a == 0),
            int(b == len(base)),
            min(a, len(base) - b),
            int(a == b),
            int(not v),
            len(before),
            len(after),
            delta / max(len(before), len(after), 1),
            int(before.startswith(("می", "نمی"))),
            int(after.startswith(("می", "نمی"))),
            int(before.endswith(("ه", "و"))),
            int(after.endswith(("ه", "و"))),
        ]
        for fields, scale in scores:
            l0, r0 = fields[0]
            l1, r1 = fields[idx]
            lv = (l0 - l1) / delta
            gap = (r0 - r1) / delta
            f.extend(
                [
                    lv,
                    np.clip(gap, -25, 25),
                    0.6 * lv + 0.4 * np.clip(gap / scale, -1, 1),
                    l0 / max(len(letters), 1),
                ]
            )
        if not np.isfinite(f).all():
            continue
        for q in range(5):
            orig, whole = src.get(q, (0, False))
            f.extend([int(q in src), orig, int(whole)])
        wg = [(d0 - dist(choices[idx], t)) / n for d0, t in zip(w0, readings, strict=True)]
        cg = [(d0 - dist(spell[idx], t)) / delta for d0, t in zip(c0, rawchars, strict=True)]
        for vec in (wg, cg):
            f.extend([*vec, min(vec), max(vec), float(np.mean(vec))])
        f.extend(_network_context(song, phrases, lo + a, lo + b, v))
        edits.append(dict(start=a, end=b, words=list(v)))
        features.append(f)
    return edits, np.asarray(features, dtype=float)


def _context_match(lines, spans, rows, raw, reference, em, states, max_rate, banned):
    cfg = settings()[0]
    if (
        "network" not in cfg
        or not states
        or len(states) != len(lines)
        or any(v is None for v in states)
    ):
        return lines
    alphabet = cfg["auxiliary"]["alphabet"]
    _, columns = _letter_columns(em, alphabet)
    model = cfg["network"]
    weights = np.array(model["weights"], dtype=float)
    base = [
        _spelling_tokens(line.text) if line.words and align.heard_ratio(em, line) >= 0.25 else []
        for line in lines
    ]
    reads = [
        [_spelling_tokens(text) for text in (g, t, c, y)]
        for (g, _, t, c), y in zip(rows, raw, strict=True)
    ]
    sheet = _spelling_tokens(reference.plain_text())
    if not sheet or not any(base):
        return lines
    song, starts, options, phrases = _sheet_choices(base, reads, sheet)
    result = list(lines)
    for k, w in enumerate(base):
        if not options[k] or not 2 <= len(w) <= 100:
            continue
        original = lines[k].text.split()
        widths = [len(_spelling_tokens(t)) for t in original]
        if sum(widths) != len(w) or not all(widths):
            continue
        a, b = spans[k]
        z = states[k]
        p = _passage_letters(a, z, em, columns)
        if not np.isfinite(p).all() or not np.isfinite(z).all():
            continue
        edits, x = _network_edit(
            w, reads[k], options[k], p, z, alphabet, (song, phrases, starts[k])
        )
        if not edits or weights.shape != (x.shape[1],):
            continue
        gains = (x @ weights + model["offset"]) * x[:, 0] ** 0.72
        selected = select_edits(edits, gains)
        if not selected or sum(x[q, 0] for q in selected) > max(len(w) * 0.35, 3):
            continue
        text = _display_changes(w, original, widths, edits, selected)
        words = text.split()
        if (
            not words
            or len(words) > (b - a) * max_rate
            or any(t in banned or not bare_word(t) for t in words)
        ):
            continue
        line = _line((a, b), text, lines[k])
        if align.heard_ratio(em, line) >= 0.25:
            result[k] = line
    return result


def _boundary_options(words, readings):
    # Only the positions of spaces can differ between the original and the proposal.
    letters = "".join(words)
    starts = np.cumsum([0] + [len(t) for t in words]).tolist()
    loc = {n: i for i, n in enumerate(starts)}
    proposals = {}
    for index, other in enumerate(readings):
        if not other or other == words:
            continue
        raw = "".join(other)
        if len(raw) > 5000:
            continue
        at = {n: i for i, n in enumerate(np.cumsum([0] + list(map(len, other))).tolist())}
        for a, b, n in _matched_runs(letters, raw):
            if n < 3:
                continue
            anchors = [
                (loc[q], at[q - a + b]) for q in range(a, a + n + 1) if q in loc and q - a + b in at
            ]
            for (i, j), (u, v) in itertools.pairwise(anchors):
                item = other[j:v]
                if words[i:u] == item or max(u - i, v - j) > 3:
                    continue
                proposals.setdefault((i, u, tuple(item)), {})[index] = min(
                    starts[i] - a, a + n - starts[u]
                )
    return proposals


def _boundary_features(words, readings):
    options = _boundary_options(words, readings)
    edits = []
    features = []
    if not options:
        return edits, np.empty((0, 0))
    dist = Levenshtein.distance
    initial = [dist(words, z) for z in readings]
    contexts = [" " + " ".join(z) + " " for z in readings]
    for (a, b, other), src in options.items():
        old = words[a:b]
        new = list(other)
        separate = new if len(new) > len(old) else old
        if separate[0] in ("می", "نمی") or "".join(old) != "".join(new):
            continue
        width = max(len(new), len(old))
        row = [
            width,
            len(new) - len(old),
            int(a == 0),
            int(b == len(words)),
            len("".join(old)),
            len(separate[0]),
            len(separate[-1]),
            int(separate[-1] in ("و", "رو")),
            int(separate[-1] in ("ها", "های", "ام", "ای", "هام", "ایم", "اش")),
            len(src),
            max(src.values()),
            len(words),
        ]
        edited = words[:a] + new + words[b:]
        for i in range(len(readings)):
            row.extend([int(i in src), min(src.get(i, -1), 10)])
        for base, hyp in zip(initial, readings, strict=True):
            row.extend([(base - dist(edited, hyp)) / width, base / len(words)])
        for left_size, right_size in ((0, 0), (1, 0), (0, 1), (1, 1)):
            left = words[max(0, a - left_size) : a]
            right = words[b : b + right_size]
            before = " " + " ".join(left + old + right) + " "
            after = " " + " ".join(left + new + right) + " "
            for context in contexts:
                row.append(int(after in context) - int(before in context))
        edits.append(dict(start=a, end=b, words=new))
        features.append(row)
    return edits, np.asarray(features, dtype=float)


def _lexical_spacing(words, readings, scores, expand):
    # Score only possible boundaries. No spelling change is allowed.
    y = np.zeros(sum(map(len, words)))
    if not len(y):
        return [], np.empty((0, 0))
    ix = np.cumsum([0] + list(map(len, words)))
    y[ix[1:] - 1] = 1
    forms = list(readings)
    if expand:
        letters = "".join(words)
        for q in scores.T:
            t = "".join(c + " " if b > 0 else c for c, b in zip(letters, q, strict=True))
            forms.append(t.split())
    edits, features = _boundary_features(words, forms)
    if not edits:
        return edits, features
    addon = []
    for e in edits:
        a, b = e["start"], e["end"]
        before = y[ix[a] : ix[b]]
        after = np.zeros_like(before)
        after[np.cumsum(list(map(len, e["words"]))) - 1] = 1
        diff = (after - before) @ scores[ix[a] : ix[b]]
        addon.append([*diff, min(diff), max(diff), float(np.mean(diff))])
    return edits, np.concatenate([features, np.asarray(addon)], axis=1)


@lru_cache(maxsize=1)
def _spacing_weights():
    """Load the four word-boundary predictors trained on independent songs."""
    import hashlib

    from safetensors.torch import load

    config = settings()[0]["spacing"]
    data = Path(__file__).with_name("persian_spacing.safetensors").read_bytes()
    if hashlib.sha256(data).hexdigest() != config["sha256"]:
        raise ValueError("Incorrect Persian spacing model")
    weights = load(data)
    if tuple(weights["enc.0.weight"].shape) != (len(config["alphabet"]), 80):
        raise ValueError("Incorrect Persian spacing vocabulary")
    return weights


def _spacing_scores(words, alphabet):
    import torch
    from torch.nn import functional as fn

    weights = _spacing_weights()
    code = {c: j for j, c in enumerate(alphabet)}
    x = [0] * 6 + [code.get(c, 1) for c in "".join(words)] + [0] * 6

    def params(name):
        return (weights[name + ".weight"], weights[name + ".bias"])

    with torch.inference_mode():
        x = fn.embedding(torch.tensor([x]), weights["enc.0.weight"])
        for i, d in enumerate((1, 1, 2, 4, 2, 1), 1):
            label = f"enc.{i}."
            y = fn.layer_norm(x, (80,), *params(label + "l.0"))
            y = fn.conv1d(y.transpose(1, 2), *params(label + "c"), padding=d, dilation=d)
            x = x + fn.linear(fn.gelu(y.transpose(1, 2)), *params(label + "f.1"))
        x = fn.layer_norm(x, (80,), *params("enc.7"))
        return fn.linear(x, *params("enc.8"))[0, 6:-6].numpy()


def _matched_spacing(lines, spans, rows, raw, reference, em, max_rate, banned):
    """Revise spacing in automatically matched text while preserving all other characters."""
    config = settings()[0].get("spacing")
    if not config or not reference:
        return lines
    sheet = _spelling_tokens(reference.plain_text())
    if not sheet or len("".join(sheet)) > 5000:
        return lines
    classifier = Frozen(config["selector"])
    out = list(lines)
    for k, (line, span, row, y) in enumerate(zip(lines, spans, rows, raw, strict=True)):
        original = line.text.split()
        w = _spelling_tokens(line.text)
        if not w or len(w) > 100 or len("".join(w)) > 400:
            continue
        widths = [len(_spelling_tokens(word)) for word in original]
        if not all(widths) or sum(widths) != len(w) or align.heard_ratio(em, line) < 0.25:
            continue
        readings = [_spelling_tokens(q) for q in (row[0], row[2], row[3], y)] + [sheet]
        scores = _spacing_scores(w, config["alphabet"])
        if not np.isfinite(scores).all():
            continue
        edits, x = _lexical_spacing(w, readings, scores, config["expand"])
        if not edits:
            continue
        value = (classifier.predict(x) - config["margin"]) * x[:, 0] ** 0.7
        selected = select_edits(edits, value)
        if not selected:
            continue
        text = _display_changes(w, original, widths, edits, selected)
        if "".join(text.split()).replace("‌", "") != "".join(original).replace("‌", ""):
            continue
        if len(text.split()) > (span[1] - span[0]) * max_rate or any(
            t in banned or not bare_word(t) for t in text.split()
        ):
            continue
        revised = _line(span, text, line)
        if align.heard_ratio(em, revised) >= 0.25:
            out[k] = revised
    return out


def _audio_changes(base, readings, letters, alphabet, more=None):
    song, starts, options, phrases = _sheet_choices(base, readings, [])
    blocks = []
    for k, (words, reads, acoustic) in enumerate(zip(base, readings, letters, strict=True)):
        block = dict(texts=[" ".join(words)], opts=[], features=[])
        blocks.append(block)
        if not 2 <= len(words) <= 100 or len("".join(words)) > 360 or acoustic is None:
            continue
        p, z = acoustic
        if not np.isfinite(p).all() or not np.isfinite(z).all():
            continue
        choices = {
            (a, b, v): src
            for a, b, v, src in options[k]
            if a < b
            and v
            and max(b - a, len(v)) <= 6
            and max(len("".join(words[a:b])), len("".join(v))) <= 28
        }
        extra = more[k] if more is not None else {}
        for key in extra:
            choices.setdefault(key, {})
        if not choices or len(choices) > 380:
            continue
        edits, x = _network_edit(
            words,
            reads,
            [(a, b, v, src) for (a, b, v), src in choices.items()],
            p,
            z,
            alphabet,
            (song, phrases, starts[k]),
        )
        for e, f in zip(edits, x, strict=True):
            key = e["start"], e["end"], tuple(e["words"])
            g = extra.get(key, (0, 0, 0))
            block["opts"].append(e)
            block["texts"].append(changed(words, e))
            block["features"].append([*f.tolist(), *g])
    return blocks


def _suggest_words(base, tok, model, encode):
    """Propose plausible one-word near neighbors. Do not accept on language likelihood alone."""
    import torch

    out = [{} for _ in base]
    words = sum(base, [])
    indexed = [(k, i) for k, w in enumerate(base) for i, t in enumerate(w)]
    tests = []
    for off, t in enumerate(words):
        if not 2 <= len(t) <= 12:
            continue
        left = [v for w in words[max(0, off - 8) : off] for v in encode(w)]
        right = [v for w in words[off + 1 : off + 9] for v in encode(w)]
        if max(len(left), len(right)) > 90 or len(left) + len(right) < 4:
            continue
        ids = [tok.cls_token_id, *left, tok.mask_token_id, *right, tok.sep_token_id]
        tests.append((off, ids, len(left) + 1))
    tests.sort(key=lambda item: len(item[1]))
    device = model.device
    for pos in range(0, len(tests), 128):
        seg = tests[pos : pos + 128]
        n = len(seg)
        width = (len(seg[-1][1]) + 7) // 8 * 8
        x = torch.tensor([v + [0] * (width - len(v)) for _, v, _ in seg], device=device)
        h = model.bert(input_ids=x, attention_mask=(x != 0).long()).last_hidden_state
        h = h[torch.arange(n, device=device), torch.tensor([i for _, _, i in seg], device=device)]
        values, ids = model.cls(h).float().log_softmax(-1).topk(80)
        for (off, _, _), score, idx in zip(
            seg, values.cpu().tolist(), ids.cpu().tolist(), strict=True
        ):
            k, i = indexed[off]
            old = letters_of(words[off])
            limit = 1 if len(old) < 4 else 2
            choices = []
            for r, (v, q) in enumerate(zip(tok.convert_ids_to_tokens(idx), score, strict=True)):
                if q < -10:
                    break
                if (
                    abs(len(v) - len(old)) > limit
                    or not re.fullmatch(r"[آ-ی]+", v)
                    or _spelling_tokens(v) != [v]
                ):
                    continue
                word = letters_of(v)
                d = Levenshtein.distance(word, old)
                if not d or d > limit or d > max(len(old), len(word)) * 0.52:
                    continue
                choices.append((q - 2 * d, v, [1, 1 / (r + 1), q]))
            for _, v, g in sorted(choices, reverse=True)[:3]:
                out[k][i, i + 1, (v,)] = g
    return out


def _mask_plans(blocks, tok, encode):
    words = [p["texts"][0].split() for p in blocks]
    flat = sum(words, [])
    ids = {}
    groups = []
    offset = 0

    def generate(left, focus, right):
        seq = left + focus + right
        prompt = [tok.cls_token_id]
        lengths = []
        for w in seq:
            t = encode(w)
            lengths.append(len(t))
            prompt.extend(t)
        prompt.append(tok.sep_token_id)
        if len(prompt) > 300:
            raise ValueError("Overlong context")
        masks = [[], [], []]
        start = 1
        for i, n in enumerate(lengths):
            direct = i - len(left)
            dist = max(-direct, direct - len(focus) + 1, 0)
            if dist <= 2:
                for q in range(start, start + n):
                    # Mask the target and all following subwords of this word only.
                    row = tuple(
                        prompt[:q] + [tok.mask_token_id] * (start + n - q) + prompt[start + n :]
                    )
                    if len(ids) > 40000:
                        raise ValueError("Too many mask positions")
                    index = ids.setdefault((row, q), len(ids))
                    masks[dist].append((index, prompt[q]))
            start += n
        return masks

    for block, row in zip(blocks, words, strict=True):
        for e in block["opts"]:
            a, b = offset + e["start"], offset + e["end"]
            left, right = flat[max(0, a - 8) : a], flat[b : b + 8]
            groups.append([generate(left, v, right) for v in [flat[a:b], e["words"]]])
        offset += len(row)
    return ids, groups


def _mask_scores(model, ids, groups):
    import torch

    if not ids:
        return np.empty((0, 24))
    needed = [{} for _ in ids]
    for pair in groups:
        for g in pair:
            for row in g:
                for i, t in row:
                    needed[i][t] = None
    order = sorted(ids, key=lambda p: len(p[0]))
    for j in range(0, len(order), 160):
        seg = order[j : j + 160]
        n = len(seg)
        w = (len(seg[-1][0]) + 7) // 8 * 8
        z = torch.tensor([list(x) + [0] * (w - len(x)) for x, q in seg], device=model.device)
        h = model.bert(input_ids=z, attention_mask=(z != 0).long()).last_hidden_state
        h = h[
            torch.arange(n, device=model.device),
            torch.tensor([q for x, q in seg], device=model.device),
        ]
        logits = model.cls(h).float().log_softmax(-1)
        indices = []
        tokens = []
        for k, el in enumerate(seg):
            target = list(needed[ids[el]])
            indices.extend([k] * len(target))
            tokens.extend(target)
        take = (
            logits[
                torch.tensor(indices, device=model.device),
                torch.tensor(tokens, device=model.device),
            ]
            .cpu()
            .tolist()
        )
        for k, t, v in zip(indices, tokens, take, strict=True):
            needed[ids[seg[k]]][t] = v

    def stats(g):
        vals = []
        logp = []
        for row in g:
            lp = [needed[i][t] for i, t in row]
            logp.extend(lp)
            vals.extend(
                [
                    len(lp),
                    sum(lp),
                    sum(lp) / max(1, len(lp)),
                    min(lp, default=0),
                    sum(max(v, -6) for v in lp),
                    lp[0] if lp else 0,
                ]
            )
        return np.array(
            vals
            + [
                sum(logp),
                sum(logp) / max(1, len(logp)),
                min(logp, default=0),
                sum(max(v, -6) for v in logp),
            ]
        )

    rows = []
    for a, b in groups:
        u, v = stats(a), stats(b)
        rows.append([*(v - u), u[2], v[2]])
    result = np.asarray(rows)
    return result


@lru_cache(maxsize=1)
def _context_model(device):
    """Run a frozen Persian masked language model locally. The inputs stay on this device."""
    import torch
    from transformers import BertForMaskedLM, BertTokenizer

    name = "sbunlp/fabert"
    options = dict(revision="4cad2850ab81452041924fad29010ec0361322b6", token=False)
    tok = BertTokenizer.from_pretrained(name, **options)
    dtype = torch.float16 if device in ("mps", "cuda") else torch.float32
    model = BertForMaskedLM.from_pretrained(name, dtype=dtype, use_safetensors=True, **options)
    if (
        len(tok) != 50000
        or model.config.vocab_size != len(tok)
        or tok.pad_token_id != 0
        or (tok.cls_token_id, tok.sep_token_id, tok.mask_token_id) != (101, 102, 103)
    ):
        raise ValueError("Incompatible Persian context model")
    return tok, model.requires_grad_(False).eval().to(device)


def _word_context(opts, bounds, rows, em, states, output, plain, banned):
    """Compare alternative words with surrounding words and vocal evidence before lyric lookup."""
    import logging

    import torch

    cfg = settings()[0]
    selector = cfg.get("word_context")
    if (
        not selector
        or not plain
        or len(output) > 48
        or len(output) != len(states)
        or any(v is None for v in states)
    ):
        return output
    base = [_spelling_tokens(t) for t in output]
    if sum(len(b) for b in base) > 1500 or any(len(v) > 48 for words in base for v in words):
        return output
    reads = [
        [_spelling_tokens(v) for v in (g, t, c, plain.get(k, ""))]
        for k, (g, _, t, c) in enumerate(rows)
    ]
    if any(len(t) > 180 for line in reads for t in line):
        return output
    alphabet = cfg["auxiliary"]["alphabet"]
    _, columns = _letter_columns(em, alphabet)
    signals = [
        (_passage_letters(a, z, em, columns), z)
        if len(w) >= 2 and align.heard_ratio(em, _line((a, b), t)) >= 0.25
        else None
        for (a, b), w, z, t in zip(bounds, base, states, output, strict=True)
    ]
    if not any(q is not None for q in signals):
        return output
    try:
        with torch.inference_mode():
            tok, model = _context_model(opts.device)

            @lru_cache(maxsize=4096)
            def encode(t):
                return tuple(tok.encode(t, add_special_tokens=False))

            proposals = _suggest_words(base, tok, model, encode) if selector["expand"] else None
            blocks = _audio_changes(base, reads, signals, alphabet, proposals)
            if not any(v["opts"] for v in blocks):
                return output
            ids, groups = _mask_plans(blocks, tok, encode)
            scores = _mask_scores(model, ids, groups)
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning(
            "Skipping optional Persian context pass (%s)", type(exc).__name__
        )
        return output
    if not np.isfinite(scores).all():
        return output
    clf = Frozen(selector["model"])
    result = list(output)
    pos = 0
    for k, block in enumerate(blocks):
        edits = block["opts"]
        if not edits:
            continue
        x = np.column_stack([block["features"], scores[pos : pos + len(edits)]])
        pos += len(edits)
        text = output[k]
        orig = text.split()
        widths = [len(_spelling_tokens(w)) for w in orig]
        if not all(widths) or sum(widths) != len(base[k]):
            continue
        gains = (clf.predict(x) - selector["cut"]) * x[:, 0] ** 0.72
        selected = select_edits(edits, gains)
        if not selected or sum(x[q, 0] for q in selected) > max(2, len(base[k]) * 0.4):
            continue
        revised = _display_changes(base[k], orig, widths, edits, selected)
        tokens = revised.split()
        a, b = bounds[k]
        if (
            not tokens
            or len(tokens) > (b - a) * opts.max_words_per_second
            or any(w in banned or not bare_word(w) for w in tokens)
        ):
            continue
        if align.heard_ratio(em, _line((a, b), revised)) >= 0.25:
            result[k] = revised
    return result


def _segmentation_options(base, readings, alphabet):
    blocks = []
    for w, reads in zip(base, readings, strict=True):
        block = dict(texts=[" ".join(w)], opts=[], features=[])
        blocks.append(block)
        if not w or len(w) > 100 or len("".join(w)) > 360:
            continue
        scores = _spacing_scores(w, alphabet)
        starts = np.cumsum([0] + list(map(len, w)))
        # A common source must not be the only one allowed to propose an alternative.
        forms = _boundary_options(w, reads)
        for i, t in enumerate(w):
            for p in range(1, len(t)):
                if scores[starts[i] + p - 1].max() > -4.0:
                    forms.setdefault((i, i + 1, (t[:p], t[p:])), {})
            if i + 1 < len(w):
                if scores[starts[i + 1] - 1].min() < 4.0:
                    forms.setdefault((i, i + 2, (t + w[i + 1],)), {})
                merged = t + w[i + 1]
                for p in range(1, len(merged)):
                    if (
                        p != len(t)
                        and (scores[starts[i] + p - 1] - scores[starts[i] + len(t) - 1]).max()
                        > -0.3
                    ):
                        forms.setdefault((i, i + 2, (merged[:p], merged[p:])), {})
        for (a, b, u), src in forms.items():
            before = w[a:b]
            after = list(u)
            if "".join(before) != "".join(after):
                continue
            if len("".join(after)) > 20 or len(before) > 3 or len(after) > 3:
                continue
            old = np.cumsum(list(map(len, before)))[:-1] - 1
            new = np.cumsum(list(map(len, after)))[:-1] - 1
            y = scores[starts[a] : starts[b]]
            diff = y[new].sum(0) - y[old].sum(0)
            part = after if len(after) > len(before) else before
            prefix = int(part[0] in ("می", "نمی"))
            f = [
                max(len(after), b - a),
                len(after) - len(before),
                0,
                prefix,
                int(part[-1] in ("و", "رو", "را")),
                int(
                    part[-1]
                    in (
                        "ها",
                        "های",
                        "ام",
                        "ای",
                        "هام",
                        "ایم",
                        "اش",
                        "ی",
                        "ش",
                        "تر",
                        "ترین",
                        "م",
                        "ت",
                        "ه",
                    )
                ),
                len(part[0]),
                len(part[-1]),
                sum(map(len, part)),
                len(src),
                max(src.values(), default=-1),
                int(a == 0),
                int(b == len(w)),
            ]
            f.extend([*diff, min(diff), max(diff), float(np.mean(diff))])
            for L, R in [(0, 0), (1, 0), (0, 1), (1, 1)]:
                left = w[max(0, a - L) : a]
                right = w[b : b + R]

                def phrase(t, left=left, right=right):
                    return " " + " ".join(left + t + right) + " "

                for d in reads:
                    txt = " " + " ".join(d) + " "
                    f.append(int(phrase(after) in txt) - int(phrase(before) in txt))
            e = dict(start=a, end=b, words=after)
            block["opts"].append(e)
            block["texts"].append(changed(w, e))
            block["features"].append(f)
    return blocks


def _resegment(output, reads, bounds, em, rate, banned, model_info, tree, cut):
    """Review word boundaries without modifying any spoken letters."""
    import logging

    import torch

    words = [_spelling_tokens(t) for t in output]
    if not words or not any(words) or sum(len(w) for w in words) > 1500 or len(words) > 48:
        return output
    if len(reads) != len(words) or any(
        len(q) != 5 or any(len("".join(row)) > 5000 for row in q) for q in reads
    ):
        return output
    config = settings()[0]["spacing"]
    try:
        with torch.inference_mode():
            tok, model = model_info

            @lru_cache(maxsize=4096)
            def encode(word):
                return tuple(tok.encode(word, add_special_tokens=False))

            blocks = _segmentation_options(words, reads, config["alphabet"])
            if not any(block["opts"] for block in blocks):
                return output
            ids, groups = _mask_plans(blocks, tok, encode)
            x = _mask_scores(model, ids, groups)
    except (RuntimeError, ValueError, ImportError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "Skipping word boundary review (%s)", type(exc).__name__
        )
        return output
    if not np.isfinite(x).all():
        return output
    clf = Frozen(tree)
    pos = 0
    result = list(output)
    for k, (w, text, span, block) in enumerate(zip(words, output, bounds, blocks, strict=True)):
        edits = block["opts"]
        if not edits:
            continue
        features = np.column_stack([block["features"], x[pos : pos + len(edits)]])
        pos += len(edits)
        if not np.isfinite(features).all():
            continue
        orig = text.split()
        widths = [len(_spelling_tokens(t)) for t in orig]
        if not all(widths) or sum(widths) != len(w):
            continue
        score = clf.predict(features)
        model = settings()[0].get("morphology")
        margin = cut
        if model:
            score = 0.65 * score + 0.35 * _morphology_scores(model, w, edits, features)
            margin -= 0.1
        values = (score - margin) * features[:, 0] ** 0.72
        select = select_edits(edits, values)
        if not select or sum(features[q, 0] for q in select) > max(2, len(w) * 0.4):
            continue
        revised = _display_changes(w, orig, widths, edits, select)
        if "".join(revised.split()).replace("‌", "") != "".join(orig).replace("‌", ""):
            continue
        if (
            not revised
            or len(revised.split()) > (span[1] - span[0]) * rate
            or any(t in banned or not bare_word(t) for t in revised.split())
        ):
            continue
        if min(align.heard_ratio(em, _line(span, t)) for t in (text, revised)) >= 0.25:
            result[k] = revised
    return result


def _audio_boundaries(output, opts, rows, prior, plain, bounds, em, banned):
    import logging

    selector = settings()[0].get("segmentation")
    if not selector or not plain:
        return output, None
    try:
        context = _context_model(opts.device)
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning(
            "Skipping word boundary review (%s)", type(exc).__name__
        )
        return output, None
    docs = [
        [_spelling_tokens(t) for t in (r[0], r[2], r[3], plain.get(k, ""), prior[k])]
        for k, r in enumerate(rows)
    ]
    text = _resegment(
        output,
        docs,
        bounds,
        em,
        opts.max_words_per_second,
        banned,
        context,
        selector["model"],
        selector["audio_cut"],
    )
    return text, (output, opts.device)


def _matched_boundaries(
    lines, meta, rows, bounds, ref, em, rate, banned, states=None, voice=None, *, reuse=None
):
    import logging

    selector = settings()[0].get("segmentation")
    if not selector or not meta or not ref:
        return lines
    original, device = meta
    if len(original) != len(lines) or len(lines) > 48:
        return lines
    sheet = _spelling_tokens(ref.plain_text())
    if not sheet or len("".join(sheet)) > 5000:
        return lines
    # Match the native unheard-line filter without removing any input line here.
    audible = [
        line.text if line.words and align.heard_ratio(em, line) >= 0.25 else "" for line in lines
    ]
    if not any(audible):
        return lines
    docs = [
        [_spelling_tokens(v) for v in (r[0], r[2], r[3], t)] + [sheet]
        for r, t in zip(rows, original, strict=True)
    ]
    try:
        # The app may have released its audio models between transcription and lookup.
        # A fresh model here stays local to this function.
        info = (
            _context_model(device)
            if _context_model.cache_info().currsize
            else _context_model.__wrapped__(device)
        )
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning(
            "Skipping matched word boundary review (%s)", type(exc).__name__
        )
        return lines
    y = _resegment(
        audible, docs, bounds, em, rate, banned, info, selector["model"], selector["sheet_cut"]
    )
    output = [
        line if not a or a == b else _line(span, b, line)
        for line, a, b, span in zip(lines, audible, y, bounds, strict=True)
    ]
    if reuse is not None:
        reuse.append(info)
    return _check_matched_words(output, rows, bounds, sheet, em, rate, banned, info, states, voice)


def _peak_tracks(p, z, alphabet):
    # Each group of repeated nonblank labels supplies one unit with its peak probability.
    out = []
    for raw in (p, 0.4 * p + z):
        scores = raw.astype(float)
        scores -= scores.max(1, keepdims=True)
        scores = np.exp(scores)
        scores /= scores.sum(1, keepdims=True)
        greedy = scores.argmax(1)
        starts = np.r_[0, np.flatnonzero(greedy[1:] != greedy[:-1]) + 1]
        stop = np.r_[starts[1:], len(greedy)]
        ids = greedy[starts]
        nonzero = ids != 0
        letters = "".join(alphabet[k] for k in ids[nonzero])

        peaks = np.maximum.reduceat(scores.max(1), starts)[nonzero]
        out.append((letters, peaks, (stop - starts)[nonzero]))
    return out


def _support_letters(w):
    return letters_of("".join(w))


def _support_mapping(u, v):
    """Return aligned indices and insertion spans from the unit edit path.

    Store each column of the edit matrix as positive and negative bit
    differences. Trim equal ends and prefer deletion before insertion in ties.
    """
    m, n = len(u), len(v)
    left = 0
    while left < min(m, n) and u[left] == v[left]:
        left += 1
    i, j = m, n
    while min(i, j) > left and u[i - 1] == v[j - 1]:
        i -= 1
        j -= 1
    words = np.full(m, -1, dtype=int)
    words[:left] = np.arange(left)
    words[i:] = np.arange(j, n)
    index = {}
    for a, c in enumerate(u[left:i]):
        index[c] = index.get(c, 0) | (1 << a)
    history = [(-1, 0)]
    for c in v[left:j]:
        pos, neg = history[-1]
        hit = index.get(c, 0)
        delta = hit | (((hit & pos) + pos) ^ pos)
        inc = ((neg | ~(pos | delta)) << 1) | 1
        dec = (pos & delta) << 1
        mask = hit | neg
        history.append((dec | ~(mask | inc), inc & mask))
    gaps = []
    while i > left or j > left:
        if i > left:
            bit = 1 << (i - left - 1)
            if history[j - left][0] & bit:
                i -= 1
                continue
            if not history[j - left - 1][1] & bit:
                i -= 1
                j -= 1
                words[i] = j
                continue
        j -= 1
        if gaps and gaps[-1][0] == i:
            gaps[-1] = (i, j, gaps[-1][2])
        else:
            gaps.append((i, j, j + 1))
    return words, gaps[::-1]


def _support_focus(u, v, h, start, end):
    ids, gaps = h
    j = ids[start:end]
    heard = j >= 0
    pos = j[heard]
    left = np.arange(start, end)[heard]
    extras = sum(d - c for a, c, d in gaps if start <= a <= end)
    return left, pos, extras


def _token_support(u, signal, h, a, b):
    v, confidence, width = signal
    loc, r, extra = _support_focus(u, v, h, a, b)
    same = np.asarray([u[i] == v[j] for i, j in zip(loc, r, strict=True)], dtype=bool)
    n = b - a
    ok = int(same.sum())
    val = confidence[r]
    return np.array(
        [
            ok,
            n - ok,
            n - len(r),
            extra,
            n - ok + extra,
            ok / max(1, n),
            val[same].sum(),
            val[~same].sum(),
            val[same].sum() / max(1, n),
            val[same].min(initial=1),
            val[~same].max(initial=0),
            width[r[same]].sum() / max(1, n),
        ]
    )


def _peak_features(base, edits, readings, p, z, alphabet):
    signals = _peak_tracks(p, z, alphabet)
    source = _support_letters(base)
    bounds = np.cumsum([0] + [len(_support_letters([w])) for w in base])

    others = [_support_letters(q) for q in readings]
    sources = others + [q[0] for q in signals]
    alignments = [_support_mapping(source, v) for v in sources]
    out = []
    phonetic = str.maketrans("صثضظذطحغ", "سسزززتهق")
    for e in edits:
        i, j = e["start"], e["end"]
        a, b = bounds[i], bounds[j]
        change = _support_letters(e["words"])
        new = source[:a] + change + source[b:]
        c = a + len(change)
        x = []
        diff = max(1, Levenshtein.distance(source[a:b], change))
        x.extend(
            [
                Levenshtein.distance(source[a:b].translate(phonetic), change.translate(phonetic))
                / diff,
                int(source[a:b].translate(phonetic) == change.translate(phonetic)),
            ]
        )
        by = []
        for q, (v, h) in enumerate(zip(sources, alignments, strict=True)):
            h2 = _support_mapping(new, v)
            if q >= len(others):
                sig = signals[q - len(others)]
                bef = _token_support(source, sig, h, a, b)
                aft = _token_support(new, sig, h2, a, c)
                x.extend([*bef, *aft, *((aft - bef) / diff)])
            pair = []
            for k in (0, 3):

                def score(u, m, end, a=a, k=k, v=v):
                    start = max(0, a - k)
                    right = min(len(u), end + k)
                    loc, r, extra = _support_focus(u, v, m, start, right)
                    cost = (
                        right
                        - start
                        + extra
                        - sum(u[i] == v[j] for i, j in zip(loc, r, strict=True))
                    )
                    return np.array([int(cost == 0), cost / max(1, right - start), cost])

                before = score(source, h, b)
                after = score(new, h2, c)
                pair.extend([*before[:2], *after[:2], (before[2] - after[2]) / diff])
            by.append(pair)
        x.extend(np.ravel(by))
        x.extend(np.mean(by, 0))
        x.extend(np.min(by, 0))
        x.extend(np.max(by, 0))
        out.append(x)
    return np.asarray(out)


def _support_options(bounds, rate, em, states, base, reads, sheet, alpha, *, gaps=False):
    song, starts, choices, phrases = _sheet_choices(base, reads, sheet)
    _, columns = _letter_columns(em, alpha)
    blocks = []
    for k, ((a, b), w, docs, z, opts) in enumerate(
        zip(bounds, base, reads, states, choices, strict=True)
    ):
        block = dict(texts=[" ".join(w)], opts=[], features=[])
        blocks.append(block)
        if gaps:
            opts = [
                (lo, hi, t, sources)
                for lo, hi, t, sources in opts
                if (lo == hi or not t)
                and max(hi - lo, len(t)) <= 3
                and len(w) + len(t) - (hi - lo) <= (b - a) * rate
            ]
        if not 2 <= len(w) <= 100 or len("".join(w)) > 360 or not opts or len(opts) > 380:
            continue
        p = _passage_letters(a, z, em, columns)
        edits, feat = _network_edit(w, docs, opts, p, z, alpha, (song, phrases, starts[k]))
        if not edits:
            continue
        peaks = _peak_features(w, edits, docs, p, z, alpha)
        for e, r, x in zip(edits, feat, peaks, strict=True):
            v = changed(w, e)
            if not v or len(v.split()) > (b - a) * rate:
                continue
            block["texts"].append(v)
            block["opts"].append(e)
            block["features"].append([*r.tolist(), *x.tolist()])
    return blocks


def _adjust_support(block, cfg, line, span, em, banned, rate, *, spelling=None):
    opts = block["opts"]
    if not opts:
        return line
    x = np.asarray(block["features"])
    if not np.isfinite(x).all():
        return line
    if spelling == "pair_audio":
        scores = Frozen(cfg).predict(x) - 0.15
        scores[(x[:, 26] < 0) | (x[:, 7] > 0)] = 0
    elif spelling == "pair_matched":
        scores = np.tanh((x @ np.asarray(cfg["weights"]) + cfg["offset"]) / 2) - 0.15
        scores[(x[:, 26] < 0) | (x[:, 22] < 0)] = 0
    elif spelling is not None:
        scores = np.tanh((x @ np.asarray(cfg["weights"]) + cfg["offset"]) / 2)
        if spelling == "matched":
            # Keep the automatic match unless an independent reading supports the change.
            scores[(x[:, 26] < 0) | (x[:, 296] == 0)] = 0
    else:
        if isinstance(cfg, Frozen):
            scores = cfg.predict(x)
        else:
            scores = x @ np.asarray(cfg["weights"]) + cfg["offset"] - cfg["cut"]
        scores[(x[:, 26] < 0) | (x[:, 22] < 0)] = 0
    indices = select_edits(opts, scores * x[:, 0] ** 0.72)
    base = block["texts"][0].split()
    if not indices or sum(x[q, 0] for q in indices) > max(2, len(base) * 0.4):
        return line
    original = line.text.split()
    widths = [len(_spelling_tokens(q)) for q in original]
    if not all(widths) or sum(widths) != len(base):
        return line
    text = _display_changes(base, original, widths, opts, indices)
    new = text.split()
    if (
        not new
        or len(new) > rate * (span[1] - span[0])
        or any(t in banned or not bare_word(t) for t in new)
    ):
        return line
    alt = _line(span, text, line)
    if min(align.heard_ratio(em, alt), align.heard_ratio(em, line)) < 0.25:
        return line
    return alt


def _check_matched_words(lines, rows, bounds, sheet, em, rate, banned, info, states, voice):
    """Review contested words after automatic matching with local acoustic confidence."""
    import logging

    import torch

    cfg = settings()[0]
    model = cfg.get("confidence")
    if (
        not model
        or not states
        or voice is None
        or len(lines) != len(states)
        or len(lines) != len(voice)
    ):
        return lines
    if any(q is None or q.ndim != 2 or len(q) == 0 or not np.isfinite(q).all() for q in states):
        return lines
    base = [
        _spelling_tokens(loc.text) if loc.words and align.heard_ratio(em, loc) >= 0.25 else []
        for loc in lines
    ]
    if sum(len(w) for w in base) > 1500 or any(len(t) > 48 for w in base for t in w):
        return lines
    reads = [
        [_spelling_tokens(t) for t in (r[0], r[2], r[3], v)]
        for r, v in zip(rows, voice, strict=True)
    ]
    if any(len(q) > 180 for group in reads for q in group):
        return lines
    alpha = cfg["auxiliary"]["alphabet"]
    try:
        with torch.inference_mode():
            blocks = _support_options(bounds, rate, em, states, base, reads, sheet, alpha)
            if not any(b["opts"] for b in blocks):
                return lines
            tok, net = info

            @lru_cache(maxsize=4096)
            def encode(t):
                return tuple(tok.encode(t, add_special_tokens=False))

            ids, groups = _mask_plans(blocks, tok, encode)
            scores = _mask_scores(net, ids, groups)
    except (ImportError, RuntimeError, ValueError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "Skipping optional word confidence check (%s)", type(exc).__name__
        )
        return lines
    if not np.isfinite(scores).all():
        return lines
    i = 0
    output = []
    for line, span, block in zip(lines, bounds, blocks, strict=True):
        for row in block["features"]:
            row.extend(scores[i].tolist())
            i += 1
        output.append(_adjust_support(block, model, line, span, em, banned, rate))
    return output


def _character_evidence(words, edit):
    a = edit["start"]
    b = edit["end"]
    v = edit["words"]
    u = words[a:b]
    s = "".join(u)
    if "".join(v) != s:
        return {}
    left = words[a - 1] if a else "#"
    right = words[b] if b < len(words) else "#"
    z = defaultdict(float)
    for sign, parts in [(-1, u), (1, v)]:
        for w in parts:
            z["w" + w] += sign
            for width in (1, 2, 3):
                if len(w) > width:
                    z["i" + w[:width]] += sign * 0.4
                    z["f" + w[-width:]] += sign * 0.4
        pos = 0
        for m, r in zip(parts[:-1], parts[1:], strict=True):
            pos += len(m)
            for width in (1, 2, 3):
                x = s[max(0, pos - width) : pos]
                y = s[pos : pos + width]
                z["t" + x + "/" + y] += sign * 0.7
                z["p" + m + "/" + y] += sign * 0.6
                z["q" + x + "/" + r] += sign * 0.6
            z["L" + m] += sign
            z["R" + r] += sign
            z["B" + m + "/" + r] += sign
            z["start" + left[-2:] + "/" + m] += sign * 0.5
            z["end" + r + "/" + right[:2]] += sign * 0.5
    return dict(z)


def _character_bucket(key):
    """Signed bucket equivalent to FeatureHasher using MurmurHash3 x86, seed zero."""
    data = key.encode("utf-8")
    mask = 0xFFFFFFFF
    h = 0
    for i in range(0, len(data), 4):
        part = data[i : i + 4]
        k = (int.from_bytes(part, "little") * 0xCC9E2D51) & mask
        k = (((k << 15) | (k >> 17)) * 0x1B873593) & mask
        h ^= k
        if len(part) == 4:
            h = (((h << 13) | (h >> 19)) * 5 + 0xE6546B64) & mask
    h ^= len(data)
    h = ((h ^ (h >> 16)) * 0x85EBCA6B) & mask
    h = ((h ^ (h >> 13)) * 0xC2B2AE35) & mask
    h ^= h >> 16
    return (h % 32768, 1) if h < 2**31 else ((2**32 - h) % 32768, -1)


def _morphology_scores(weights, words, edits, x):
    prior = x @ np.asarray(weights["inputs"]) + weights["offset"]
    buckets = weights["characters"]
    for i, edit in enumerate(edits):
        for key, scale in _character_evidence(words, edit).items():
            if scale:
                col, sign = _character_bucket(key)
                prior[i] += sign * scale * buckets[col]
    return prior


def _patch_gaps(output, rows, plain, bounds, em, states, opts, banned):
    """Reread short insertions and deletions already proposed by an audio decoder."""
    import logging

    import torch

    cfg = settings()[0]
    if (
        "gaps" not in cfg
        or not plain
        or not states
        or len(bounds) > 48
        or len(output) != len(states)
    ):
        return output
    if any(z is None or z.ndim != 2 or not len(z) or not np.isfinite(z).all() for z in states):
        return output
    base = [_spelling_tokens(t) for t in output]
    if sum(map(len, base)) > 1500 or any(len(q) > 48 for w in base for q in w):
        return output
    reads = [
        [_spelling_tokens(t) for t in (r[0], r[2], r[3], plain.get(k, ""))]
        for k, r in enumerate(rows)
    ]
    if any(len(q) > 180 for doc in reads for q in doc):
        return output
    try:
        with torch.inference_mode():
            blocks = _support_options(
                bounds,
                opts.max_words_per_second,
                em,
                states,
                base,
                reads,
                [],
                cfg["auxiliary"]["alphabet"],
                gaps=True,
            )
            if not any(block["opts"] for block in blocks):
                return output
            tok, net = _context_model(opts.device)

            @lru_cache(maxsize=4096)
            def encode(t):
                return tuple(tok.encode(t, add_special_tokens=False))

            ids, groups = _mask_plans(blocks, tok, encode)
            scores = _mask_scores(net, ids, groups)
    except (ImportError, RuntimeError, ValueError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "Skipping disputed word count check (%s)", type(exc).__name__
        )
        return output
    if not np.isfinite(scores).all():
        return output
    model = Frozen(cfg["gaps"])
    revised = list(output)
    i = 0
    for k, (span, block, text) in enumerate(zip(bounds, blocks, output, strict=True)):
        for row in block["features"]:
            row.extend(scores[i].tolist())
            i += 1
        line = _line(span, text)
        changed_line = _adjust_support(
            block, model, line, span, em, banned, opts.max_words_per_second
        )
        if changed_line is not line:
            revised[k] = changed_line.text
    return revised


def _ending_regions(end, duration, em):
    """Restrict extra decoding to dense groups of acoustic peaks after the last voice span."""
    if duration - end < 0.9:
        return []
    lo = int(end / em.frame_sec)
    raw = em.logprobs[lo : int(duration / em.frame_sec)].argmax(1)
    peaks = [
        i
        for i, t in enumerate(raw)
        if t not in (em.blank_id, em.delim_id) and (not i or raw[i - 1] != t)
    ]
    if len(peaks) < 12:
        return []
    groups = [[peaks[0]]]
    for i in peaks[1:]:
        if (i - groups[-1][-1]) * em.frame_sec > 2.3 or (i - groups[-1][0]) * em.frame_sec > 23:
            groups.append([])
        groups[-1].append(i)
    candidates = []
    for g in groups:
        if len(g) < 12:
            continue
        a = max(end, (lo + g[0]) * em.frame_sec - 0.65)
        b = min(duration, (lo + g[-1]) * em.frame_sec + 0.75)
        if 0.9 <= b - a <= len(g):
            candidates.append((a, b))
    return candidates if len(candidates) <= 3 else []


def _ending_text(texts, p, z, alphabet, span, rate, banned):
    """Require independent agreement and strong letter support before adding sung words."""
    first, second = map(letters_of, texts)
    similar = Levenshtein.normalized_similarity
    if not first or not second or similar(first, second) < 0.65:
        return ""
    evidence = [_letter_path(m, alphabet) for m in (p, z, 0.4 * p + z)]

    def support(text):
        return sum(
            w * similar(letters_of(text), u) for w, u in zip((0.3, 0.2, 0.5), evidence, strict=True)
        )

    text = max(texts, key=support)
    if support(text) < 0.75:
        return ""
    tokens = text.split()
    if not 2 <= len(tokens) <= (span[1] - span[0]) * rate:
        return ""
    if any(t in banned or not bare_word(t) for t in tokens):
        return ""
    if not re.search("[آ-غف-ی]", text):
        return ""
    return text


def _sung_ending(wave, end, opts, em, banned):
    import logging

    if "gaps" not in settings()[0]:
        return []
    trials = _ending_regions(end, len(wave) / SR, em)
    if not trials:
        return []
    alpha = settings()[0]["auxiliary"]["alphabet"]
    args = replace(opts, model_hf=GIVIA, hf_timestamps=False, hf_force_language=True)
    _, cols = _letter_columns(em, alpha)
    clips = [wave[int(a * SR) : int(b * SR)] for a, b in trials]
    result = []
    try:
        for span, clip, first in zip(trials, clips, music_pass(clips, opts.device), strict=True):
            if not first.strip():
                continue
            states = []
            with asr._lock, _capture_letters(states)(args, clip):
                words = asr._hf(clip, args, asr._suppress_list(args))
            if not states or states[0] is None or not np.isfinite(states[0]).all():
                continue
            second = " ".join(w.text for line in words for w in line)
            z = states[0]
            p = _passage_letters(span[0], z, em, cols)
            text = _ending_text(
                [first, second], p, z, alpha, span, opts.max_words_per_second, banned
            )
            if text:
                candidate = _line(span, text)
                if align.heard_ratio(em, candidate) >= 0.5:
                    result.append(candidate)
    except (RuntimeError, OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Skipping final vocal check (%s)", type(exc).__name__)
        return []
    return result


def _keep_single_ending(line, span, reading, ending, reference, emission):
    """Remove a second copy introduced solely by matching the final detected span.

    Preserve repetition when it also occurs in the audio draft or sheet. Never edit
    the waveform-derived ending or use this rule for user-provided lyrics.
    """
    if len(ending) != 1 or not line.words:
        return line
    tail = _spelling_tokens(ending[0].text)
    n = len(tail)
    if n < 3 or len("".join(tail)) < 8:
        return line
    prior = _spelling_tokens(reading)
    ref = _spelling_tokens(reference.plain_text())
    body = _spelling_tokens(line.text)
    if not prior or len(prior) < 3 or body[-n:] != tail or ref[-n:] != tail:
        return line
    if prior[-n:] == tail or ref[-2 * n : -n] == tail:
        return line
    trimmed = body[:-n]
    if trimmed != prior or trimmed[-3:] != ref[-n - 3 : -n]:
        return line
    # Keep display words and any existing line breaks in the unaffected prefix.
    remain = n
    stop = len(line.words)
    while stop and remain > 0:
        stop -= 1
        remain -= len(_spelling_tokens(line.words[stop].text))
    if remain or stop == 0:
        return line
    text = " ".join(w.text for w in line.words[:stop])
    if _spelling_tokens(text) != trimmed:
        return line
    revised = _line(span, text, line)
    if align.heard_ratio(emission, revised) < 0.5:
        return line
    return revised


def _distance_rows(source, target):
    # Each bit is the horizontal first difference at one target position.
    m = len(target)
    n = (m + 7) // 8
    index = {}
    for i, c in enumerate(target):
        index[c] = index.get(c, 0) | (1 << i)
    mask = (1 << m) - 1
    up, down = mask, 0
    buf = bytearray()
    for c in source:
        hit = index.get(c, 0)
        delta = (((hit & up) + up) ^ up) | hit
        inc = ((down | ~(up | delta)) << 1) | 1
        dec = (up & delta) << 1
        up = (dec | ~(hit | down | inc)) & mask
        down = inc & (hit | down)
        buf.extend(up.to_bytes(n, "little"))
        buf.extend(down.to_bytes(n, "little"))
    mat = np.zeros((len(source) + 1, m + 1), dtype=np.int32)
    mat[:, 0] = np.arange(len(source) + 1)
    mat[0, 1:] = 1
    if m and source:
        bits = np.unpackbits(
            np.frombuffer(buf, np.uint8).reshape(len(source), 2, n), axis=-1, bitorder="little"
        )
        mat[1:, 1:] = bits[:, 0, :m].astype(np.int32) - bits[:, 1, :m]
    return np.cumsum(mat, axis=1, dtype=np.int32)


def _single_letter(start, before, after):
    i = 0
    while i < min(len(before), len(after)) and before[i] == after[i]:
        i += 1
    a = i + int(len(before) >= len(after))
    b = i + int(len(after) >= len(before))
    if before[a:] != after[b:] or (a == i and b == i):
        raise ValueError("Expected exactly one changed letter")
    return start + i, start + a, ord(after[i]) if b > i else -1


def _distance_gains(source, target, patches):
    # The optimal alignment crosses the patch either with a gap or with
    # a match/substitution. Combine exact costs for the prefix and suffix.
    forward = _distance_rows(source, target)
    backward = _distance_rows(source[::-1], target[::-1])[::-1, ::-1]
    before = forward[-1, -1]
    chars = np.fromiter(map(ord, target), np.int32)
    gain = np.empty(len(patches), dtype=np.int32)
    for i in range(0, len(patches), 128):
        a, b, c = np.asarray(patches[i : i + 128], dtype=np.int32).T
        left = forward[a]
        right = backward[b]
        cost = np.min(left + right, axis=1) + (c != -1)
        if target:
            replace = np.min(left[:, :-1] + right[:, 1:] + (c[:, None] != chars), axis=1)
            cost = np.where(c == -1, cost, np.minimum(cost, replace))
        gain[i : i + len(cost)] = before - cost
    return gain


_SOUND_MAP = str.maketrans("صثضظذطحغ", "سسزززتهق")


def _spoken_form(t):
    return t.translate(_SOUND_MAP)


def _deletion_keys(t):
    yield t
    for i in range(len(t)):
        yield t[:i] + t[i + 1 :]


def _spelling_index(tok):
    index = defaultdict(list)
    lookup = {}
    for t, i in sorted(tok.get_vocab().items(), key=lambda a: a[1]):
        if 2 <= len(t) <= 13 and re.fullmatch("[آ-غف-ی]+", t) and _spelling_tokens(t) == [t]:
            u = letters_of(t)
            for k in set(_deletion_keys(u)):
                index[k].append(t)
            lookup[t] = i

    @lru_cache(16000)
    def near(t):
        q = letters_of(t)
        return sorted(
            {
                w
                for m in _deletion_keys(q)
                for w in index.get(m, [])
                if Levenshtein.distance(letters_of(w), q) == 1
            }
        )

    return lookup, near


def _spelling_options_near(lines, sig, docs, alpha, token, net, encode, voc):
    import torch

    ids, near = voc
    flat = sum(lines, [])
    start = 0
    questions = []
    results = [{} for w in lines]
    for k, (w, (p, z), read) in enumerate(zip(lines, sig, docs, strict=True)):
        if not (2 <= len(w) <= 100 and len("".join(w)) <= 360):
            start += len(w)
            continue
        orig = letters_of("".join(w))
        offset = np.cumsum([0] + [len(letters_of(t)) for t in w])
        ac = [_letter_path(u, alpha) for u in (p, 0.4 * p + z, z)]
        others = [letters_of("".join(r)) for r in read]
        sources = ac + others
        pairs = []
        patches = []
        for i, t in enumerate(w):
            u = letters_of(t)
            if 2 <= len(t) <= 12 and len(u) == len(t):
                for v in near(t):
                    pairs.append((i, v))
                    patches.append(_single_letter(int(offset[i]), u, letters_of(v)))
        if not pairs:
            start += len(w)
            continue
        if len(patches) > 24000 or any(len(g) > 2400 for g in sources):
            raise ValueError("Unusually long spelling comparison")
        deltas = np.column_stack([_distance_gains(orig, g, patches) for g in sources]).tolist()
        accepted = defaultdict(list)
        for (i, v), delta in zip(pairs, deltas, strict=True):
            if (
                max(delta[:3]) < 0
                and max(delta[3:]) <= 0
                and _spoken_form(letters_of(v)) != _spoken_form(letters_of(w[i]))
            ):
                continue
            accepted[i].append((v, delta))
        for i, candidates in accepted.items():
            t = w[i]
            h = start + i
            left = [v for q in flat[max(0, h - 9) : h] for v in encode(q)]
            right = [v for q in flat[h + 1 : h + 10] for v in encode(q)]
            if not 4 <= len(left) + len(right) <= 160:
                continue
            questions.append(
                (
                    k,
                    i,
                    t,
                    [token.cls_token_id, *left, token.mask_token_id, *right, token.sep_token_id],
                    len(left) + 1,
                    candidates,
                )
            )
        start += len(w)
    questions.sort(key=lambda t: len(t[3]))
    for off in range(0, len(questions), 96):
        chunk = questions[off : off + 96]
        width = (len(chunk[-1][3]) + 7) // 8 * 8
        x = torch.tensor(
            [q + [0] * (width - len(q)) for _, _, _, q, _, _ in chunk], device=net.device
        )
        h = net.bert(input_ids=x, attention_mask=(x != 0).long()).last_hidden_state
        h = h[
            torch.arange(len(chunk), device=net.device),
            torch.tensor([a[4] for a in chunk], device=net.device),
        ]
        scores = net.cls(h).float().log_softmax(-1).cpu().numpy()
        for (k, i, t, _, _, candidates), s in zip(chunk, scores, strict=True):
            old = s[ids[t]] if t in ids else -19.0
            best = s.max()
            values = []
            for v, d in candidates:
                new = float(s[ids[v]])
                ac = d[:3]
                read = d[3:]
                m = letters_of(t)
                n = letters_of(v)
                same = _spoken_form(m) == _spoken_form(n)
                evidence = max(ac) > 0 or max(read) > 0
                if not evidence and (new < -11 or new < old - 3) and not same:
                    continue
                if not evidence and (min(ac) < 0 and new < old - 1):
                    continue
                if new < -15 and max(read) <= 0:
                    continue
                changed = next(
                    (j for j, (a, b) in enumerate(zip(m, n, strict=False)) if a != b),
                    min(len(m), len(n)),
                )
                feature = [
                    new,
                    float(old),
                    float(new - old),
                    float(best - new),
                    int(t in ids),
                    int(same),
                    int(evidence),
                    changed,
                    len(m) - changed,
                    changed == 0,
                    changed >= max(len(m), len(n)) - 1,
                    *d,
                    sum(ac),
                    sum(read),
                    min(ac),
                    max(ac),
                    min(read),
                    max(read),
                ]
                rank = 0.35 * new + sum(ac) + sum(read) * 0.6 + int(same) * 0.75 + max(ac)
                values.append((rank, v, feature))
            for _, v, f in sorted(values, reverse=True)[:3]:
                results[k][i, i + 1, (v,)] = f
    return results


def _spelling_blocks(
    lines, rows, bounds, states, em, sheet, alpha, tok, net, *, pairs=False, cache=None
):
    @lru_cache(maxsize=8192)
    def encode(t):
        return tuple(tok.encode(t, add_special_tokens=False))

    _, cols = _letter_columns(em, alpha)
    sig = [(_passage_letters(a, z, em, cols), z) for (a, b), z in zip(bounds, states, strict=True)]
    vocab = cache[0] if cache else _spelling_index(tok)
    if pairs:
        alt = _pair_proposals(lines, sig, rows, alpha, vocab)
    else:
        alt = _spelling_options_near(lines, sig, rows, alpha, tok, net, encode, vocab)
    allwords, starts, possible, counts = _sheet_choices(lines, rows, sheet)
    blocks = []
    for k, (w, (p, z), opt, r) in enumerate(zip(lines, sig, alt, rows, strict=True)):
        block = dict(texts=[" ".join(w)], opts=[], features=[])
        blocks.append(block)
        if not opt:
            continue
        existing = {(a, b, v): src for a, b, v, src in possible[k]}
        options = [(a, b, v, existing.get((a, b, v), {})) for a, b, v in opt]
        edits, x = _network_edit(w, r, options, p, z, alpha, (allwords, counts, starts[k]))
        if not edits:
            continue
        peaks = _peak_features(w, edits, r, p, z, alpha)
        for e, y, features in zip(edits, x, peaks, strict=True):
            aux = opt[e["start"], e["end"], tuple(e["words"])]
            block["features"].append([*y.tolist(), *features.tolist(), *aux])
            block["opts"].append(e)
    ids, groups = _mask_plans(blocks, tok, encode)
    extra = _mask_scores(net, ids, groups)
    i = 0
    for b in blocks:
        for f in b["features"]:
            f.extend(extra[i].tolist())
            i += 1
    if cache is not None and not cache:
        cache.append(vocab)
    return blocks


def _review_spelling(
    lines,
    rows,
    other,
    bounds,
    em,
    states,
    rate,
    banned,
    *,
    device=None,
    reference=None,
    info=None,
    pairs=False,
    cache=None,
):
    """Test one-letter changes against the vocal signals and masked local word context."""
    import logging

    import torch

    cfg = settings()[0]
    mode = "matched" if reference is not None else "audio"
    model = cfg.get("pairs" if pairs else "neighbors", {}).get(mode)
    if (
        not model
        or not states
        or not 0 < len(lines) <= 48
        or len(lines) != len(states)
        or len(lines) != len(other)
    ):
        return lines
    if any(q is None or q.ndim != 2 or not len(q) or not np.isfinite(q).all() for q in states):
        return lines
    base = [
        _spelling_tokens(line.text)
        if reference is None or (line.words and align.heard_ratio(em, line) >= 0.25)
        else []
        for line in lines
    ]
    if sum(map(len, base)) > 1500 or any(len(q) > 48 for w in base for q in w):
        return lines
    sheet = _spelling_tokens(reference.plain_text()) if reference is not None else []
    docs = [
        [_spelling_tokens(t) for t in (r[0], r[2], r[3], voice)]
        for r, voice in zip(rows, other, strict=True)
    ]
    if len("".join(sheet)) > 5000 or any(len(q) > 180 for doc in docs for q in doc):
        return lines
    try:
        with torch.inference_mode():
            tok, net = info if info is not None else _context_model(device)
            blocks = _spelling_blocks(
                base,
                docs,
                bounds,
                states,
                em,
                sheet,
                cfg["auxiliary"]["alphabet"],
                tok,
                net,
                pairs=pairs,
                cache=cache,
            )
        return [
            _adjust_support(
                block,
                model,
                line,
                span,
                em,
                banned,
                rate,
                spelling="pair_" + mode if pairs else mode,
            )
            for block, line, span in zip(blocks, lines, bounds, strict=True)
        ]
    except (ImportError, RuntimeError, ValueError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "Skipping single-letter review (%s)", type(exc).__name__
        )
        return lines


def _pair_proposals(words, sig, docs, alpha, voc):
    lexical, near = voc

    def known(t):
        return t in lexical or t in ("و", "ی", "ه", "م", "ت", "ش")

    @lru_cache(maxsize=4096)
    def split(t):
        opts = set()
        if len(t) < 3 or len(t) > 13:
            return opts
        for j in range(1, len(t)):
            a, b = t[:j], t[j:]
            if known(a):
                opts.update((a, v) for v in near(b))
            if known(b):
                opts.update((v, b) for v in near(a))
        return opts

    for w, (p, z), read in zip(words, sig, docs, strict=True):
        if not (2 <= len(w) <= 100 and len("".join(w)) <= 360):
            yield {}
            continue
        orig = letters_of("".join(w))
        off = np.cumsum([0] + [len(letters_of(t)) for t in w])
        sources = [_letter_path(u, alpha) for u in (p, 0.4 * p + z, z)] + [
            letters_of("".join(r)) for r in read
        ]
        todo = []
        patches = []
        for i in range(len(w)):
            for size in (1, 2):
                if i + size > len(w):
                    continue
                v = "".join(w[i : i + size])
                if not 3 <= len(v) <= 13:
                    continue
                tests = split(v) if size == 1 else [(q,) for q in near(v)]
                for change in tests:
                    after = letters_of("".join(change))
                    todo.append((i, size, change, v, after))
                    patches.append(_single_letter(int(off[i]), letters_of(v), after))
        if not todo:
            yield {}
            continue
        if len(patches) > 24000 or any(len(g) > 2400 for g in sources):
            raise ValueError("Too many split or merge candidates")
        deltas = np.column_stack([_distance_gains(orig, g, patches) for g in sources]).tolist()
        opts = {}
        form = [" " + " ".join(r) + " " for r in read]
        ranked = defaultdict(list)
        for (i, size, change, v, s), delta in zip(todo, deltas, strict=True):
            ac = delta[:3]
            groups = delta[3:]
            count = sum(" " + " ".join(change) + " " in q for q in form)
            if max(ac + groups) < 1 and not count:
                continue
            if sum(ac) < -1 and not count:
                continue
            length = max(lexical.get(u, 2000) for u in change)
            rank = sum(ac) + sum(groups) * 0.55 + max(ac) + 2 * count - 0.45 * np.log1p(length)
            feature = [
                *delta,
                min(ac),
                max(ac),
                sum(ac),
                min(groups),
                max(groups),
                sum(groups),
                count,
                np.log1p(length),
                len(v),
                len(s),
                len(change[0]),
                len(change[-1]),
                int(change[0] in ("می", "نمی")),
                int(change[-1] in ("و", "رو", "را")),
            ]
            ranked[i, size].append((rank, change, feature))
        for (i, size), values in ranked.items():
            for _, change, f in sorted(values, reverse=True)[:2]:
                opts[i, i + size, change] = f
        yield opts
