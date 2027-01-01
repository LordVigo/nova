/** Die kleine Leiste am unteren Rand: Zustand, letzter Satz, Modus und die Knoepfe, die man im Gespraech braucht. */
package de.codepopper.nova.assist

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Rect
import android.graphics.Typeface
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.TextUtils
import android.text.style.ForegroundColorSpan
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import de.codepopper.nova.R
import de.codepopper.nova.core.Act
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.Press
import de.codepopper.nova.core.Shown
import de.codepopper.nova.core.Words

/** Einfache Views: Das Fenster des Assistenten hat keinen Lebenszyklus, an dem Compose haengen koennte. */
@SuppressLint("ViewConstructor")
class AssistBar(context: Context, private val press: (Act) -> Unit, private val mode: (String) -> Unit, open: () -> Unit) : FrameLayout(context) {
    private val title = text(20f, R.color.text).apply {
        typeface = Typeface.DEFAULT_BOLD
        accessibilityLiveRegion = ACCESSIBILITY_LIVE_REGION_POLITE
    }
    private val hint = text(15f, R.color.muted)
    private val sentence = text(17f, R.color.text).apply {
        maxLines = 4
        ellipsize = TextUtils.TruncateAt.END
    }
    private val modes = MODES.map { (name, label) -> button(label) { mode(name) }.apply { tag = name } }
    private val first = button("") {}
    private val second = button("") {}
    private val card = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundResource(R.drawable.assist_bar)
        clipToOutline = true
        setPadding(dp(16), dp(16), dp(16), dp(12))
        for (part in listOf(title, hint, sentence, row(modes), row(listOf(first, second, button("Öffnen", open))))) addView(part)
    }

    init {
        addView(card, LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL))
        setOnApplyWindowInsetsListener { _, insets -> // Das Fenster reicht bis unter die Leiste von Android.
            val edge = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
            setPadding(edge.left + dp(8), 0, edge.right + dp(8), edge.bottom + dp(8))
            WindowInsets.CONSUMED
        }
    }

    /** Aufgeklappt waere sie sonst doppelt so breit wie noetig. */
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        card.layoutParams.width = minOf(MeasureSpec.getSize(widthMeasureSpec) - paddingLeft - paddingRight, dp(560))
        super.onMeasure(widthMeasureSpec, heightMeasureSpec)
    }

    fun show(words: Words, shown: Shown, presses: List<Press>) {
        say(words)
        sentence.text = with(shown.sentence) {
            val who = context.getColor(if (own) R.color.you else R.color.agent)
            if (text.isEmpty()) "" else SpannableStringBuilder().append(if (own) "Du: " else "Nova: ", ForegroundColorSpan(who), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE).append(text)
        }
        sentence.visibility = if (sentence.text.isEmpty()) GONE else VISIBLE
        for (choice in modes) {
            choice.isSelected = choice.tag == shown.mode
            choice.isEnabled = shown.line == Line.ONLINE
            choice.alpha = if (choice.isEnabled) 1f else 0.4f
        }
        for ((index, view) in listOf(first, second).withIndex()) {
            val now = presses.getOrNull(index)
            view.visibility = if (now == null) GONE else VISIBLE
            view.text = now?.label
            view.isActivated = now?.act == Act.UNMUTE // Ein stummes Mikrofon soll niemand uebersehen.
            view.setOnClickListener { now?.act?.let(press) }
        }
    }

    fun say(words: Words) {
        title.text = words.title
        hint.text = words.text
        hint.visibility = if (words.text.isEmpty()) GONE else VISIBLE
    }

    /** Der sichtbare Teil. Alles andere im Fenster ist Luft. */
    fun place(): Rect? = Rect().takeIf { card.getGlobalVisibleRect(it) }

    private fun text(size: Float, color: Int) = TextView(context).apply {
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        setTextColor(context.getColor(color))
        setPadding(dp(4), 0, dp(4), dp(8))
    }

    private fun button(label: String, press: () -> Unit) = Button(context).apply {
        text = label
        isAllCaps = false
        stateListAnimator = null
        maxLines = 1
        setTextColor(context.getColorStateList(R.color.assist_button))
        setBackgroundResource(R.drawable.assist_button)
        setPadding(dp(4), 0, dp(4), 0)
        setAutoSizeTextTypeUniformWithConfiguration(11, 15, 1, TypedValue.COMPLEX_UNIT_SP) // Bei grosser Systemschrift passte „PC Vision“ nicht mehr hinein.
        setOnClickListener { press() }
    }

    private fun row(views: List<View>) = LinearLayout(context).apply {
        setPadding(0, dp(4), 0, 0)
        for (view in views) addView(view, LinearLayout.LayoutParams(0, dp(48), 1f).apply { setMargins(dp(3), 0, dp(3), dp(4)) })
    }

    private fun dp(value: Int) = Math.round(value * resources.displayMetrics.density)

    private companion object {
        val MODES = listOf("voice" to "Sprache", "vision" to "Vision", "screen" to "PC Vision", "mcp" to "Agent")
    }
}
