"""系统托盘（可选）：显示运行状态、打开 Web UI、暂停同步、退出。

pystray 未安装或无 GUI 环境时自动跳过。
"""
from __future__ import annotations

import threading
import webbrowser

from .config import settings


def start_tray(on_exit) -> None:
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        return

    def _icon_image():
        """拾光集 Lumo 图标：奶油底 + 拍立得照片卡。"""
        BG = (251, 243, 230, 255); BACK = (240, 219, 186, 255)
        CARD = (255, 255, 255, 255); SKY = (247, 201, 156, 255)
        SUN = (229, 161, 92, 255); HILL = (196, 137, 84, 255)
        HILL2 = (222, 174, 124, 255); HEART = (228, 138, 118, 255)
        S = 256; F = S / 108.0

        def _rr(cx, cy, w, h, r, rot, fill):
            layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            ImageDraw.Draw(layer).rounded_rectangle(
                [(cx-w/2)*F, (cy-h/2)*F, (cx+w/2)*F, (cy+h/2)*F],
                radius=r*F, fill=fill)
            return layer.rotate(rot, resample=Image.BICUBIC, center=(cx*F, cy*F))

        def _poly(pts, rot, ccx, ccy, fill):
            layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            ImageDraw.Draw(layer).polygon([(x*F, y*F) for x, y in pts], fill=fill)
            return layer.rotate(rot, resample=Image.BICUBIC, center=(ccx*F, ccy*F))

        def _circ(cx, cy, r, rot, ccx, ccy, fill):
            layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            ImageDraw.Draw(layer).ellipse([(cx-r)*F, (cy-r)*F, (cx+r)*F, (cy+r)*F], fill=fill)
            return layer.rotate(rot, resample=Image.BICUBIC, center=(ccx*F, ccy*F))

        def _heart(cx, y_b, y_t, w, rot, ccx, ccy, fill):
            layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            x = cx * F
            ImageDraw.Draw(layer).polygon([
                (x, y_b*F), ((x-w*F), (y_b-w*0.8)*F), ((x-w*0.9*F), y_t*F),
                ((x-w*0.45*F), y_t*F), ((x-w*0.2*F), (y_t+w*0.15)*F), (x, (y_t+w*0.35)*F),
                (x, (y_t+w*0.15)*F), ((x+w*0.2*F), y_t*F), ((x+w*0.45*F), y_t*F),
                ((x+w*0.9*F), (y_t)*F), ((x+w*F), (y_b-w*0.8)*F)], fill=fill)
            return layer.rotate(rot, resample=Image.BICUBIC, center=(ccx*F, ccy*F))

        im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(im).rounded_rectangle([8, 8, 248, 248], radius=56, fill=BG)
        inner = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        rot, gx, gy = -6, 53, 56
        inner.alpha_composite(_rr(58, 50, 40, 48, 5, 8, BACK))
        inner.alpha_composite(_rr(gx, gy, 40, 48, 5, rot, CARD))
        inner.alpha_composite(_rr(gx, gy-9, 30, 24, 2.5, rot, SKY))
        inner.alpha_composite(_circ(gx+7, gy-15, 4.5, rot, gx, gy, SUN))
        inner.alpha_composite(_poly([(38, 59), (38, 53), (47, 48), (56, 55), (64, 50), (68, 54), (68, 59)], rot, gx, gy, HILL2))
        inner.alpha_composite(_poly([(38, 59), (38, 57), (49, 52), (60, 58), (68, 54), (68, 59)], rot, gx, gy, HILL))
        inner.alpha_composite(_heart(53, 73.5, 68.8, 3.0, rot, gx, gy, HEART))
        # shrink content into the rounded frame
        im.alpha_composite(inner.resize((232, 232), Image.LANCZOS), (12, 12))
        return im.resize((64, 64), Image.LANCZOS)

    def _open_web(icon, item):
        webbrowser.open(f"http://127.0.0.1:{settings.port}/")

    def _exit(icon, item):
        icon.stop()
        on_exit()

    menu = pystray.Menu(
        pystray.MenuItem("打开管理界面", _open_web, default=True),
        pystray.MenuItem("退出", _exit),
    )
    icon = pystray.Icon("Lumo", _icon_image(), f"拾光集 Lumo (端口 {settings.port})", menu)

    threading.Thread(target=icon.run, daemon=True).start()
