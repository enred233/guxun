package com.yupan.stocknews.data

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import com.yupan.stocknews.BuildConfig
import java.io.IOException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.time.TimeSource
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import retrofit2.HttpException
import retrofit2.Retrofit

enum class ServerChannel(val label: String) {
    TAILSCALE("Tailscale"), LAN("局域网"), TUNNEL("公网隧道"),
}

data class ActiveServerConnection(val address: String, val channel: ServerChannel, val latencyMs: Long)

data class ServerCredential(val base: HttpUrl, internal val token: String) {
    override fun toString() = "ServerCredential(base=$base)"
}

internal fun replacementCredential(base: HttpUrl?, replacement: String): ServerCredential? {
    val token = replacement.trim()
    if (token.isEmpty()) return null
    return ServerCredential(base ?: throw DataUnavailableException("请输入与访问令牌绑定的服务器地址。"), token)
}

internal val AppSettings.pinnedBase: HttpUrl?
    get() = normalizedServerBase(manualServerUrl)

@Serializable
internal data class ServerDiagnostics(
    val address: String,
    val latencyMs: Long,
    val lastSuccessAt: String,
    val scorer: String? = null,
    val lastIngestAt: String? = null,
    val generation: Long = 0,
)

internal data class ServerConnectionState(
    val connection: ActiveServerConnection? = null,
    val needsLanPermission: Boolean = false,
    val httpStatus: Int? = null,
    val healthRejection: Int? = null,
    val tokenlessRejection: Int? = null,
    val demoSelected: Boolean = false,
    val unavailable: Boolean = false,
) {
    val unauthorized get() = httpStatus == 401 || httpStatus == 403
}

internal class ServerConnections(
    private val store: StockStore,
    client: OkHttpClient,
    private val hasLanPermission: () -> Boolean,
) {
    private val probeClient = client.newBuilder().callTimeout(3, TimeUnit.SECONDS).build()

    suspend fun ensureConnection(probeWhileDemo: Boolean): ServerConnectionState = connectionLock.withLock {
        val (settings, cachedAddresses, prefersDemo) = store.connectionOptions()
        if (!probeWhileDemo && prefersDemo) return@withLock ServerConnectionState(demoSelected = true)

        val pinned = settings.pinnedBase
        val last = normalizedServerBase(settings.serverUrl)
        val hasLanAccess = hasLanPermission()
        var needsLanPermission = false
        val failedStatus = AtomicInteger()
        val rejectedHealth = AtomicInteger()
        val rejectedWithoutToken = AtomicInteger()
        fun rememberFailure(code: Int) {
            // Parallel candidate probes may fail differently. Prefer actionable authentication failures.
            if (code == 401 || code == 403) failedStatus.set(code)
            else if (code in 500..599) failedStatus.compareAndSet(0, code)
        }

        fun rememberHealthFailure(code: Int) {
            if (code == 401 || code == 403) rejectedHealth.set(code) else rememberFailure(code)
        }

        fun canProbe(address: HttpUrl): Boolean {
            if (hasLanAccess || address.channel() != ServerChannel.LAN) return true
            needsLanPermission = true
            return false
        }

        suspend fun verify(probe: ActiveServerConnection): ServerConnectionState? {
            val address = requireNotNull(normalizedServerBase(probe.address))
            val credential = store.credentialFor(settings, address)
            val info = probeOrNull({ code ->
                if (credential == null && (code == 401 || code == 403)) rejectedWithoutToken.set(code)
                else rememberFailure(code)
            }) {
                serverApi(address, credential, probeClient).connectionInfo(allowTokenlessFallback = credential == null)
            } ?: return null
            if (!store.rememberConnectedServer(settings, probe, info, leaveDemo = probeWhileDemo)) {
                return ServerConnectionState()
            }
            return ServerConnectionState(connection = probe)
        }

        suspend fun probe(address: HttpUrl): ServerConnectionState? =
            if (canProbe(address)) probeOrNull(::rememberHealthFailure) { measureHealth(address) }?.let { verify(it) } else null

        if (pinned != null) {
            probe(pinned)?.let { return@withLock it }
        } else {
            val builtIns = store.builtInServers
            for (channel in ServerChannel.entries) {
                if (last != null && last in builtIns.addresses && last.channel() == channel) {
                    probe(last)?.let { return@withLock it }
                }
                val candidates = builtIns.addresses.filter { it != last && it.channel() == channel && canProbe(it) }
                race(candidates, ::rememberHealthFailure, ::verify)?.let { return@withLock it }
            }

            // Discovery addresses are tried without the built-in token.
            if (last != null && last !in builtIns.addresses && !builtIns.isRetiredQuickTunnel(last)) {
                probe(last)?.let { return@withLock it }
            }
            val discovered = cachedAddresses.mapNotNull(::normalizedServerBase).distinct().filter {
                it != last && it !in builtIns.addresses && !builtIns.isRetiredQuickTunnel(it) && canProbe(it)
            }
            race(discovered, ::rememberHealthFailure, ::verify)?.let { return@withLock it }
        }

        ServerConnectionState(
            needsLanPermission = needsLanPermission,
            httpStatus = failedStatus.get().takeIf { it != 0 },
            healthRejection = rejectedHealth.get().takeIf { it != 0 },
            tokenlessRejection = rejectedWithoutToken.get().takeIf { it != 0 },
            demoSelected = prefersDemo,
            unavailable = true,
        )
    }

    suspend fun testConnection(address: HttpUrl, replacementToken: String?): ConnectionResult {
        val settings = store.connectionOptions().settings
        val credential = if (replacementToken == null) {
            store.credentialFor(settings, address)
        } else {
            replacementCredential(address, replacementToken)
        }
        if (address.channel() == ServerChannel.LAN && !hasLanPermission()) {
            throw DataUnavailableException("请先允许局域网访问。")
        }
        val active = try {
            measureHealth(address)
        } catch (error: HttpException) {
            if (error.code() !in setOf(401, 403)) throw error
            error.response()?.errorBody()?.close()
            throw DataUnavailableException(healthRejectionMessage(error.code()))
        }
        val info = try {
            serverApi(address, credential, probeClient).connectionInfo(allowTokenlessFallback = credential == null)
        } catch (error: HttpException) {
            if (credential != null || error.code() !in setOf(401, 403)) throw error
            error.response()?.errorBody()?.close()
            throw DataUnavailableException(tokenlessRejectionMessage(error.code()))
        }
        if (address == (settings.pinnedBase ?: normalizedServerBase(settings.serverUrl)) && credential == settings.credential) {
            store.rememberConnectedServer(settings, active, info)
        }
        return ConnectionResult(active.latencyMs, info)
    }

    private suspend fun race(
        candidates: List<HttpUrl>,
        onHttpError: (Int) -> Unit,
        verify: suspend (ActiveServerConnection) -> ServerConnectionState?,
    ): ServerConnectionState? = coroutineScope {
        val replies = Channel<ActiveServerConnection?>(candidates.size)
        val probes = candidates.map { address ->
            launch { replies.send(probeOrNull(onHttpError) { measureHealth(address) }) }
        }
        try {
            repeat(probes.size) {
                val probe = replies.receive() ?: return@repeat
                verify(probe)?.let { return@coroutineScope it }
            }
            null
        } finally {
            probes.forEach { it.cancel() }
            replies.cancel()
        }
    }

    private suspend fun measureHealth(address: HttpUrl): ActiveServerConnection {
        val api = serverApi(address, null, probeClient)
        val start = TimeSource.Monotonic.markNow()
        if (api.health().status != "ok") throw DataUnavailableException("服务器未通过健康检查。")
        return ActiveServerConnection(address.toString().trimEnd('/'), address.channel(), start.elapsedNow().inWholeMilliseconds)
    }

    private suspend fun <T> probeOrNull(onHttpError: (Int) -> Unit = {}, request: suspend () -> T): T? = try {
        request()
    } catch (_: IOException) {
        null
    } catch (_: SerializationException) {
        null
    } catch (_: IllegalArgumentException) {
        null
    } catch (_: DataUnavailableException) {
        null
    } catch (error: HttpException) {
        error.response()?.errorBody()?.close()
        onHttpError(error.code())
        null
    }

    private companion object {
        val connectionLock = Mutex()
    }
}

internal suspend fun StockApi.connectionInfo(allowTokenlessFallback: Boolean = false): ServerInfo = try {
    serverInfo()
} catch (error: HttpException) {
    val tokenlessFallback = error.code() == 401 && allowTokenlessFallback
    if (error.code() != 404 && !tokenlessFallback) throw error
    error.response()?.errorBody()?.close()
    // Verify data access when server info is missing or restricted.
    watchlist()
    ServerInfo()
}

internal fun healthRejectionMessage(status: Int) = "健康检查被拒绝（HTTP $status），请检查反向代理或上游认证设置。"

internal fun tokenlessRejectionMessage(status: Int) = "服务器拒绝了未携带令牌的请求（HTTP $status），请填写访问令牌或检查访问权限。"

internal fun Context.hasLanPermission(): Boolean = Build.VERSION.SDK_INT < 37 ||
    checkSelfPermission(Manifest.permission.ACCESS_LOCAL_NETWORK) == PackageManager.PERMISSION_GRANTED

internal val packagedServers = BuiltInServers(
    listOf(BuildConfig.DEFAULT_SERVER_URL) + BuildConfig.SERVER_CANDIDATES.split(','),
    BuildConfig.DEFAULT_API_TOKEN,
)

internal class BuiltInServers(addresses: List<String>, token: String) {
    val addresses = addresses.mapNotNull(::normalizedServerBase).distinct()
    private val token = token.trim()

    fun credentialFor(base: HttpUrl): ServerCredential? =
        if (token.isNotEmpty() && base in addresses) ServerCredential(base, token) else null

    fun isRetiredQuickTunnel(base: HttpUrl): Boolean =
        addresses.isNotEmpty() && base !in addresses && base.host.trimEnd('.').endsWith(".trycloudflare.com")
}

internal fun serverApi(address: HttpUrl, credential: ServerCredential?, baseClient: OkHttpClient): StockApi {
    require(credential == null || address == credential.base) { "访问令牌与服务器地址不匹配。" }
    val client = if (credential == null) baseClient else baseClient.newBuilder()
        .followRedirects(false)
        .addInterceptor { chain ->
            val target = chain.request().url
            require(target.scheme == address.scheme && target.host == address.host && target.port == address.port &&
                target.encodedPath.startsWith(address.encodedPath)) { "请求超出访问令牌绑定的服务器地址。" }
            val request = chain.request().newBuilder().header("X-Api-Token", credential.token).build()
            chain.proceed(request)
        }
        .build()
    return Retrofit.Builder().baseUrl(address).client(client).addConverterFactory(stockConverter).build()
        .create(StockApi::class.java)
}

internal fun normalizedServerBase(value: String): HttpUrl? {
    val url = value.trim().toHttpUrlOrNull() ?: return null
    if (url.username.isNotEmpty() || url.password.isNotEmpty() || url.query != null || url.fragment != null) return null
    val basePath = url.encodedPath.trimEnd('/') + "/"
    return if (basePath == url.encodedPath) url else url.newBuilder().encodedPath(basePath).build()
}

internal fun isLanServer(address: String): Boolean = normalizedServerBase(address)?.channel() == ServerChannel.LAN

internal fun HttpUrl.channel(): ServerChannel {
    val host = host.trimEnd('.')
    val parts = host.split('.').mapNotNull(String::toIntOrNull)
    if (host.endsWith(".ts.net") || parts.size == 4 && parts[0] == 100 && parts[1] in 64..127 ||
        host.startsWith("fd7a:115c:a1e0:")
    ) return ServerChannel.TAILSCALE
    if (parts.size == 4 && (parts[0] == 10 || parts[0] == 127 || parts[0] == 169 && parts[1] == 254 ||
            parts[0] == 172 && parts[1] in 16..31 || parts[0] == 192 && parts[1] == 168) ||
        host.startsWith("fe80:") || host.startsWith("fc") && ':' in host || host.startsWith("fd") && ':' in host ||
        host.endsWith(".local") || '.' !in host && ':' !in host || host == "::1"
    ) return ServerChannel.LAN
    return ServerChannel.TUNNEL
}

internal fun ServerInfo.candidateAddresses(): List<String> = (listOfNotNull(publicUrl) + lanUrls)
    .mapNotNull(::normalizedServerBase)
    .filterNot { url ->
        val host = url.host.trimEnd('.')
        val prefix = host.substringBefore('.').toIntOrNull()
        val isIpv4 = host.count { it == '.' } == 3 && host.all { it.isDigit() || it == '.' }
        host == "localhost" || host == "::1" || host == "0.0.0.0" ||
            isIpv4 && (prefix == 127 || prefix == 172)
    }
    .distinct()
    .map { it.toString().trimEnd('/') }
