plugins {
  alias(libs.plugins.android.application)
  alias(libs.plugins.compose.compiler)
}

android {
  namespace = "com.mikebever.glassesbridge"
  compileSdk = 37

  buildFeatures {
    buildConfig = true
    compose = true
  }

  defaultConfig {
    applicationId = "com.mikebever.glassesbridge"
    minSdk = 29
    // Same as Meta's CameraAccess sample for DAT 1.2.0: compile against 37, target 36.
    targetSdk = 36
    versionCode = 1
    versionName = "1.0.0"

    // Developer Mode: attestation is off, so both values are 0 (Meta's AGENTS.md).
    manifestPlaceholders["mwdat_application_id"] = "0"
    manifestPlaceholders["mwdat_client_token"] = "0"
  }

  buildTypes {
    release {
      isMinifyEnabled = false
    }
  }

  compileOptions {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
  }

  packaging { resources { excludes += "/META-INF/{AL2.0,LGPL2.1}" } }

  testOptions { unitTests.isReturnDefaultValues = true }

  lint {
    abortOnError = true
    checkReleaseBuilds = false
    warningsAsErrors = false
    textReport = true
    textOutput = file("stdout")
    disable += setOf("GradleDependency", "NewerVersionAvailable", "AndroidGradlePluginVersion", "OldTargetApi")
  }
}

dependencies {
  implementation(libs.androidx.activity.compose)
  implementation(platform(libs.androidx.compose.bom))
  implementation(libs.androidx.material3)
  implementation(libs.androidx.material.icons.extended)
  implementation(libs.androidx.lifecycle.runtime.compose)
  implementation(libs.androidx.lifecycle.service)
  implementation(libs.mwdat.core)
  implementation(libs.mwdat.camera)
  implementation(libs.mwdat.inputs)
  implementation(libs.mwdat.speech)
  implementation(libs.okhttp)

  testImplementation(libs.junit)
  testImplementation(libs.org.json)
}
