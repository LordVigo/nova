import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.serialization)
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions {
        jvmTarget = JvmTarget.JVM_17
        // Haelt fern, was es erst ab Java 18 gibt. Android 14 kennt es nicht, und auf einem neuen Handy fiele es nie auf.
        freeCompilerArgs.add("-Xjdk-release=17")
    }
}

dependencies {
    api(libs.serialization.json)
    testImplementation(libs.junit)
}

/** Reicht weiter, was die Tests lesen: die Beispielnachrichten, die Tonrechnung der Seite und den Quelltext der App.
    Als Eingabe angemeldet, damit eine Aenderung dort die Tests neu laufen laesst. */
abstract class Sources : CommandLineArgumentProvider {
    @get:InputDirectory
    @get:PathSensitive(PathSensitivity.RELATIVE)
    abstract val protocol: DirectoryProperty

    @get:InputFile
    @get:PathSensitive(PathSensitivity.RELATIVE)
    abstract val worklets: RegularFileProperty

    @get:InputDirectory
    @get:PathSensitive(PathSensitivity.RELATIVE)
    abstract val app: DirectoryProperty

    override fun asArguments(): Iterable<String> =
        listOf("protokoll" to protocol, "worklets" to worklets, "app" to app).map { (name, place) -> "-Dnova.$name=${place.get().asFile.absolutePath}" }
}

tasks.test {
    useJUnit()
    jvmArgumentProviders.add(
        objects.newInstance<Sources>().apply {
            protocol = layout.settingsDirectory.dir("../schnittstelle/beispiele")
            worklets = layout.settingsDirectory.file("../windows/web/js/worklets.js")
            app = layout.settingsDirectory.dir("app/src")
        },
    )
    testLogging { events("failed"); exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}
