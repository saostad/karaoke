plugins {
    id("com.android.application")
}

// Release builds (CI): the version comes from -PversionName / -PversionCode, and the APK is
// signed with the release key in $KARAOKE_KEYSTORE so each release installs over the last.
val releaseKeystore: String? = System.getenv("KARAOKE_KEYSTORE")

android {
    namespace = "com.karaoke.tv"
    compileSdk = 37

    // The phone can open its player without downloading any HTML, JS or CSS.
    sourceSets.getByName("main").assets.srcDir("../../karaoke/static")

    defaultConfig {
        applicationId = "com.karaoke.tv"
        minSdk = 24
        targetSdk = 37
        versionCode = (project.findProperty("versionCode") as String?)?.toInt() ?: 1
        versionName = (project.findProperty("versionName") as String?) ?: "0.1.0-dev"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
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
        // A build made here installs next to the real app (and its songs and settings), not over it.
        debug {
            applicationIdSuffix = ".debug"
        }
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

// Android Auto (car/): the songs kept on the phone, played with Media3 (checked 2026-12-11:
// 1.11.1 is the latest stable). Tests run on the computer: `./gradlew testReleaseUnitTest`.
dependencies {
    implementation("androidx.media3:media3-exoplayer:1.11.1")
    implementation("androidx.media3:media3-session:1.11.1")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20260814") // Android's own org.json is only stubs there
    // On a phone or emulator: `./gradlew connectedDebugAndroidTest` (the car's player as Android Auto uses it).
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
}
