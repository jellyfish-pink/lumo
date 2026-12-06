package com.photovault.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.LocationOn
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import coil.compose.AsyncImage
import com.photovault.app.data.PhotoVaultApi

/**
 * 人物页（PC 端「👤 人物」）：人脸聚类卡片 → 点开看该人物的所有照片。
 * 人脸头像来自 /api/faces/{face_id}/image（与 PC 端同一接口）。
 */
@Composable
fun PersonsScreen(api: PhotoVaultApi,
                  onOpenViewer: (List<PhotoVaultApi.LibraryAsset>, Int) -> Unit) {
    var selected by remember { mutableStateOf<PhotoVaultApi.Person?>(null) }

    if (selected != null) {
        PersonAssetsPage(api, selected!!, onBack = { selected = null }, onOpenViewer = onOpenViewer)
        return
    }

    var persons by remember { mutableStateOf<List<PhotoVaultApi.Person>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        try { persons = api.persons() } catch (e: Exception) {
            android.util.Log.e("PVGallery", "persons failed", e); error = e.message
        }
    }

    Column(Modifier.fillMaxSize()) {
        Text("人物", style = MaterialTheme.typography.titleLarge,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp))
        when {
            error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("加载失败：$error", color = MaterialTheme.colorScheme.error)
            }
            persons == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator()
            }
            persons!!.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("还没有识别出人物\n（PC 端会自动做人脸聚类）",
                    textAlign = TextAlign.Center)
            }
            else -> LazyVerticalGrid(
                columns = GridCells.Fixed(3),
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(persons!!, key = { it.id }) { p ->
                    PersonCard(api, p) { selected = p }
                }
            }
        }
    }
}

@Composable
private fun PersonCard(api: PhotoVaultApi, p: PhotoVaultApi.Person, onClick: () -> Unit) {
    Column(
        modifier = Modifier
            .clip(RoundedCornerShape(12.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .clickable(onClick = onClick)
            .padding(8.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        if (!p.coverFaceId.isNullOrEmpty()) {
            AsyncImage(
                model = api.faceUrl(p.coverFaceId),
                contentDescription = p.name,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxWidth().aspectRatio(1f)
                    .clip(RoundedCornerShape(10.dp)),
            )
        } else {
            Box(Modifier.fillMaxWidth().aspectRatio(1f)
                .clip(RoundedCornerShape(10.dp))
                .background(MaterialTheme.colorScheme.outlineVariant),
                contentAlignment = Alignment.Center) { Text("👤") }
        }
        Text(p.name, style = MaterialTheme.typography.bodyMedium,
            maxLines = 1, modifier = Modifier.padding(top = 6.dp))
        Text("${p.count} 张", style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun PersonAssetsPage(api: PhotoVaultApi, person: PhotoVaultApi.Person,
                             onBack: () -> Unit,
                             onOpenViewer: (List<PhotoVaultApi.LibraryAsset>, Int) -> Unit) {
    var assets by remember(person.id) {
        mutableStateOf<List<PhotoVaultApi.LibraryAsset>?>(null)
    }
    var error by remember(person.id) { mutableStateOf<String?>(null) }
    LaunchedEffect(person.id) {
        try { assets = api.personAssets(person.id) } catch (e: Exception) {
            android.util.Log.e("PVGallery", "person assets failed", e); error = e.message
        }
    }

    Column(Modifier.fillMaxSize()) {
        Row(verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier.padding(horizontal = 8.dp)) {
            TextButton(onClick = onBack) { Text("← 返回") }
            Text("${person.name}（${person.count} 张）",
                style = MaterialTheme.typography.titleMedium)
        }
        when {
            error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("加载失败：$error")
            }
            assets == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator()
            }
            assets!!.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("该人物还没有照片")
            }
            else -> AssetGridList(api, assets!!, onOpenViewer)
        }
    }
}

/**
 * 地点页（PC 端「📍 地点」）：按城市聚合卡片 → 点开看该城市的照片。
 */
@Composable
fun PlacesScreen(api: PhotoVaultApi,
                 onOpenViewer: (List<PhotoVaultApi.LibraryAsset>, Int) -> Unit) {
    var selectedCity by remember { mutableStateOf<String?>(null) }

    if (selectedCity != null) {
        Column(Modifier.fillMaxSize()) {
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.padding(horizontal = 8.dp)) {
                TextButton(onClick = { selectedCity = null }) { Text("← 返回") }
                Text("$selectedCity", style = MaterialTheme.typography.titleMedium)
            }
            AssetGrid(api, q = null, favorite = null, onOpenViewer = onOpenViewer,
                city = selectedCity)
        }
        return
    }

    var places by remember { mutableStateOf<List<PhotoVaultApi.Place>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        try { places = api.places() } catch (e: Exception) {
            android.util.Log.e("PVGallery", "places failed", e); error = e.message
        }
    }

    // 三级分组：国家 → 上一级区划 → 城市（与 PC 网页端一致）。
    // 注意必须先按区划聚合成连续块再排序：若按城市数量流式插组头，
    // 同一区划被打断后组头 key 重复会导致 Compose 闪退。
    val grouped = remember(places) {
        places?.let { list ->
            val byCountry = list.groupBy { it.country ?: "" }
                .map { (c, items) -> c to items.groupBy { it.admin } }
                .sortedByDescending { (_, adminMap) ->
                    adminMap.values.sumOf { g -> g.sumOf { it.count } }
                }
            buildList {
                for ((country, adminMap) in byCountry) {
                    add(PlaceSection.Country(country.ifEmpty { "未知国家" },
                        adminMap.values.sumOf { g -> g.sumOf { it.count } }))
                    val admins = adminMap.entries
                        .map { (a, cities) -> a to cities.sortedByDescending { it.count } }
                        .sortedByDescending { (_, cities) -> cities.sumOf { it.count } }
                    for ((admin, cities) in admins) {
                        if (!admin.isNullOrEmpty()) add(PlaceSection.Admin(country, admin))
                        cities.forEach { add(PlaceSection.City(it)) }
                    }
                }
            }
        }
    }

    Column(Modifier.fillMaxSize()) {
        Text("地点", style = MaterialTheme.typography.titleLarge,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp))
        when {
            error != null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("加载失败：$error", color = MaterialTheme.colorScheme.error)
            }
            places == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator()
            }
            places!!.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("还没有带地点的照片\n（手机照片带 GPS 时会自动按城市归组）",
                    textAlign = TextAlign.Center)
            }
            else -> LazyVerticalGrid(
                columns = GridCells.Fixed(3),
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                grouped!!.forEach { sec ->
                    when (sec) {
                        is PlaceSection.Country -> item(key = "c_${sec.name}",
                            span = { GridItemSpan(maxLineSpan) }) {
                            Row(Modifier.fillMaxWidth().padding(top = 10.dp, start = 4.dp),
                                verticalAlignment = Alignment.CenterVertically) {
                                Text(sec.name, style = MaterialTheme.typography.titleMedium)
                                Text("  ${sec.count} 张",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                        is PlaceSection.Admin -> item(key = "a_${sec.country}_${sec.name}",
                            span = { GridItemSpan(maxLineSpan) }) {
                            Text(sec.name, style = MaterialTheme.typography.titleSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.fillMaxWidth().padding(start = 4.dp))
                        }
                        is PlaceSection.City -> item(key = "city_${sec.pl.city}_${sec.pl.country ?: ""}") {
                            PlaceCard(sec.pl) { selectedCity = sec.pl.city }
                        }
                    }
                }
            }
        }
    }
}

/** 地点页分组条目：国家组头 / 区划小标题 / 城市卡。 */
private sealed interface PlaceSection {
    data class Country(val name: String, val count: Int) : PlaceSection
    data class Admin(val country: String, val name: String) : PlaceSection
    data class City(val pl: PhotoVaultApi.Place) : PlaceSection
}

@Composable
private fun PlaceCard(p: PhotoVaultApi.Place, onClick: () -> Unit) {
    Card(modifier = Modifier.clickable(onClick = onClick)) {
        Column(Modifier.fillMaxWidth().padding(16.dp)) {
            Icon(Icons.Outlined.LocationOn, contentDescription = null,
                tint = MaterialTheme.colorScheme.primary,
                modifier = Modifier.size(26.dp))
            Text(p.city, style = MaterialTheme.typography.titleMedium,
                maxLines = 1, modifier = Modifier.padding(top = 6.dp))
            Text("${p.count} 张", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}
