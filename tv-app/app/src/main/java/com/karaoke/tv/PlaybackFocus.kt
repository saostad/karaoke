package com.karaoke.tv

/** Phone mode and media focus can arrive in either order, or independently. */
internal class PlaybackFocus {
    private var call = false
    private var lost = false
    val blocked get() = call || lost
    var pending = false
        private set

    fun mode(active: Boolean, playing: Boolean): String? {
        call = active
        return reconcile(playing)
    }

    fun focus(gained: Boolean, playing: Boolean): String? {
        lost = !gained
        return reconcile(playing)
    }

    fun cancel() { pending = false }

    private fun reconcile(playing: Boolean): String? {
        if (blocked && playing) {
            pending = true
            return "interrupt"
        }
        if (!blocked && pending) {
            pending = false
            return "resumeFocus"
        }
        return null
    }
}
