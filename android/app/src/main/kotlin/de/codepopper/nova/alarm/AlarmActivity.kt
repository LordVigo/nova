/** Der Wecker auf dem ganzen Bildschirm, auch ueber der Sperre. Einfache Views, dann geht er schon vor dem ersten Entsperren. Den Ton macht der Dienst,
    deshalb stoeren Drehen und Falten nicht. */
package de.codepopper.nova.alarm

import android.app.Activity
import android.content.Context
import android.content.res.Configuration
import android.graphics.Typeface
import android.media.AudioManager
import android.os.Bundle
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.Space
import android.widget.TextClock
import android.widget.TextView
import android.window.OnBackInvokedDispatcher
import de.codepopper.nova.Core
import de.codepopper.nova.NovaService
import de.codepopper.nova.R
import de.codepopper.nova.core.Act
import de.codepopper.nova.core.Round
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class AlarmActivity : Activity() {
    private val scope = MainScope()
    private val sentence by lazy {
        TextView(this).apply {
            setTextColor(getColor(R.color.text))
            gravity = Gravity.CENTER_HORIZONTAL or Gravity.TOP
            maxLines = 5
            ellipsize = TextUtils.TruncateAt.END
            setAutoSizeTextTypeUniformWithConfiguration(14, 26, 1, TypedValue.COMPLEX_UNIT_SP)
        }
    }
    private val awake by lazy { button("Ich bin wach").apply { isSelected = true } }
    private val later by lazy { button("Noch 10 Minuten") }
    private val talk by lazy { button("Mit Nova reden").apply { setOnClickListener { NovaService.start(this@AlarmActivity, Act.PRESS) } } }

    /** Immer dunkel: Hell blendete es im Bett. */
    override fun attachBaseContext(base: Context) {
        super.attachBaseContext(base)
        applyOverrideConfiguration(Configuration().apply { uiMode = Configuration.UI_MODE_NIGHT_YES })
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "Wecker"
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON or WindowManager.LayoutParams.FLAG_ALLOW_LOCK_WHILE_SCREEN_ON)
        volumeControlStream = AudioManager.STREAM_ALARM
        onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) {} // „Zurück“ stellt keinen Wecker ab.
        setContentView(face())
        scope.launch { planner.ringing.collect(::show) }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private fun show(round: Round?) {
        val call = round?.call ?: return finish() // Vielleicht hat jemand an einem anderen Geraet reagiert.
        sentence.text = call.text.ifEmpty { "Wecker von Nova" }
        awake.setOnClickListener { planner.react(call.id, "done") }
        later.setOnClickListener { planner.react(call.id, "later", "10") }
        talk.visibility = if (Core.online) View.VISIBLE else View.GONE
    }

    /** Die Uhrzeit ueber den Knoepfen. Quer am zugeklappten Handy ist dafuer kein Platz, dann stehen sie nebeneinander. */
    private fun face(): View {
        val screen = resources.configuration
        val tall = screen.screenHeightDp >= 480
        val clock = TextClock(this).apply {
            format24Hour = "HH:mm"
            format12Hour = "HH:mm"
            typeface = Typeface.create("sans-serif-light", Typeface.NORMAL)
            setTextColor(getColor(R.color.text))
            setTextSize(TypedValue.COMPLEX_UNIT_DIP, if (tall) 104f else 80f)
            gravity = Gravity.CENTER_HORIZONTAL
        }
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(Space(context), LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
            addView(clock, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(sentence, LinearLayout.LayoutParams(MATCH_PARENT, 0, 2f))
        }
        val buttons = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            for (button in listOf(awake, later, talk)) addView(button, LinearLayout.LayoutParams(MATCH_PARENT, dp(72)).apply { setMargins(0, dp(6), 0, dp(6)) })
        }
        return LinearLayout(this).apply {
            orientation = if (tall) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            setBackgroundColor(getColor(R.color.ground))
            val width = dp(minOf(480, screen.screenWidthDp - 2 * EDGE)) // Aufgeklappt waeren die Knoepfe sonst so breit wie der Tisch.
            addView(top, if (tall) LinearLayout.LayoutParams(width, 0, 1f) else LinearLayout.LayoutParams(0, MATCH_PARENT, 1f).apply { marginEnd = dp(EDGE) })
            addView(buttons, if (tall) LinearLayout.LayoutParams(width, WRAP_CONTENT) else LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            setOnApplyWindowInsetsListener { view, insets ->
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                view.setPadding(bars.left + dp(EDGE), bars.top + dp(EDGE), bars.right + dp(EDGE), bars.bottom + dp(EDGE))
                WindowInsets.CONSUMED
            }
        }
    }

    private fun button(label: String) = Button(this).apply {
        text = label
        isAllCaps = false
        stateListAnimator = null
        maxLines = 1
        setTextColor(context.getColorStateList(R.color.assist_button))
        setBackgroundResource(R.drawable.assist_button)
        setAutoSizeTextTypeUniformWithConfiguration(14, 22, 1, TypedValue.COMPLEX_UNIT_SP)
    }

    private fun dp(value: Int) = Math.round(value * resources.displayMetrics.density)

    private companion object {
        const val EDGE = 24
    }
}
