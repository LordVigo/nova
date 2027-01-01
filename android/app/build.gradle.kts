import com.android.build.api.artifact.SingleArtifact
import java.nio.charset.Charset
import java.util.Properties
import java.util.zip.ZipFile

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.compose.compiler)
}

val novaVersion = providers.gradleProperty("nova.version").get()

// Der Schluessel liegt ausserhalb des Projekts. Fehlt er, entsteht der Alltags-Bau ohne Unterschrift.
val signing = providers.fileContents(
    layout.projectDirectory.file(providers.environmentVariable("USERPROFILE").map { "$it/schluessel/nova.properties" }),
).asText.orNull?.let { text -> Properties().apply { load(text.reader()) } }

android {
    namespace = "de.codepopper.nova"
    compileSdk { version = release(37) { minorApiLevel = 2 } }

    defaultConfig {
        applicationId = "de.codepopper.nova"
        minSdk = 34
        targetSdk = 36
        versionName = novaVersion
        // Muss mit jeder Fassung steigen, sonst verweigert Android das Update. Die Vorabversionen zaehlten in Zehntausendern, bis 10100.
        versionCode = novaVersion.split(".").map { it.toInt() }.let { (major, minor, patch) -> major * 1_000_000 + minor * 1_000 + patch }
    }
    signing?.let { key ->
        signingConfigs.create("nova") {
            storeFile = file(key.getProperty("storeFile"))
            keyAlias = key.getProperty("keyAlias")
            storePassword = key.getProperty("storePassword")
            keyPassword = key.getProperty("storePassword") // Bei PKCS12 ist es immer dasselbe.
            enableV2Signing = true
            enableV3Signing = true // Nur damit laesst sich der Schluessel spaeter einmal wechseln.
        }
    }
    buildTypes {
        debug {
            applicationIdSuffix = ".dev"
            versionNameSuffix = "-dev"
        }
        release {
            // Geprueft wird mit .dev. Mit R8 liefe beim Nutzer anderer Code, und Abstuerze waeren nicht mehr lesbar.
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("nova")
            vcsInfo { include = false }
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        compose = true
        aidl = true
    }
    androidResources { localeFilters += "de" }
    dependenciesInfo { includeInApk = false }
    packaging { resources { excludes += "/META-INF/{AL2.0,LGPL2.1}" } }
    lint {
        lintConfig = file("lint.xml")
        textReport = true
    }
}

androidComponents {
    onVariants(selector().withBuildType("release")) { variant ->
        tasks.register<Dist>("dist") {
            apks = variant.artifacts.get(SingleArtifact.APK)
            signed = signing != null
            target = layout.settingsDirectory.file("dist/nova-$novaVersion.apk")
        }
    }
}

dependencies {
    implementation(project(":core"))
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.material3)
    implementation(libs.activity.compose)
    implementation(libs.androidx.core)
    implementation(libs.webkit)
    implementation(libs.okhttp)
    implementation(libs.coroutines.android)
    implementation(libs.code.scanner)
}

/** Legt den Alltags-Bau nach dist/, aber nur unterschrieben und ohne Pruefhilfen. Benutzt nichts aus dem Skript, sonst kann Gradle die Klasse nicht anlegen. */
abstract class Dist : DefaultTask() {
    @get:InputDirectory
    @get:PathSensitive(PathSensitivity.RELATIVE)
    abstract val apks: DirectoryProperty

    @get:Input
    abstract val signed: Property<Boolean>

    @get:OutputFile
    abstract val target: RegularFileProperty

    @TaskAction
    fun copy() {
        check(signed.get()) { "Kein Schluessel: nova.properties fehlt. Ohne Unterschrift laesst sich die App nicht installieren." }
        val apk = apks.get().asFile.listFiles().orEmpty().single { it.extension == "apk" }
        val parts = ZipFile(apk).use { zip ->
            zip.entries().toList().filter { it.name == "AndroidManifest.xml" || it.name.endsWith(".dex") }
                .map { String(zip.getInputStream(it).readBytes(), Charsets.ISO_8859_1) }
        }
        // Im fertigen Manifest steht Text als UTF-16, im Code als UTF-8.
        fun has(text: String, set: Charset) = parts.any { String(text.toByteArray(set), Charsets.ISO_8859_1) in it }
        // Gegenprobe: Faende die Suche nicht einmal MainActivity, waere ihr „sauber“ nichts wert.
        check(has("de.codepopper.nova.MainActivity", Charsets.UTF_16LE) && has("de/codepopper/nova/MainActivity", Charsets.UTF_8)) {
            "Die Suche im APK greift nicht."
        }
        // Den Ersatz fuer Finger und PIN faende sie auch, wenn er einmal in ein anderes Paket geraet.
        val traces = listOf("de.codepopper.nova.debug", "de/codepopper/nova/debug", "UnlockHook")
            .filter { has(it, Charsets.UTF_16LE) || has(it, Charsets.UTF_8) }
        check(traces.isEmpty()) { "Im Alltags-Bau stecken Pruefhilfen." }
        apk.copyTo(target.get().asFile, overwrite = true)
    }
}
