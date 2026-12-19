package top.neurova.mobile

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/** A-07：四个零引用 Kotlin 死符号必须退役，不得回流。 */
class AndroidDeadSymbolsContractTest {

    @Test
    fun deadSymbolsRemoved() {
        var dir = File(System.getProperty("user.dir") ?: ".").absoluteFile
        while (dir.parentFile != null && !File(dir, "Mobile/android-native/app/src/main/java").exists()) {
            dir = dir.parentFile!!
        }
        val root = File(dir, "Mobile/android-native/app/src/main/java")
        val forbidden = listOf(
            "data class TokenPair",
            "data class PairingResolved",
            "data class PairingRefreshed",
            "fun GlassSurface(",
        )
        val offenders = root.walkTopDown()
            .filter { it.isFile && it.extension == "kt" }
            .flatMap { file ->
                val text = file.readText()
                forbidden.filter { text.contains(it) }.map { "${file.name}:$it" }
            }
            .toList()
        assertTrue("A-07 零引用死符号必须退役：$offenders", offenders.isEmpty())
    }
}
