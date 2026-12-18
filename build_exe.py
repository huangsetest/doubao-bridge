# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 打包配置：浏览器桥接生图服务

一次产出两个 exe：
  dist/浏览器桥接生图服务.exe   —— GUI 面板 + 内置桥接服务（--bridge 参数走无界面模式）
  dist/Toonflow配置补丁.exe     —— 一键把桥接接入 Toonflow

用法：
  pip install pyinstaller
  python build_exe.py
"""

import os
import sys
from PyInstaller.__main__ import run

HERE = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(HERE, "bridge.ico")
ICON_ARG = ["--icon", ICON] if os.path.exists(ICON) else []

# bridge.py 里所有 *_driver.py 都是静态 import，PyInstaller 能自动发现。
# 但驱动内部可能用到动态导入/子进程脚本，保险起见把整目录的 py 都带上。
HIDDEN = [
    "baidu_driver", "hunyuan_driver", "jimeng_driver", "jimeng_video_driver",
    "qianwen_video_driver", "doubao_video_driver", "yuanbao_video_driver",
    "xiaoyunque_video_driver", "kling_video_driver", "runow_video_driver",
    "rhai_video_driver", "vidu_driver", "libtv_driver", "elevenlabs_driver",
    "dola_video_driver", "xiangongyun_video_driver", "qwen_driver",
    "wan_driver", "wan27_driver", "runow_driver", "rhai_driver",
    "quark_cdp", "cdp_qwen", "qw_upload", "doubao_cdp_driver",
    "cloud_bridge_manager", "watchdog",
    "PIL", "PIL.Image", "psutil", "websocket",
]


def build_bridge():
    """主 exe：面板 + 桥接服务。"""
    args = [
        os.path.join(HERE, "bridge_panel.py"),
        "--name", "浏览器桥接生图服务",
        "--onefile",
        "--windowed",              # 不弹黑框
        "--noconfirm",
        "--clean",
        "--distpath", os.path.join(HERE, "dist"),
        "--workpath", os.path.join(HERE, "build"),
        "--specpath", os.path.join(HERE, "build"),
    ] + ICON_ARG
    for h in HIDDEN:
        args += ["--hidden-import", h]
    print("=" * 60)
    print("构建：浏览器桥接生图服务.exe")
    print("=" * 60)
    run(args)


def build_patcher():
    """补丁 exe：把 providers/*.ts 一起打进去，解压到 _MEIPASS/_providers。"""
    prov_dir = os.path.join(HERE, "providers")
    args = [
        os.path.join(HERE, "patcher.py"),
        "--name", "Toonflow配置补丁",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--distpath", os.path.join(HERE, "dist"),
        "--workpath", os.path.join(HERE, "build"),
        "--specpath", os.path.join(HERE, "build"),
        # provider 源文件必须随包带走，否则目标机器上没有 providers 目录
        "--add-data", "%s%s_providers" % (prov_dir, os.pathsep),
    ] + ICON_ARG
    print("=" * 60)
    print("构建：Toonflow配置补丁.exe")
    print("=" * 60)
    run(args)


if __name__ == "__main__":
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not only or "bridge" in only:
        build_bridge()
    if not only or "patcher" in only:
        build_patcher()
    print("\n完成。产物在：", os.path.join(HERE, "dist"))
