// Alle Plugins einmal hier. Laedt ein Modul das Kotlin-Plugin selbst noch einmal, bricht Kotlin 2.5 ab.
plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.kotlin.jvm) apply false
    alias(libs.plugins.compose.compiler) apply false
    alias(libs.plugins.kotlin.serialization) apply false
}
