package io.local.glassesbridge

import java.io.File
import java.nio.ByteBuffer
import kotlin.io.path.createTempDirectory
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LogicTest {
    @Test fun photoFrameMatchesTheProtocol() {
        val f = Protocol.photoFrame(byteArrayOf(9, 8, 7), 1234L)
        assertEquals(13, f.size)
        assertEquals(3.toByte(), f[0])
        assertEquals(1234L, ByteBuffer.wrap(f, 2, 8).long)
        assertEquals(9.toByte(), f[10])
    }

    @Test fun envelope() {
        val m = JSONObject(Protocol.envelope("cmd", JSONObject().put("name", "wake"), "i", 5))
        assertEquals(1, m.getInt("v"))
        assertEquals("wake", m.getJSONObject("payload").getString("name"))
    }

    @Test fun addresses() {
        assertEquals("wss://box.ts.net:8796/control", Protocol.controlUrl(" box.ts.net "))
        assertEquals("wss://box.ts.net:9/control", Protocol.controlUrl("https://box.ts.net:9/x"))
        assertEquals("ws://10.0.2.2:8797/control", Protocol.controlUrl("ws://10.0.2.2:8797"))
        assertNull(Protocol.controlUrl(""))
        assertNull(Protocol.controlUrl("a b"))
    }

    @Test fun commandsAreWholeUtterancesOnly() {
        assertEquals(Command.PHOTO, commandFor("Take a picture."))
        assertEquals(Command.DONE, commandFor("I'm done"))
        assertNull(commandFor("this photo frame is done in oak"))
    }

    @Test fun logGroupsPhotosAndWordsByItem() {
        var now = 0L
        val log = CaptureLog(File(createTempDirectory().toFile(), "s"), 0)
        log.addPhoto(byteArrayOf(1), now)
        log.addWords("Sony lens, like new", 65_000)
        log.nextItem()
        log.nextItem() // nothing in item 2 yet, so it stays item 2
        log.addPhoto(byteArrayOf(2), 70_000)
        log.addPhoto(byteArrayOf(3), 71_000)
        assertEquals(listOf("item01_photo01.jpg", "item02_photo01.jpg", "item02_photo02.jpg"), log.photos.map { it.name })
        assertTrue(log.transcript().contains("[1:05] said: Sony lens, like new"))
        assertTrue(log.undoPhoto())
        assertEquals(2, log.photos.size)
        assertTrue(File(log.dir, "session.json").readText().contains("Sony lens"))
        now++
    }
}
