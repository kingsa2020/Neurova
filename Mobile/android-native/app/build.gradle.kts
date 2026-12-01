import java.util.Properties
plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

android {
    namespace = "top.neurova.mobile"
    compileSdk = 35

    defaultConfig {
        applicationId = "top.neurova.mobile"
        minSdk = 26
        targetSdk = 35
        versionCode = 2
        versionName = "1.0.0"
    }

    // MOB-F（审计 P2-25）：release 签名凭据走 local.properties / 环境变量，
    // 机密不进 git（signing/*.p12 已被 .gitignore 覆盖，密码只在密码管理器）。
    // 缺省未配置时 release 构建明确失败（诚实失败面），不用 debug 签名冒充发布。
    signingConfigs {
        create("release") {
            val props = Properties().apply {
                val local = rootProject.file("local.properties")
                if (local.exists()) local.inputStream().use { load(it) }
            }
            storeFile = props.getProperty("NEUROVA_STORE_FILE")?.let { rootProject.file(it) }
                ?: System.getenv("NEUROVA_STORE_FILE")?.let { rootProject.file(it) }
            storePassword = props.getProperty("NEUROVA_STORE_PASSWORD")
                ?: System.getenv("NEUROVA_STORE_PASSWORD")
            keyAlias = props.getProperty("NEUROVA_KEY_ALIAS")
                ?: System.getenv("NEUROVA_KEY_ALIAS")
            keyPassword = props.getProperty("NEUROVA_KEY_PASSWORD")
                ?: System.getenv("NEUROVA_KEY_PASSWORD")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.getByName("release")
            // MOB-F：未配置签名凭据时发布构建直接失败（不用 debug 签名发发布）
            gradle.taskGraph.whenReady {
                if (gradle.taskGraph.hasTask("assembleRelease") &&
                    signingConfigs.getByName("release").storeFile == null
                ) {
                    throw GradleException(
                        "release 签名未配置：local.properties 的 NEUROVA_STORE_FILE/NEUROVA_STORE_PASSWORD/" +
                        "NEUROVA_KEY_ALIAS/NEUROVA_KEY_PASSWORD 或同名环境变量",
                    )
                }
            }
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.material.icons.extended)
    implementation(libs.androidx.compose.material3.windowsizeclass)
    implementation(libs.androidx.compose.material3.adaptive.navigation.suite)
    implementation(libs.androidx.navigation.compose)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.security.crypto)
    implementation(libs.androidx.datastore.preferences)
    implementation(libs.androidx.camera.core)
    implementation(libs.androidx.camera.camera2)
    implementation(libs.androidx.camera.lifecycle)
    implementation(libs.androidx.camera.view)
    implementation(libs.mlkit.barcode)
    implementation(libs.firebase.messaging)
    implementation(libs.okhttp)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.kotlinx.coroutines.android)

    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.mockwebserver)
}
