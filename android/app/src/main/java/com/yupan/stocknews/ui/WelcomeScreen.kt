package com.yupan.stocknews.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.R
import com.yupan.stocknews.ui.news.NEWS_DISCLAIMER
import com.yupan.stocknews.ui.settings.ConnectionFeedback
import com.yupan.stocknews.ui.settings.ConnectionUiState
import com.yupan.stocknews.ui.settings.SERVER_ADDRESS_EXAMPLE
import com.yupan.stocknews.ui.settings.ServerAddressField
import com.yupan.stocknews.ui.settings.ServerTokenField
import com.yupan.stocknews.ui.settings.accessTokenReplacement

@Composable
internal fun WelcomeScreen(
    onContinue: () -> Unit,
    setupRequired: Boolean,
    connection: ConnectionUiState,
    onTestServer: (String, String?) -> Unit,
    onSaveServer: (String, String?) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    Surface(modifier = Modifier.fillMaxSize()) {
        BoxWithConstraints(
            modifier = Modifier.fillMaxSize().safeDrawingPadding().imePadding(),
            contentAlignment = Alignment.Center,
        ) {
            Column(
                modifier = Modifier.widthIn(max = 420.dp).fillMaxWidth()
                    .verticalScroll(rememberScrollState()).heightIn(min = maxHeight)
                    .padding(horizontal = 28.dp, vertical = 24.dp),
                verticalArrangement = Arrangement.spacedBy(20.dp, Alignment.CenterVertically),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Surface(
                    shape = RoundedCornerShape(24.dp),
                    color = colors.primaryContainer,
                    contentColor = colors.onPrimaryContainer,
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_brand_monochrome),
                        contentDescription = null,
                        modifier = Modifier.size(80.dp),
                    )
                }
                Column(
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text(
                        "欢迎使用股讯",
                        modifier = Modifier.semantics { heading() },
                        style = MaterialTheme.typography.headlineMedium,
                        fontWeight = FontWeight.SemiBold,
                        textAlign = TextAlign.Center,
                    )
                    Text(
                        "在一处查看公开市场新闻、自选行情和消息可能带来的影响。",
                        color = colors.onSurfaceVariant,
                        style = MaterialTheme.typography.bodyLarge,
                        textAlign = TextAlign.Center,
                    )
                }
                Text(
                    "${NEWS_DISCLAIMER}传闻未经证实，请谨慎对待。",
                    color = colors.onSurfaceVariant,
                    style = MaterialTheme.typography.bodySmall,
                    textAlign = TextAlign.Center,
                )
                if (setupRequired) {
                    WelcomeServerSetup(connection, onTestServer, onSaveServer, onContinue)
                } else {
                    Button(onClick = onContinue) {
                        Text("开始使用")
                    }
                }
            }
        }
    }
}

@Composable
private fun WelcomeServerSetup(
    connection: ConnectionUiState,
    onTest: (String, String?) -> Unit,
    onSave: (String, String?) -> Unit,
    onSkip: () -> Unit,
) {
    var address by rememberSaveable { mutableStateOf("") }
    val tokenField = remember { TextFieldState() }
    val canSubmit = address.isNotBlank() && !connection.busy

    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            "连接自建服务器",
            modifier = Modifier.semantics { heading() },
            style = MaterialTheme.typography.titleMedium,
        )
        Text(
            "填写手机可以访问的后端地址，例如 $SERVER_ADDRESS_EXAMPLE，也可以使用 Tailscale 地址。",
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodyMedium,
        )
        ServerAddressField(
            address = address,
            onAddressChange = { address = it },
            placeholder = SERVER_ADDRESS_EXAMPLE,
            label = "服务器地址",
            enabled = !connection.busy,
        )
        ServerTokenField(tokenField, enabled = !connection.busy, label = "访问令牌（选填）")
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), itemVerticalAlignment = Alignment.CenterVertically) {
            FilledTonalButton(
                onClick = { onTest(address.trim(), accessTokenReplacement(tokenField.text)) },
                enabled = canSubmit,
            ) { Text("测试连接") }
            Button(
                onClick = { onSave(address.trim(), accessTokenReplacement(tokenField.text)) },
                enabled = canSubmit,
            ) { Text("保存并进入") }
            if (connection.busy) LoadingBlock(Modifier.width(40.dp).height(12.dp))
        }
        ConnectionFeedback(connection)
        TextButton(onClick = onSkip, enabled = !connection.busy) { Text("跳过，稍后配置") }
    }
}
