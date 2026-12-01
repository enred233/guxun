package com.yupan.stocknews.data

import com.sun.net.httpserver.HttpServer
import java.net.InetSocketAddress
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient

internal fun withServer(
    respond: (String, String) -> Pair<Int, String>,
    client: OkHttpClient = OkHttpClient(),
    test: suspend (StockApi) -> Unit,
) {
    val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
    server.createContext("/") { exchange ->
        val (status, body) = respond(exchange.requestURI.path, exchange.requestURI.query.orEmpty())
        val bytes = body.toByteArray()
        exchange.responseHeaders.add("Content-Type", "application/json")
        exchange.sendResponseHeaders(status, bytes.size.toLong())
        exchange.responseBody.use { it.write(bytes) }
    }
    server.start()
    try {
        val base = "http://127.0.0.1:${server.address.port}/".toHttpUrl()
        runBlocking { test(serverApi(base, null, client)) }
    } finally {
        server.stop(0)
    }
}
