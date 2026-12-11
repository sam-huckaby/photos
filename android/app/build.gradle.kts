plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}
android {
    namespace = "family.huckaby.photos"
    compileSdk = 35
    defaultConfig {
        applicationId = "family.huckaby.photos"
        minSdk = 28
        targetSdk = 35
        versionCode = providers.gradleProperty("photosVersionCode").getOrElse("1").toInt()
        versionName = providers.gradleProperty("photosVersionName").getOrElse("0.1.0")
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }
    buildFeatures { compose = true; buildConfig = true }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    kotlinOptions { jvmTarget = "17" }
    val releaseStore = providers.environmentVariable("PHOTOS_KEYSTORE").orNull
    if (releaseStore != null) {
        signingConfigs {
            create("privateRelease") {
                storeFile = file(releaseStore)
                storePassword = providers.environmentVariable("PHOTOS_STORE_PASSWORD").get()
                keyAlias = providers.environmentVariable("PHOTOS_KEY_ALIAS").get()
                keyPassword = providers.environmentVariable("PHOTOS_KEY_PASSWORD").get()
            }
        }
        buildTypes.getByName("release").signingConfig = signingConfigs.getByName("privateRelease")
    }
}
dependencies {
    implementation(platform("androidx.compose:compose-bom:2024.12.01"))
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.work:work-runtime-ktx:2.10.0")
    implementation("androidx.core:core-ktx:1.15.0")
    testImplementation("junit:junit:4.13.2")
}
