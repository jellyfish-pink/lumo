"""视频流注册表（v1.14.3）：

视频以 FileResponse 分段流式返回时，传输期间服务端握着文件句柄；
此时移入回收站会撞上 Windows 错误码 32（共享冲突）——浏览器 <video>
会整段预取，App 的 ExoPlayer 也一样，句柄不释放删除就失败。

删除端点先 cancel_active(asset_id) 掐断该资产的所有活跃流
（客户端表现为播放中断——文件都删了当然看不了），等句柄关闭后再走回收站。
"""

import asyncio
import logging
from collections import defaultdict

log = logging.getLogger("photovault.streams")

# asset_id → 正在流式传输该资产的 ASGI 响应任务集合
REGISTRY: dict[str, set] = defaultdict(set)


def track(asset_id: str, task) -> None:
    REGISTRY[asset_id].add(task)


def untrack(asset_id: str, task) -> None:
    s = REGISTRY.get(asset_id)
    if s is not None:
        s.discard(task)
        if not s:
            REGISTRY.pop(asset_id, None)


def cancel_active(asset_id: str) -> int:
    """掐断该资产的所有活跃流响应（线程安全：删除端点跑在线程池里）。

    返回被掐断的流数量（0 = 没有客户端正在拉这个文件）。
    """
    tasks = REGISTRY.pop(asset_id, set())
    for t in tasks:
        try:
            t.get_loop().call_soon_threadsafe(t.cancel)
        except RuntimeError:
            pass
    if tasks:
        log.info("删除前掐断 %d 个活跃流（asset %s）", len(tasks), asset_id)
    return len(tasks)
