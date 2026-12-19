package top.neurova.mobile.core.store

import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * NEW-MOB-6：CredentialStore 的 serverId+origin 作用域方法必须是抽象契约。
 *
 * 原接口给 scoped 方法提供了回退到无参方法的默认实现——Kotlin 会把默认体编进
 * `CredentialStore$DefaultImpls`，任何新实现只要漏覆写就会静默绕过 serverId/
 * origin 校验。scoped 方法改抽象后 DefaultImpls 不再持有这些方法，实现方必须
 * 在编译期显式提供隔离语义；本测试反射钉住这一点，防止默认降级被加回来。
 */
class CredentialContractTest {

    @Test
    fun scopedMethodsHaveNoDefaultImplementation() {
        val scopedNames = setOf(
            "accessToken",
            "refreshToken",
            "deviceSecret",
            "pairedIdentity",
            "pairedWsUrl",
            "saveTokens",
            "savePairedIdentity",
            "savePairedWsUrl",
            "clearAuth",
            "bindServer",
            "clearServerBinding",
            "clearServer",
        )
        val defaultImpls = runCatching {
            Class.forName("top.neurova.mobile.core.store.CredentialStore\$DefaultImpls")
        }.getOrNull()
        val defaults = defaultImpls?.declaredMethods
            ?.map { it.name }
            ?.filter { it in scopedNames }
            ?.distinct()
            .orEmpty()
        assertTrue(
            "CredentialStore 的 scoped 方法仍带默认实现，可能绕过 serverId+origin 校验：$defaults",
            defaults.isEmpty(),
        )
    }
}
