package com.photovault.app.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.photovault.app.SettingsStore
import com.photovault.app.data.PhotoVaultApi
import kotlinx.coroutines.launch

/**
 * 配对页：输入服务端地址 + 配对码。配对请求在 IO 线程执行，
 * 先探测服务可达性再换令牌，网络/配对码错误分别提示。
 */
@Composable
fun PairScreen(onPaired: () -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    // 预填上次用的地址（重新配对/换服务器时少打字）
    var host by remember { mutableStateOf(SettingsStore.host(ctx)) }
    var code by remember { mutableStateOf("") }
    var deviceName by remember { mutableStateOf(android.os.Build.MODEL) }
    var pairing by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("") }
    var isError by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier.fillMaxSize().padding(32.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("拾光集 Lumo", style = MaterialTheme.typography.headlineMedium)
        Text("与电脑端服务配对后即可自动备份", style = MaterialTheme.typography.bodySmall)
        Spacer(Modifier.height(24.dp))

        OutlinedTextField(
            value = host, onValueChange = { host = it },
            label = { Text("服务端地址 (如 192.168.1.10:8765)") },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
            modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(8.dp))
        OutlinedTextField(
            value = code, onValueChange = { code = it },
            label = { Text("6 位配对码（电脑网页端生成）") },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
            modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(8.dp))
        OutlinedTextField(
            value = deviceName, onValueChange = { deviceName = it },
            label = { Text("设备名称") },
            modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(16.dp))
        Button(
            onClick = {
                pairing = true
                status = "配对中…"
                isError = false
                scope.launch {
                    val clean = host.trim().removePrefix("http://").removePrefix("https://")
                    val parts = clean.split(":")
                    val h = parts.getOrNull(0)?.trim() ?: ""
                    val p = parts.getOrNull(1)?.toIntOrNull() ?: 8765
                    val r = PhotoVaultApi("", "").pair(h, p, code.trim(), deviceName.trim())
                    pairing = false
                    if (r.ok && r.token != null) {
                        SettingsStore.savePairing(ctx, "$h:$p", r.token)
                        status = "配对成功 ✓"
                        isError = false
                        onPaired()
                    } else {
                        status = r.message ?: "配对失败"
                        isError = true
                    }
                }
            },
            enabled = host.isNotBlank() && code.isNotBlank() && !pairing,
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (pairing) "配对中…" else "配对") }
        Spacer(Modifier.height(8.dp))
        Text(status, style = MaterialTheme.typography.bodySmall,
             color = if (isError) MaterialTheme.colorScheme.error
                     else MaterialTheme.colorScheme.primary)
    }
}
