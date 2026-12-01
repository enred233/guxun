package com.yupan.stocknews.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.foundation.text.input.TextObfuscationMode
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedSecureTextField
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp

internal const val SERVER_ADDRESS_EXAMPLE = "http://192.168.1.10:8000"

@Composable
internal fun ServerAddressField(
    address: String,
    onAddressChange: (String) -> Unit,
    placeholder: String,
    label: String = "手动服务器地址",
    enabled: Boolean = true,
) {
    OutlinedTextField(
        value = address,
        onValueChange = onAddressChange,
        label = { Text(label) },
        placeholder = { Text(placeholder) },
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next),
        singleLine = true,
        enabled = enabled,
        shape = RoundedCornerShape(12.dp),
        modifier = Modifier.fillMaxWidth(),
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ServerTokenField(state: TextFieldState, enabled: Boolean, label: String = "访问令牌") {
    OutlinedSecureTextField(
        state = state,
        label = { Text(label) },
        enabled = enabled,
        textObfuscationMode = TextObfuscationMode.Hidden,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
        shape = RoundedCornerShape(12.dp),
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
internal fun ConnectionFeedback(connection: ConnectionUiState) {
    val title = connection.title ?: return
    val colors = MaterialTheme.colorScheme
    Surface(
        color = if (connection.error) colors.errorContainer else colors.surfaceContainer,
        contentColor = if (connection.error) colors.onErrorContainer else colors.onSurfaceVariant,
        shape = RoundedCornerShape(16.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(title, style = MaterialTheme.typography.labelLarge)
            connection.details.forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
        }
    }
}
