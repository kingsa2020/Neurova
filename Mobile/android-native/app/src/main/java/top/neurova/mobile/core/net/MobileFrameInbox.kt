package top.neurova.mobile.core.net

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive

/**
 * 有界持久帧队列：OkHttp 读线程只入内存；单写者协程负责序列化与写盘。
 * ack/clear 等待对应快照落盘后才返回，消费者因此不会把游标推进到未持久化的帧之前。
 */
class MobileFrameInbox(
    private val capacity: Int = 128,
    private val load: () -> String = { "" },
    private val save: (String) -> Unit = {},
    writerScope: CoroutineScope? = null,
) {
    private data class PersistRequest(
        var snapshot: List<String>,
        val completions: MutableList<CompletableDeferred<Unit>>,
    )

    private val frames = ArrayDeque<String>()
    private val lock = Any()
    private val persistSignal = Channel<Unit>(1)
    private val ownsScope = writerScope == null
    private val scope = writerScope ?: CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var pendingPersist: PersistRequest? = null
    private var activePersist: PersistRequest? = null
    private var closed = false
    private val writerJob = scope.launch(Dispatchers.IO) {
        while (true) {
            persistSignal.receive()
            val request = synchronized(lock) {
                activePersist = pendingPersist
                pendingPersist = null
                activePersist
            }
            if (request != null) {
                val encoded = JsonArray(request.snapshot.map { JsonPrimitive(it) }).toString()
                runCatching { save(encoded) }
                synchronized(lock) {
                    request.completions.forEach { it.complete(Unit) }
                    activePersist = null
                }
            }
            val finished = synchronized(lock) { closed && pendingPersist == null }
            if (finished) return@launch
        }
    }

    init {
        runCatching {
            (Json.parseToJsonElement(load()) as? JsonArray)
                ?.mapNotNull { it as? JsonPrimitive }
                ?.map { it.content }
                ?.takeLast(capacity)
                ?.let { frames.addAll(it) }
        }
    }

    fun enqueue(raw: String): Boolean = synchronized(lock) {
        if (closed || frames.size >= capacity) return@synchronized false
        frames.addLast(raw)
        requestPersistLocked(frames.toList())
        persistSignal.trySend(Unit)
        true
    }

    fun peek(): String? = synchronized(lock) { frames.firstOrNull() }

    suspend fun ack() {
        val done = synchronized(lock) {
            if (closed) return
            if (frames.removeFirstOrNull() == null) return
            requestPersistLocked(frames.toList())
        }
        persistSignal.trySend(Unit)
        done.await()
    }

    suspend fun clear() {
        val done = synchronized(lock) {
            if (closed) return
            frames.clear()
            requestPersistLocked(emptyList())
        }
        persistSignal.trySend(Unit)
        done.await()
    }

    /** 等待当前与已排队快照全部写完；测试和关停路径使用。 */
    suspend fun flush() {
        while (true) {
            val waits = synchronized(lock) {
                listOfNotNull(
                    activePersist?.completions?.lastOrNull(),
                    pendingPersist?.completions?.lastOrNull(),
                )
            }
            if (waits.isEmpty()) return
            waits.forEach { it.await() }
        }
    }

    suspend fun close() {
        synchronized(lock) { closed = true }
        persistSignal.trySend(Unit)
        writerJob.join()
        if (ownsScope) scope.cancel()
    }

    private fun requestPersistLocked(snapshot: List<String>): CompletableDeferred<Unit> {
        val done = CompletableDeferred<Unit>()
        val request = pendingPersist
        if (request == null) {
            pendingPersist = PersistRequest(snapshot, mutableListOf(done))
        } else {
            // 新快照包含此前所有变更；旧请求无需再写，但必须等新快照落盘后才放行。
            request.snapshot = snapshot
            request.completions.add(done)
        }
        return done
    }
}
