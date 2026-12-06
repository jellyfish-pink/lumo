package com.photovault.app.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.photovault.app.data.PhotoVaultApi
import kotlinx.coroutines.launch

/**
 * 隐私页（筛选子页）：受隐私密码保护的隐藏照片区。
 *
 * - 未解锁：显示解锁卡片（输密码）。密码尚未设置时提示先在电脑网页端设置
 *   （设置密码属管理操作，只在网页端提供，App 端仅消费）。
 * - 已解锁：列出隐藏的照片/视频，可在查看器中「解除隐藏」让照片回到正常图库。
 */
@Composable
fun PrivacyScreen(api: PhotoVaultApi,
                  refreshKey: Int = 0,
                  onOpenViewer: (assets: List<PhotoVaultApi.LibraryAsset>, index: Int) -> Unit) {
    var unlocked by remember { androidx.compose.runtime.mutableStateOf(
        PhotoVaultApi.PrivacySession.unlocked) }
    // 解锁状态 / refreshKey 变化时重新评估（解除隐藏后 refreshKey++ 会重建网格）
    if (unlocked && PhotoVaultApi.PrivacySession.unlocked) {
        Column(Modifier.fillMaxSize()) {
            Text("隐私空间", style = MaterialTheme.typography.titleLarge,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp))
            AssetGrid(api, q = null, favorite = null, onOpenViewer = onOpenViewer,
                refreshKey = refreshKey, hidden = true,
                unlockToken = PhotoVaultApi.PrivacySession.unlockToken)
        }
    } else {
        UnlockPrivacyCard(api, onUnlocked = { unlocked = true })
    }
}

@Composable
private fun UnlockPrivacyCard(api: PhotoVaultApi, onUnlocked: () -> Unit) {
    val scope = rememberCoroutineScope()
    var pwd by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    Column(
        Modifier.fillMaxSize().padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Icon(Icons.Outlined.Lock, contentDescription = null,
            tint = MaterialTheme.colorScheme.primary,
            modifier = Modifier.size(56.dp))
        Spacer(Modifier.height(12.dp))
        Text("隐私空间", style = MaterialTheme.typography.titleLarge)
        Text("输入隐私密码查看隐藏的照片\n（密码可在电脑网页端设置）",
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.padding(top = 6.dp))
        Spacer(Modifier.height(16.dp))
        OutlinedTextField(
            value = pwd,
            onValueChange = { pwd = it; error = null },
            modifier = Modifier.fillMaxWidth(),
            placeholder = { Text("隐私密码") },
            visualTransformation = PasswordVisualTransformation(),
            singleLine = true,
            enabled = !busy,
        )
        error?.let {
            Spacer(Modifier.height(6.dp))
            Text(it, color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall)
        }
        Spacer(Modifier.height(12.dp))
        Button(
            onClick = {
                if (pwd.isBlank()) { error = "请输入密码"; return@Button }
                busy = true; error = null
                scope.launch {
                    try {
                        api.privacyUnlock(pwd.trim())
                        onUnlocked()
                    } catch (e: Exception) {
                        error = e.message ?: "解锁失败"
                    }
                    busy = false
                }
            },
            enabled = !busy,
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (busy) "解锁中…" else "解锁") }
    }
}
