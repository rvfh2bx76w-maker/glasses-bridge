package com.mikebever.glassesbridge.wake

import com.mikebever.glassesbridge.core.WakeFeatures
import com.mikebever.glassesbridge.core.WakeNets
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.tensorflow.lite.Interpreter

/** The wake-word networks on the phone's CPU, from the .tflite files EVO-X1 serves. */
class TfliteNets(melFile: File, embeddingFile: File, phraseFile: File) : WakeNets {
  private val opts = Interpreter.Options().setNumThreads(1)
  private val mel = Interpreter(melFile, opts)
  private val emb = Interpreter(embeddingFile, opts)
  private val phrase = Interpreter(phraseFile, opts)

  private val melIn = floats(WakeFeatures.CHUNK + WakeFeatures.CONTEXT)
  private val melOut: ByteBuffer
  private val melFrames: Int
  private val embIn = floats(WakeFeatures.MEL_WINDOW * WakeFeatures.MEL_BINS)
  private val embOut = floats(WakeFeatures.EMBEDDING)
  private val phraseIn = floats(WakeFeatures.EMB_WINDOW * WakeFeatures.EMBEDDING)
  private val phraseOut = floats(1)

  init {
    mel.resizeInput(0, intArrayOf(1, WakeFeatures.CHUNK + WakeFeatures.CONTEXT))
    mel.allocateTensors()
    val n = mel.getOutputTensor(0).numElements()
    melFrames = n / WakeFeatures.MEL_BINS
    melOut = floats(n)
    emb.resizeInput(0, intArrayOf(1, WakeFeatures.MEL_WINDOW, WakeFeatures.MEL_BINS, 1))
    emb.allocateTensors()
    phrase.allocateTensors()
  }

  override fun mel(samples: FloatArray): Array<FloatArray> {
    melIn.rewind()
    melIn.asFloatBuffer().put(samples)
    melOut.rewind()
    mel.run(melIn, melOut)
    val f = melOut.rewind().let { melOut.asFloatBuffer() }
    return Array(melFrames) { FloatArray(WakeFeatures.MEL_BINS) { f.get() } }
  }

  override fun embed(window: Array<FloatArray>): FloatArray {
    embIn.rewind()
    val fb = embIn.asFloatBuffer()
    for (row in window) fb.put(row)
    embOut.rewind()
    emb.run(embIn, embOut)
    val out = FloatArray(WakeFeatures.EMBEDDING)
    embOut.rewind()
    embOut.asFloatBuffer().get(out)
    return out
  }

  override fun score(embeddings: Array<FloatArray>): Float {
    phraseIn.rewind()
    val fb = phraseIn.asFloatBuffer()
    for (row in embeddings) fb.put(row)
    phraseOut.rewind()
    phrase.run(phraseIn, phraseOut)
    phraseOut.rewind()
    return phraseOut.asFloatBuffer().get(0)
  }

  override fun close() {
    mel.close()
    emb.close()
    phrase.close()
  }

  private fun floats(n: Int): ByteBuffer = ByteBuffer.allocateDirect(n * 4).order(ByteOrder.nativeOrder())
}
