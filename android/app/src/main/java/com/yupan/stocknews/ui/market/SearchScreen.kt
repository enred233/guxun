package com.yupan.stocknews.ui.market

import android.content.res.Configuration
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.yupan.stocknews.data.Currency
import com.yupan.stocknews.data.Instrument
import com.yupan.stocknews.data.Market
import com.yupan.stocknews.ui.EmptyState
import com.yupan.stocknews.ui.LoadingCards
import com.yupan.stocknews.ui.theme.StockNewsTheme

@Composable
fun SearchScreen(
    query: String,
    results: List<Instrument>,
    selectedIds: Set<String>,
    loading: Boolean,
    error: String?,
    onQueryChange: (String) -> Unit,
    onRetry: () -> Unit,
    onAdd: (Instrument) -> Unit,
    onBack: () -> Unit,
    modifier: Modifier = Modifier
) {
    val focusRequester = remember { FocusRequester() }
    val keyboard = LocalSoftwareKeyboardController.current
    val preview = LocalInspectionMode.current
    LaunchedEffect(Unit) {
        if (!preview) focusRequester.requestFocus()
    }

    Scaffold(
        modifier = modifier,
        topBar = { MarketTopBar("添加自选", onBack) }
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding).consumeWindowInsets(padding).imePadding()) {
            OutlinedTextField(
                value = query,
                onValueChange = onQueryChange,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp).focusRequester(focusRequester),
                placeholder = { Text("搜索股票名称或代码") },
                leadingIcon = { Icon(Icons.Default.Search, contentDescription = null) },
                trailingIcon = {
                    if (query.isNotEmpty()) {
                        IconButton(onClick = { onQueryChange("") }) {
                            Icon(Icons.Default.Close, contentDescription = "清空搜索")
                        }
                    }
                },
                shape = RoundedCornerShape(16.dp),
                singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { keyboard?.hide() })
            )
            if (loading) {
                LoadingCards(Modifier.padding(16.dp))
            } else if (error != null) {
                EmptyState(error, "重试", onRetry)
            } else if (results.isEmpty()) {
                if (query.isBlank()) {
                    EmptyState("支持 A 股、港股通和美股", "试搜 600519", { onQueryChange("600519") })
                } else {
                    EmptyState("未找到符合条件的股票", "重新搜索", {
                        onQueryChange("")
                        focusRequester.requestFocus()
                        keyboard?.show()
                    })
                }
            } else {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(horizontal = 16.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    items(results, key = { it.id }) { instrument ->
                        InstrumentResult(
                            instrument = instrument,
                            selected = instrument.id in selectedIds,
                            onAdd = { onAdd(instrument) },
                            modifier = Modifier.animateItem()
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun InstrumentResult(
    instrument: Instrument,
    selected: Boolean,
    onAdd: () -> Unit,
    modifier: Modifier = Modifier
) {
    val colors = MaterialTheme.colorScheme
    val notStockConnect = instrument.market == Market.HK && instrument.hkStockConnect != true
    val eligible = instrument.tradableForMainland && !notStockConnect
    Surface(modifier.fillMaxWidth(), color = colors.surfaceContainerLow, shape = RoundedCornerShape(16.dp)) {
        Row(
            Modifier.padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                Text(instrument.displayName, style = MaterialTheme.typography.titleMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                MarketCode(instrument.symbol, instrument.market)
                if (!eligible && !selected) {
                    Text(
                        if (notStockConnect) "港股通范围外，无法添加" else "当前不可添加",
                        color = colors.onSurfaceVariant,
                        style = MaterialTheme.typography.bodySmall
                    )
                }
            }
            FilledTonalIconButton(onClick = onAdd, enabled = eligible && !selected) {
                Icon(
                    if (selected) Icons.Default.Check else Icons.Default.Add,
                    contentDescription = watchlistButtonDescription(instrument.displayName, selected, eligible)
                )
            }
        }
    }
}

internal fun watchlistButtonDescription(name: String, selected: Boolean, eligible: Boolean): String = when {
    selected -> "${name}已在自选"
    eligible -> "将${name}加入自选"
    else -> "${name}无法加入自选"
}

@Preview(name = "搜索行 · 浅色", widthDp = 390, showBackground = true)
@Preview(name = "搜索行 · 深色", widthDp = 390, showBackground = true, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun InstrumentResultPreview() {
    StockNewsTheme(dynamicColor = false) {
        Surface {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                InstrumentResult(Instrument("00700.HK", Market.HK, "HKEX", "00700", Currency.HKD, true, "腾讯控股", hkStockConnect = true), false, {})
                InstrumentResult(Instrument("AAPL.US", Market.US, "NASDAQ", "AAPL", Currency.USD, true, "苹果"), true, {})
            }
        }
    }
}
