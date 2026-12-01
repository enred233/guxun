package com.yupan.stocknews.ui.settings

import com.yupan.stocknews.data.ActiveServerConnection
import com.yupan.stocknews.data.ServerChannel
import com.yupan.stocknews.data.AppSettings
import com.yupan.stocknews.ui.news.HotSource
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ConnectionUiStateTest {
    private val fresh = AppSettings()

    @Test
    fun freshOssInstallRequiresServerSetup() {
        assertTrue(needsServerSetup("", "", ""))
        assertTrue(needsServerSetup(" ", " , , ", "\t"))
    }

    @Test
    fun aPackagedUrlOrCandidateKeepsTheStandardWelcome() {
        assertFalse(needsServerSetup("https://stock.example.test", "", ""))
        assertFalse(needsServerSetup("", " , https://stock.example.test ", ""))
    }

    @Test
    fun aSavedManualAddressSkipsTheSetupForm() {
        assertFalse(needsServerSetup("", "", "http://10.0.2.2:8000"))
    }

    @Test
    fun skippedSetupShowsConfigurationInsteadOfConnectingOnAnUnconfiguredHome() {
        val initial = ConnectionUiState(busy = true)
        assertEquals(
            HotConnectionStatus.SetupRequired,
            initial.hotConnectionStatus(fresh, HotSource.Loading, needsServerSetup = true),
        )
        assertEquals(
            HotConnectionStatus.Ready,
            initial.hotConnectionStatus(fresh.copy(demoMode = true), HotSource.Demo, needsServerSetup = true),
        )
        val remembered = fresh.copy(serverUrl = "https://stock.example.test")
        assertEquals(
            HotConnectionStatus.Ready,
            initial.hotConnectionStatus(remembered, HotSource.Live, needsServerSetup = true),
        )
    }

    @Test
    fun liveFallbackStillRetriesTheNewManualAddressUntilItConnects() {
        val old = ActiveServerConnection("https://old.example.test", ServerChannel.TUNNEL, 15)
        val settings = AppSettings(serverUrl = old.address, manualServerUrl = "https://new.example.test/")
        val fallback = ConnectionUiState(active = old)
        assertTrue(fallback.needsHotConnection(settings, HotSource.Live))
        val recovered = ConnectionUiState(active = old.copy(address = "https://new.example.test"))
        assertFalse(recovered.needsHotConnection(settings, HotSource.Live))
        assertFalse(fallback.needsHotConnection(settings.copy(manualServerUrl = ""), HotSource.Live))
        assertFalse(fallback.needsHotConnection(settings.copy(demoMode = true), HotSource.Demo))
    }

    @Test
    fun freshInstallShowsConnectingUntilTheProbeFinishes() {
        assertFalse(fresh.demoMode)
        assertEquals(HotConnectionStatus.Connecting, ConnectionUiState().hotConnectionStatus(fresh, HotSource.Loading))
        assertEquals(HotConnectionStatus.Connecting, ConnectionUiState(busy = true).hotConnectionStatus(fresh, HotSource.Loading))
        val connected = fresh.copy(serverUrl = "http://10.0.2.2:8000")
        assertEquals(HotConnectionStatus.Ready, ConnectionUiState().hotConnectionStatus(connected, HotSource.Loading))
        assertFalse(connected.demoMode)
    }

    @Test
    fun exhaustedCandidatesOfferDemoAndKeepItOffUntilSelected() {
        val failed = ConnectionUiState(unavailable = true)
        assertEquals(HotConnectionStatus.DemoAvailable, failed.hotConnectionStatus(fresh, HotSource.Unavailable))
        assertFalse(fresh.demoMode)
        assertEquals(HotConnectionStatus.Connecting, failed.copy(busy = true).hotConnectionStatus(fresh, HotSource.Loading))
        assertEquals(HotConnectionStatus.Ready, failed.hotConnectionStatus(fresh.copy(demoMode = true), HotSource.Demo))
    }

    @Test
    fun aPreviousServerOrAnUnexpectedErrorOffersRecoveryWithoutDemo() {
        val saved = AppSettings(serverUrl = "https://stock.example.test")
        assertEquals(HotConnectionStatus.Offline, ConnectionUiState(unavailable = true).hotConnectionStatus(saved, HotSource.Cache))
        assertEquals(HotConnectionStatus.Offline, ConnectionUiState(error = true).hotConnectionStatus(fresh, HotSource.Unavailable))
    }

    @Test
    fun liveNewsClearsTheOfflineDisplayEvenWhenTheHealthProbeFailed() {
        val saved = AppSettings(serverUrl = "https://stock.example.test")
        val probe = ConnectionUiState(unavailable = true, busy = true)
        assertEquals(HotConnectionStatus.Ready, probe.hotConnectionStatus(saved, HotSource.Live))
    }
}
