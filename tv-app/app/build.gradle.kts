plugins {
    id("com.android.application")
}

android {
    namespace = "com.karaoke.tv"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.karaoke.tv"
        minSdk = 24
        targetSdk = 37
        versionCode = 1
        versionName = "1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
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
