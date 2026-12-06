"""开机自启（Windows）：通过当前用户的注册表 Run 键实现，无需管理员权限。

- 打包运行：注册 exe 自身路径（--noconsole 版无窗口，靠托盘交互）
- 源码运行：注册 pythonw.exe + run_server.py（不弹黑窗口）
"""
from __future__ import annotations

import sys
from pathlib import Path

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "Lumo"
_LEGACY_VALUE_NAMES = ("PhotoVault",)   # 旧版注册名，enable/disable 时顺手清理


def _command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    # 源码运行：优先用 pythonw（无控制台窗口）
    import os
    py = sys.executable
    pyw = Path(py).with_name("pythonw.exe")
    if not pyw.exists():  # 非 venv 标准布局时退回 python
        pyw = Path(py)
    script = Path(__file__).resolve().parent.parent / "run_server.py"
    return f'"{pyw}" "{script}"'


def is_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.QueryValueEx(k, _VALUE_NAME)
            return True
    except (OSError, ImportError):
        return False


def _cleanup_legacy() -> None:
    """删除旧版本遗留的注册表项（如 PhotoVault）。"""
    import winreg
    for legacy in _LEGACY_VALUE_NAMES:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, legacy)
        except FileNotFoundError:
            pass
        except OSError:
            pass


def enable() -> None:
    if sys.platform != "win32":
        raise RuntimeError("仅支持 Windows")
    import winreg
    _cleanup_legacy()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, _VALUE_NAME, 0, winreg.REG_SZ, _command())


def disable() -> None:
    if sys.platform != "win32":
        return
    import winreg
    _cleanup_legacy()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, _VALUE_NAME)
    except FileNotFoundError:
        pass
