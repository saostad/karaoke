plugins {
    id("com.android.application")
}

// Release builds (CI): the version comes from -PversionName / -PversionCode, and the APK is
// signed with the release key in $KARAOKE_KEYSTORE so each release installs over the last.
val releaseKeystore: String? = System.getenv("KARAOKE_KEYSTORE")

android {
    namespace = "com.karaoke.tv"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.karaoke.tv"
        minSdk = 24
        targetSdk = 37
        versionCode = (project.findProperty("versionCode") as String?)?.toInt() ?: 1
        versionName = (project.findProperty("versionName") as String?) ?: "0.1.0-dev"
    }

    signingConfigs {
        if (releaseKeystore != null) {
            create("release") {
                storeFile = file(releaseKeystore)
                storePassword = System.getenv("KARAOKE_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("KARAOKE_KEY_ALIAS")
                keyPassword = System.getenv("KARAOKE_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (releaseKeystore != null) signingConfig = signingConfigs.getByName("release")
        }
    }
    lint {
        // Single-language app whose UI text is built in code.
        disable += "SetTextI18n"
        warningsAsErrors = false
        abortOnError = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
