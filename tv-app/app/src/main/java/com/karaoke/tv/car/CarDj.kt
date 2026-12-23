package com.karaoke.tv.car

import kotlin.math.abs
import kotlin.math.min
import kotlin.random.Random

/**
 * Pure DJ mood-matching, shuffle, and surprise-mix logic for Android Auto (no Android dependencies,
 * so JVM unit tests verify mood proximity, artist spacing, language affinity, and variety directly).
 */
object CarDj {
    private fun artistKey(k: Kept): String = k.artist.trim().lowercase()

    /**
     * Musical distance between two songs (0 = identical vibe, larger = more different).
     * Uses real audio mood features extracted from levels.bin when available, plus language
     * affinity and duration pacing.
     */
    fun moodDistance(a: Kept, b: Kept): Double {
        var dist = 0.0
        val ma = a.mood
        val mb = b.mood
        if (ma != null && mb != null) {
            dist += 1.6 * abs(ma.energy - mb.energy) / 100.0
            dist += 1.8 * abs(ma.rhythm - mb.rhythm) / 100.0
            dist += 1.1 * abs(ma.bright - mb.bright) / 100.0
            dist += 1.0 * abs(ma.punch - mb.punch) / 100.0
            dist += 0.9 * abs(ma.bass - mb.bass) / 100.0
            dist += 0.5 * abs(ma.vocal - mb.vocal) / 100.0
            // Octave-aware tempo matching, weighted by beat steadiness so acoustic ballads aren't
            // skewed by noisy tempo estimates.
            val confidence = min(ma.rhythm, mb.rhythm) / 100.0
            val tDiff = min(
                abs(ma.tempo - mb.tempo).toDouble(),
                min(abs(ma.tempo - mb.tempo * 2).toDouble(), abs(ma.tempo * 2 - mb.tempo).toDouble()),
            )
            dist += 1.4 * confidence * min(1.0, tDiff / 45.0)
        } else {
            if (a.video != b.video) dist += 0.15
        }
        val la = a.language.trim().lowercase()
        val lb = b.language.trim().lowercase()
        if (la.isNotEmpty() && lb.isNotEmpty() && la != lb) dist += 0.95
        if (a.duration > 0 && b.duration > 0) {
            dist += 0.25 * min(1.0, abs(a.duration - b.duration) / 180.0)
        }
        return dist
    }

    /**
     * Builds a smooth, mood-matched DJ sequence flowing from [seed].
     * When [includeSeed] is false, returns only the upcoming tracks to append after [seed].
     */
    fun djQueue(
        seed: Kept,
        all: List<Kept>,
        recentIds: List<String> = emptyList(),
        count: Int = 40,
        topK: Int = 8,
        artistGap: Int = 4,
        excludeIds: Set<String> = emptySet(),
        includeSeed: Boolean = true,
        random: Random = Random.Default,
        rotation: RadioSlot? = null,
    ): List<Kept> {
        val recentSet = recentIds.toSet()
        fun key(id: String) = rotation?.recording(id) ?: id
        val ranks = rotation?.recentRanks(recentIds).orEmpty()
        val excluded = (excludeIds + seed.id).map(::key).toSet()
        val pool = all.filter { key(it.id) !in excluded }.toMutableList()
        val result = mutableListOf<Kept>()
        if (includeSeed) result += seed
        val recentArtists = ArrayDeque<String>()
        artistKey(seed).takeIf { it.isNotEmpty() }?.let { recentArtists.addLast(it) }

        var current = seed
        val target = count.coerceAtLeast(1)
        val kLimit = topK.coerceAtLeast(1)

        while (pool.isNotEmpty() && (if (includeSeed) result.size < target else result.size < target)) {
            val curArtist = artistKey(current)
            val scored = pool.mapIndexed { idx, candidate ->
                val who = artistKey(candidate)
                var score = 0.65 * moodDistance(current, candidate) + 0.35 * moodDistance(seed, candidate)
                if (who.isNotEmpty()) {
                    if (who == curArtist) score += 1.6
                    else if (who in recentArtists) score += 0.55
                }
                if (candidate.id in recentSet) score += 0.30
                idx to score
            }.sortedBy { it.second }

            // Only use a recent recording once there are no fresh choices.
            val eligible = if (ranks.isEmpty()) scored else {
                fun rank(i: Int) = ranks[key(pool[i].id)] ?: 0
                val first = scored.minOf { rank(it.first) }
                scored.filter { rank(it.first) == first }
            }
            val top = eligible.take(min(kLimit, eligible.size))
            val pickedIdx = weightedPick(top, random)
            val next = pool.removeAt(pickedIdx)
            result += next
            current = next
            val nextArtist = artistKey(next)
            if (nextArtist.isNotEmpty()) {
                recentArtists.addLast(nextArtist)
                while (recentArtists.size > artistGap.coerceAtLeast(1)) recentArtists.removeFirst()
            }
        }
        return result
    }

    private fun weightedPick(top: List<Pair<Int, Double>>, random: Random): Int {
        if (top.size == 1) return top[0].first
        val minScore = top[0].second
        val weights = top.map { (_, score) ->
            val delta = (score - minScore) + 0.12
            1.0 / (delta * delta)
        }
        val total = weights.sum()
        var r = random.nextDouble() * total
        for (i in top.indices) {
            r -= weights[i]
            if (r <= 0.0) return top[i].first
        }
        return top.last().first
    }

    /** Shuffles [songs] while separating back-to-back tracks by the same artist where possible. */
    fun shuffleQueue(songs: List<Kept>, random: Random = Random.Default): List<Kept> {
        if (songs.size <= 1) return songs.toList()
        val remaining = songs.shuffled(random).toMutableList()
        val out = ArrayList<Kept>(remaining.size)
        while (remaining.isNotEmpty()) {
            val prevArtist = out.lastOrNull()?.let(::artistKey).orEmpty()
            val pick = if (prevArtist.isEmpty()) 0 else {
                val diff = remaining.indexOfFirst { artistKey(it) != prevArtist }
                if (diff >= 0) diff else 0
            }
            out += remaining.removeAt(pick)
        }
        return out
    }

    /** Surprise mix: prefers songs not played recently, shuffled with artist spacing. */
    fun surpriseQueue(all: List<Kept>, recentIds: List<String>, random: Random = Random.Default): List<Kept> {
        if (all.size <= 1) return all.toList()
        val recent = recentIds.toSet()
        val fresh = all.filter { it.id !in recent }
        val older = all.filter { it.id in recent }
        return shuffleQueue(fresh, random) + shuffleQueue(older, random)
    }
}
