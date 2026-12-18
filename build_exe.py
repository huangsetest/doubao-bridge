# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 打包配置：浏览器桥接生图服务

一次产出两个 exe：
  dist/BrowserBridge.exe     —— GUI 面板 + 内置桥接服务（--bridge 参数走无界面模式）
  dist/ToonflowPatcher.exe   —— 一键把桥接接入 Toonflow

⚠️ exe 名必须用 ASCII：
   GitHub Release 上传中文名的资产会被**静默转义**（浏览器桥接生图服务.exe → default.exe），
   不报错但名字全乱。所以这里直接产出 ASCII 名，中文名只在本地复制一份。

用法：
  pip install pyinstaller
  python build_exe.py
"""

import os
import shutil
import sys
from PyInstaller.__main__ import run

HERE = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(HERE, "bridge.ico")
ICON_ARG = ["--icon", ICON] if os.path.exists(ICON) else []

# 打包名（ASCII）→ 本地中文别名
EXE_BRIDGE = "BrowserBridge"
EXE_PATCHER = "ToonflowPatcher"
ALIAS_BRIDGE = "浏览器桥接生图服务"
ALIAS_PATCHER = "Toonflow配置补丁"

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
        "--name", EXE_BRIDGE,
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
    print("构建：%s.exe" % EXE_BRIDGE)
    print("=" * 60)
    run(args)


def build_patcher():
    """补丁 exe：把 providers/*.ts 一起打进去，解压到 _MEIPASS/_providers。"""
    prov_dir = os.path.join(HERE, "providers")
    args = [
        os.path.join(HERE, "patcher.py"),
        "--name", EXE_PATCHER,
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
    print("构建：%s.exe" % EXE_PATCHER)
    print("=" * 60)
    run(args)


def make_aliases():
    """本地额外复制一份中文名，方便自己双击；上传 Release 只用 ASCII 名。"""
    dist = os.path.join(HERE, "dist")
    for ascii_name, alias in ((EXE_BRIDGE, ALIAS_BRIDGE), (EXE_PATCHER, ALIAS_PATCHER)):
        src = os.path.join(dist, ascii_name + ".exe")
        dst = os.path.join(dist, alias + ".exe")
        if os.path.exists(src):
            shutil.copy2(src, dst)
            print("别名：%s.exe" % alias)


if __name__ == "__main__":
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not only or "bridge" in only:
        build_bridge()
    if not only or "patcher" in only:
        build_patcher()
    make_aliases()
    print("\n完成。产物在：", os.path.join(HERE, "dist"))
    print("上传 Release 用 ASCII 名：%s.exe / %s.exe" % (EXE_BRIDGE, EXE_PATCHER))
