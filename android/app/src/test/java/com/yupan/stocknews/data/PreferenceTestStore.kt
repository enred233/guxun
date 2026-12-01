package com.yupan.stocknews.data

import androidx.datastore.core.DataMigration
import androidx.datastore.core.DataStore
import androidx.datastore.core.okio.OkioStorage
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.PreferencesSerializer
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import okio.FileSystem
import okio.Path.Companion.toOkioPath

internal suspend fun withPreferenceStore(
    file: File,
    migrations: List<DataMigration<Preferences>> = emptyList(),
    test: suspend (DataStore<Preferences>) -> Unit,
) {
    val job = Job()
    // JVM atomic moves work on Windows and exercise real DataStore transactions and serialization.
    val storage = OkioStorage(FileSystem.SYSTEM, PreferencesSerializer) { file.toOkioPath() }
    val preferences = PreferenceDataStoreFactory.create(
        storage, migrations = migrations, scope = CoroutineScope(Dispatchers.IO + job),
    )
    try {
        test(preferences)
    } finally {
        job.cancelAndJoin()
    }
}
