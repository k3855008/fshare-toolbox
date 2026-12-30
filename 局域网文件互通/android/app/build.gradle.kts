import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// 正式签名：证书和口令在 android/keystore.properties，换机器只需改这个文件
val keystoreProps = Properties().apply {
    val f = rootProject.file("keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "com.fshare.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.fshare.app"
        minSdk = 24
        targetSdk = 34
        versionCode = 33
        versionName = "2.31"
    }

    signingConfigs {
        create("release") {
            if (keystoreProps.getProperty("storeFile") != null) {
                storeFile = rootProject.file(keystoreProps.getProperty("storeFile"))
                storePassword = keystoreProps.getProperty("storePassword")
                keyAlias = keystoreProps.getProperty("keyAlias")
                keyPassword = keystoreProps.getProperty("keyPassword")
                // v1/v2/v3 全开，老机型和小米/华为的安全校验都更认
                enableV1Signing = true
                enableV2Signing = true
                enableV3Signing = true
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = if (keystoreProps.getProperty("storeFile") != null) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
        }
        debug {
            // 调试包也用正式证书，避免同一台手机上两个不同签名的同包名冲突
            if (keystoreProps.getProperty("storeFile") != null) {
                signingConfig = signingConfigs.getByName("release")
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
        // 自动更新要读 BuildConfig.VERSION_CODE
        buildConfig = true
    }
}

dependencies {
    // 只用 RecyclerView，界面其余全部是系统控件 + 自绘 drawable
    implementation("androidx.recyclerview:recyclerview:1.3.2")
}



