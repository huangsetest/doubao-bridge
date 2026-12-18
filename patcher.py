#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
浏览器桥接生图服务 —— Toonflow 配置打补丁程序

作用：把「浏览器桥接生图服务」(默认 http://127.0.0.1:8095) 接入 Toonflow，
让 Toonflow 的画布节点能直接用豆包/千问/元宝/即梦等网页版出图出视频。

做两件事：
  1) 复制 provider 定义文件（providers/*.ts）到 Toonflow 的 data/providers/
  2) 在 settings.json 里登记 customProvider + mediaProviderConfigs
     （已存在则更新，不存在则新增；绝不动用户已有的其它 provider）

安全：
  - 改配置前自动备份 settings.json（带时间戳）
  - 只增改自己的条目，其余键原样保留
  - 找不到 Toonflow 目录时不会乱写，会提示手动选择

用法：
  双击运行（图形界面）      BrowserBridgePatcher.exe
  命令行                    BrowserBridgePatcher.exe --cli [--dry-run]
"""

import json
import os
import shutil
import sys
import time

APP_NAME = "浏览器桥接生图服务"
BRIDGE_URL = "http://127.0.0.1:8095"
# ⚠️ 两个 id 是不同的东西，别混：
#   PROVIDER_ID      = settings.customProviders 里的条目 id（LLM 聊天供应商）
#   MEDIA_PROVIDER_ID= providers/doubao.ts 里 export default { id: "doubao" }，
#                      mediaProviderConfigs 用它当键存 baseUrl
PROVIDER_ID = "doubao-web"
MEDIA_PROVIDER_ID = "doubao"
PROVIDER_LABEL = "浏览器桥接生图服务"

# Toonflow data 目录候选（按优先级）
_DATA_CANDIDATES = [
    os.path.expandvars(r"%LOCALAPPDATA%\local.toonflow.desktop\stable\data"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\toonflow\resources\data"),
    os.path.expandvars(r"%APPDATA%\toonflow\data"),
]


def find_toonflow_data():
    """返回 (path, None) 或 (None, 原因)。"""
    env = os.environ.get("TOONFLOW_DATA", "")
    if env:
        if os.path.isdir(env):
            return env, None
        return None, "环境变量 TOONFLOW_DATA 指向的目录不存在：%s" % env
    for p in _DATA_CANDIDATES:
        if p and os.path.isdir(p):
            return p, None
    return None, ("没找到 Toonflow 数据目录。\n\n"
                  "请先安装并至少启动一次 Toonflow，\n"
                  "或手动选择它的 data 目录（里面有 settings.json）。")


def _app_dir():
    """源码运行 = 本文件目录；打包后 = exe 目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def find_providers_src():
    """provider 源目录：优先 exe 同级的 providers/，其次打包内置的 _providers/。"""
    here = _app_dir()
    for c in (os.path.join(here, "providers"),
              os.path.join(getattr(sys, "_MEIPASS", ""), "_providers")):
        if os.path.isdir(c):
            return c
    return None


# ───────────────────────── 核心补丁逻辑 ─────────────────────────

def _provider_ids(src_dir):
    """从 providers/*.ts 里提取 export default 的 id（正则，不执行代码）。

    只挑「依赖本机桥接」的：这些文件里都带 127.0.0.1:8095 或 baseUrl 规则。
    纯官方 API 的 provider（reelbox 等）不写 mediaProviderConfigs，避免覆盖用户自己的 key。
    """
    import re
    ids = []
    for f in os.listdir(src_dir):
        if not f.endswith(".ts"):
            continue
        p = os.path.join(src_dir, f)
        try:
            s = open(p, "r", encoding="utf-8").read()
        except Exception:  # noqa: BLE001
            continue
        if "127.0.0.1:8095" not in s:
            continue
        m = re.search(r'export\s+default\s*\{[^}]*?id:\s*"([^"]+)"', s, re.S)
        if m:
            ids.append(m.group(1))
    return ids


def patch_settings(data_dir, dry_run=False, log=print):
    """改 settings.json。返回 (ok, 说明)。"""
    sp = os.path.join(data_dir, "settings.json")
    if not os.path.isfile(sp):
        return False, "settings.json 不存在：%s\n请先启动一次 Toonflow 再打补丁。" % sp

    try:
        with open(sp, "r", encoding="utf-8") as f:
            raw = f.read()
        cfg = json.loads(raw)
    except Exception as e:  # noqa: BLE001
        return False, "读取 settings.json 失败：%s" % e

    settings = cfg.setdefault("settings", {})

    # ① customProviders：按 id 找到并更新，找不到就追加
    provs = settings.setdefault("customProviders", [])
    if not isinstance(provs, list):
        return False, "settings.customProviders 格式异常（不是列表），已中止以免破坏配置。"

    entry = {
        "id": PROVIDER_ID,
        "label": PROVIDER_LABEL,
        "icon": "",
        "version": "2.1.0",
        "apiUrl": BRIDGE_URL + "/v1",
        "protocol": "openai-completions",
        "models": [{"id": "doubao-web", "label": "豆包（网页版·免 API）"}],
        "apiKey": "doubao-local",
    }
    hit = next((p for p in provs if isinstance(p, dict) and p.get("id") == PROVIDER_ID), None)
    if hit:
        # 保留用户可能自定义的 icon
        entry["icon"] = hit.get("icon", "")
        hit.update(entry)
        log("  customProviders：已更新 %s" % PROVIDER_ID)
    else:
        provs.append(entry)
        log("  customProviders：已新增 %s" % PROVIDER_ID)

    # ② mediaProviderConfigs：媒体节点用的 baseUrl
    mpc = settings.setdefault("mediaProviderConfigs", {})
    if not isinstance(mpc, dict):
        return False, "settings.mediaProviderConfigs 格式异常，已中止。"
    src = find_providers_src()
    ids = _provider_ids(src) if src else [MEDIA_PROVIDER_ID]
    if MEDIA_PROVIDER_ID not in ids:
        ids.insert(0, MEDIA_PROVIDER_ID)
    for pid in ids:
        mpc[pid] = {"baseUrl": BRIDGE_URL}
    log("  mediaProviderConfigs：%d 个媒体 provider -> %s" % (len(ids), BRIDGE_URL))

    if dry_run:
        return True, "（试运行，未写入）"

    # ③ 备份后写入
    bak = sp + ".bak-bridge-%s" % time.strftime("%Y%m%d-%H%M%S")
    try:
        shutil.copy2(sp, bak)
        log("  已备份：%s" % os.path.basename(bak))
    except Exception as e:  # noqa: BLE001
        log("  ⚠ 备份失败（继续写入）：%s" % e)

    tmp = sp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, sp)   # 原子替换，避免写一半断电
    return True, "配置已写入"


def copy_providers(data_dir, dry_run=False, log=print):
    """把 providers/*.ts 复制到 Toonflow。"""
    src = find_providers_src()
    if not src:
        return False, "找不到 provider 源目录（providers/）。请把 exe 和 providers 文件夹放同一目录。"
    dst = os.path.join(data_dir, "providers")
    os.makedirs(dst, exist_ok=True)

    files = [f for f in os.listdir(src) if f.endswith(".ts")]
    if not files:
        return False, "provider 源目录里没有 .ts 文件：%s" % src

    n = 0
    for f in files:
        s, d = os.path.join(src, f), os.path.join(dst, f)
        if dry_run:
            n += 1
            continue
        # 已存在且内容一致就跳过；内容不同则先备份
        if os.path.isfile(d):
            try:
                if open(s, "rb").read() == open(d, "rb").read():
                    continue
            except Exception:  # noqa: BLE001
                pass
            shutil.copy2(d, d + ".bak-bridge")
        shutil.copy2(s, d)
        n += 1
    log("  providers：复制/更新 %d 个文件 -> %s" % (n, dst))
    return True, "已复制 %d 个 provider" % n


def apply_all(data_dir, dry_run=False, log=print):
    ok1, m1 = copy_providers(data_dir, dry_run, log)
    ok2, m2 = patch_settings(data_dir, dry_run, log)
    return (ok1 and ok2), "\n".join([m1, m2])


def bridge_alive(timeout=2):
    import urllib.request
    try:
        with urllib.request.urlopen(BRIDGE_URL + "/health", timeout=timeout) as r:
            return b'"ok"' in r.read(200)
    except Exception:  # noqa: BLE001
        return False


# ───────────────────────── CLI ─────────────────────────

def cli():
    dry = "--dry-run" in sys.argv
    data, why = find_toonflow_data()
    if not data:
        print("[FAIL]", why)
        return 2
    print("Toonflow data:", data)
    print("桥接服务在线:", bridge_alive())
    ok, msg = apply_all(data, dry_run=dry)
    print(("[OK] " if ok else "[FAIL] ") + msg)
    return 0 if ok else 1


def main_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(APP_NAME + " · Toonflow 配置补丁")
    root.geometry("620x420")
    root.configure(bg="#f7f8fa")

    tk.Label(root, text="一键把桥接服务接入 Toonflow",
             font=("Microsoft YaHei", 14, "bold"), bg="#f7f8fa").pack(pady=(16, 4))
    tk.Label(root, text="会自动备份 settings.json，只增改本服务的条目，不影响你已有的配置。",
             font=("Microsoft YaHei", 9), fg="#666", bg="#f7f8fa").pack()

    box = tk.Frame(root, bg="#f7f8fa")
    box.pack(fill="x", padx=20, pady=12)
    tk.Label(box, text="Toonflow 数据目录：", bg="#f7f8fa").pack(anchor="w")
    var = tk.StringVar()
    d, _ = find_toonflow_data()
    var.set(d or "")
    ent = tk.Entry(box, textvariable=var, width=72)
    ent.pack(side="left", fill="x", expand=True, pady=4)

    def browse():
        p = filedialog.askdirectory(title="选择 Toonflow 的 data 目录（含 settings.json）")
        if p:
            var.set(p)

    tk.Button(box, text="浏览…", command=browse).pack(side="left", padx=4)

    out = tk.Text(root, height=12, bg="#fff", relief="flat", font=("Consolas", 9))
    out.pack(fill="both", expand=True, padx=20, pady=6)

    def log(s):
        out.insert("end", str(s) + "\n")
        out.see("end")
        root.update_idletasks()

    def do_patch():
        out.delete("1.0", "end")
        target = var.get().strip()
        if not target or not os.path.isdir(target):
            messagebox.showerror(APP_NAME, "请先选择正确的 Toonflow data 目录")
            return
        log("Toonflow data: %s" % target)
        log("桥接服务在线: %s" % ("是" if bridge_alive() else "否（请先启动桥接服务）"))
        ok, msg = apply_all(target, log=log)
        log("")
        log(("[完成] " if ok else "[失败] ") + msg)
        if ok:
            messagebox.showinfo(APP_NAME, "打补丁完成！\n\n重启 Toonflow 后在节点里选择"
                                          "「%s」即可。" % PROVIDER_LABEL)

    tk.Button(root, text="开始打补丁", command=do_patch,
              bg="#2563eb", fg="white", font=("Microsoft YaHei", 11, "bold"),
              relief="flat", padx=28, pady=6).pack(pady=(0, 14))

    log("检测到 Toonflow：%s" % (d or "未找到，请手动选择"))
    log("桥接服务地址：%s（在线：%s）" % (BRIDGE_URL, "是" if bridge_alive() else "否"))
    root.mainloop()


if __name__ == "__main__":
    if "--cli" in sys.argv or "--dry-run" in sys.argv:
        sys.exit(cli())
    main_gui()
