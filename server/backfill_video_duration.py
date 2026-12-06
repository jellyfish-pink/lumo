"""一次性回填：为库中缺时长的视频补 duration_s（容器级解析，不依赖 ffmpeg）。

源码环境用法：.venv/Scripts/python.exe backfill_video_duration.py
打包版无需运行——服务启动时会自动回填（见 photovault/video_meta.py）。
"""
from photovault.video_meta import backfill_missing_durations

if __name__ == "__main__":
    done, miss = backfill_missing_durations()
    print(f"完成：成功 {done}，失败/跳过 {miss}")
