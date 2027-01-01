package de.codepopper.nova.core

import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Die Beispiele in schnittstelle/beispiele schreibt der Agent selbst (windows/tests/test_devices.py). Ihr Name sagt, was sie sind. */
class ProtocolTest {
    private val files = File(System.getProperty("nova.protokoll")).listFiles { file -> file.extension == "json" }.orEmpty().associateBy { it.nameWithoutExtension }

    private fun example(name: String): String = files.getValue(name).readText()

    private fun json(text: String): JsonObject = Json.parseToJsonElement(text).jsonObject

    @Test fun every_example_can_be_read() {
        assertTrue("Keine Beispiele gefunden", files.size > 8) // Sonst waere ein leerer Ordner ein bestandener Test.
        for (name in files.keys) read(example(name))
        for (name in listOf("hello", "hello-late", "devices", "sound", "mute", "muted", "alive", "plan")) assertFalse(name, read(example(name)) is Unknown)
    }

    @Test fun hello_brings_everything_the_core_needs() {
        val hello = read(example("hello")) as Hello
        assertEquals(listOf(2, "core", "off", "voice", null, false), listOf(hello.api, hello.you.role, hello.phase, hello.mode, hello.devices.holder, hello.muted))
        assertEquals("Fold7", hello.devices.nameOf(hello.you.device))
        val late = read(example("hello-late")) as Hello
        assertEquals(listOf("speaking", "pc", "Laptop"), listOf(late.phase, late.devices.holder, late.devices.nameOf(late.devices.holder)))
    }

    @Test fun small_messages() {
        assertEquals(SoundTo(true), read(example("sound")))
        assertEquals(Mute(true), read(example("mute")))
        assertEquals(Muted(true), read(example("muted")))
        assertEquals(Alive, read(example("alive")))
        assertEquals(null, (read(example("devices")) as Devices).holder)
        assertEquals(Phase("loading", "Modelle werden geladen."), read("""{"type":"phase","phase":"loading","detail":"Modelle werden geladen."}"""))
        assertEquals(Mode("vision"), read("""{"type":"mode","mode":"vision"}"""))
        assertEquals(Mode("screen"), read(example("mode"))) // Wer ihn gewaehlt hat, braucht nur die Seite.
        assertEquals(Duck(false), read("""{"type":"duck","on":false}"""))
        assertEquals(Flush(7), read("""{"type":"flush","id":7}"""))
        assertEquals(Replaced, read("""{"type":"replaced"}"""))
        assertEquals(Quit, read("""{"type":"quit"}"""))
    }

    @Test fun a_talk_in_progress() {
        val late = read(example("hello-late")) as Hello
        assertEquals(2L, late.open)
        assertEquals(3, late.turns.size)
        assertEquals(UserText(3, "Wie"), read("""{"type":"user_partial","turn":3,"text":"Wie"}"""))
        assertEquals(UserText(3, "Wie wird es?", done = true), read("""{"type":"user_final","turn":3,"text":"Wie wird es?","frame":12,"typed":false}"""))
        assertEquals(UserDrop, read("""{"type":"user_drop","turn":3}"""))
        assertEquals(AgentBegin(7), read("""{"type":"agent_begin","turn":3,"id":7}"""))
        assertEquals(AgentText(7, "Gut."), read("""{"type":"agent_text","id":7,"text":"Gut."}"""))
        assertEquals(AgentAudio(7, 0, 4, 0, 24000), read("""{"type":"agent_audio","id":7,"from":0,"to":4,"start":0,"samples":24000}"""))
        assertEquals(Cleared, read("""{"type":"cleared"}"""))
    }

    /** Verglichen wird mit dem, was in den Beispielen steht. Welche Termine das sind, entscheidet der Agent. */
    @Test fun nothing_of_the_plan_gets_lost() {
        val plan = read(example("plan")) as Plan
        assertTrue(plan.calls.isNotEmpty())
        assertEquals(json(example("plan")) - "type", Json { encodeDefaults = true }.encodeToJsonElement(Plan.serializer(), plan))
        assertEquals(Unknown("plan"), read("""{"type":"plan","rev":13,"calls":[{"id":"x"}]}""")) // Ein kaputter loescht keinen guten.
    }

    /** Beide Beispiele gehoeren zusammen: Um 15 Uhr hat sich hier der Zahnarzt gemeldet. */
    @Test fun what_the_alarms_say_looks_like_the_examples() {
        val problems = json(example("armed")).getValue("problems").jsonArray.map { it.jsonPrimitive.content }
        val desk = Desk(read(example("plan")) as Plan)
        val heard = desk.step(desk, desk.plan.calls.first().at, Place(), null).desk
        assertEquals(json(example("armed")), json(Say.armed(heard, problems)))
        assertEquals(JsonObject(emptyMap()), json(Say.armed(Desk(), emptyList()))["heard"]) // Auch leer steht es immer da.
        for (name in listOf("bell-done", "bell-later")) {
            val reaction = Wire.decodeFromString(Reaction.serializer(), example(name))
            assertEquals(json(example(name)), json(Say.bell(reaction.copy(from = 1, until = 2)))) // Die beiden gehen nur das Handy etwas an.
        }
    }

    @Test fun nothing_from_outside_throws() {
        for (text in listOf("", "null", "[]", "{", "{}", """{"type":7}""", """{"type":"sound"}""", """{"type":"flush","id":"x"}""", """{"type":"hello"}""")) assertTrue(text, read(text) is Unknown)
        assertEquals(Unknown("tokens"), read("""{"type":"tokens","rate":3}"""))
        assertEquals(SoundTo(true), read("""{"type":"sound","on":true,"neu":{"a":1}}"""))
    }

    @Test fun what_the_app_says_looks_like_the_examples() {
        assertEquals(json(example("start")), json(Say.start()))
        assertEquals(json(example("alive")), json(Say.alive()))
        assertEquals(json(example("mic")), json(Say.mic(on = true, fresh = true)))
        assertEquals(json(example("mic-still")), json(Say.mic(on = false, still = true)))
        assertEquals(json(example("mute")), json(Say.mute(true)))
        assertEquals(json(example("played")), json(Say.played(3, 7200, 0.08124)))
        assertEquals(json("""{"type":"mic","on":false}"""), json(Say.mic(on = false)))
        assertEquals(json("""{"type":"flushed","id":7,"samples":51234}"""), json(Say.flushed(7, 51234)))
        assertEquals(json("""{"type":"mode","mode":"mcp"}"""), json(Say.mode("mcp")))
        assertEquals(json("""{"type":"stop"}"""), json(Say.stop()))
        assertEquals(json("""{"type":"interrupt"}"""), json(Say.interrupt()))
    }

    @Test fun sound_has_a_head_of_eight_bytes() {
        assertArrayEquals(byteArrayOf(1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0xff.toByte(), 0x7f, 0, 0x80.toByte()), Frame.microphone(shortArrayOf(1, 32767, -32768)))
        val voice = Frame.read(byteArrayOf(1, 1, 0, 0, 0x04, 0x03, 0x02, 0x81.toByte(), 0x34, 0x12, 0xfe.toByte(), 0xff.toByte()))!!
        assertEquals(1, voice.lane)
        assertEquals(0x81020304L, voice.number)
        assertArrayEquals(shortArrayOf(0x1234, -2), voice.samples)
        for (bad in listOf(byteArrayOf(), byteArrayOf(1, 0, 0), ByteArray(8), byteArrayOf(2, 0, 0, 0, 1, 0, 0, 0, 5, 5), byteArrayOf(1, 7, 0, 0, 1, 0, 0, 0, 5, 5))) assertNull(Frame.read(bad))
        assertEquals(1, Frame.read(byteArrayOf(1, 0, 0, 0, 1, 0, 0, 0, 5, 5, 5))!!.samples.size) // Ein halber Wert am Ende faellt weg.
    }
}
