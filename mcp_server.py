# -*- coding: utf-8 -*-
"""Storyboard MCP Server —— 文案 → 分镜视频 全链路工具集。

跨对话 / 跨 agent 可用：任何 MCP 客户端连上本 server 即可直接调用，
无需读文档、无需自己写脚本。

暴露的工具
----------
- storyboard_health        检查豆包/千问通道是否就绪
- gen_character            生成角色四视图（单张拼版）
- gen_scene                生成场景图
- gen_video                生成单段视频（豆包优先，失败自动切千问）
- gen_storyboard           一键跑完整分镜：角色图 + 场景图 + N 段视频
- job_status               查长任务进度
- job_list                 列出所有任务

⚠️ 长任务（视频生成 2-3 分钟）用 job 模式：提交后立刻返回 job_id，
   再用 job_status 轮询。避免 MCP 请求超时。

启动（stdio）：
    C:/Users/Administrator/AppData/Local/Programs/Python/Python312/python.exe C:/doubao-bridge/mcp_server.py
"""
import json
import os
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.mcpserver import MCPServer

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "storyboard_out")
os.makedirs(OUT_DIR, exist_ok=True)

# 延迟导入：避免 server 启动时就把浏览器驱动全加载（启动更快、更抗错）
_MODS = {}


def _mods():
    if not _MODS:
        import storyboard as SB
        import doubao_cdp_driver as DIMG
        import doubao_video_driver as DVID
        import qianwen_driver as QW
        _MODS.update({"SB": SB, "DIMG": DIMG, "DVID": DVID, "QW": QW})
    return _MODS


# ------------------------------------------------------------------ job 管理

_JOBS = {}
_JOBS_LOCK = threading.Lock()
_JOB_SEQ = [0]


def _new_job(kind, desc):
    with _JOBS_LOCK:
        _JOB_SEQ[0] += 1
        jid = "job_%d_%s" % (_JOB_SEQ[0], time.strftime("%H%M%S"))
        _JOBS[jid] = {
            "id": jid,
            "kind": kind,
            "desc": desc,
            "status": "running",     # running / done / failed
            "progress": [],
            "result": None,
            "error": None,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed": 0,
        }
        return jid


def _job_log(jid, msg):
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if j is not None:
            j["progress"].append("[%s] %s" % (time.strftime("%H:%M:%S"), msg))
            if len(j["progress"]) > 60:
                j["progress"] = j["progress"][-60:]


def _job_finish(jid, result=None, error=None):
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if j is None:
            return
        j["status"] = "done" if error is None else "failed"
        j["result"] = result
        j["error"] = error


def _run_async(jid, fn):
    """在后台线程跑 fn(jid)，异常写进 job。"""
    def _wrap():
        t0 = time.time()
        try:
            res = fn(jid)
            _job_finish(jid, result=res)
        except Exception as e:  # noqa: BLE001
            _job_finish(jid, error="%s: %s" % (type(e).__name__, e))
            _job_log(jid, "失败：" + str(e)[:200])
            traceback.print_exc()
        finally:
            with _JOBS_LOCK:
                if jid in _JOBS:
                    _JOBS[jid]["elapsed"] = round(time.time() - t0, 1)

    th = threading.Thread(target=_wrap, daemon=True)
    th.start()
    return th


# ------------------------------------------------------------------ 视频引擎选择

_DOUBAO_DEAD = {"flag": False, "reason": "", "ts": 0}


def _doubao_dead():
    """豆包是否已被判定不可用（额度用尽等），10 分钟内不再尝试。"""
    if not _DOUBAO_DEAD["flag"]:
        return False
    if time.time() - _DOUBAO_DEAD["ts"] > 600:
        _DOUBAO_DEAD["flag"] = False
        return False
    return True


def _mark_doubao_dead(reason):
    _DOUBAO_DEAD["flag"] = True
    _DOUBAO_DEAD["reason"] = reason
    _DOUBAO_DEAD["ts"] = time.time()


_QUOTA_HINTS = ("额度", "次数已用完", "已用完", "会员专享", "订阅会员", "不足")


def _gen_video_one(jid, prompt, refs, duration, ratio, model, engine):
    """生成单段视频，返回 (path, meta)。engine: auto/doubao/qianwen"""
    m = _mods()
    errors = []

    def try_doubao():
        if engine not in ("auto", "doubao"):
            return None
        if _doubao_dead():
            _job_log(jid, "豆包：已标记不可用（%s），跳过" % _DOUBAO_DEAD["reason"][:60])
            return None
        _job_log(jid, "豆包：开始生成（%s, %ds, %s）" % (model, duration, ratio))
        outs = m["DVID"].generate_video(prompt, refs=refs, duration=duration,
                                       ratio=ratio, model=model,
                                       log=lambda *a: _job_log(jid, "  " + " ".join(map(str, a))))
        if not outs:
            raise RuntimeError("豆包未产出视频")
        data, _ext = outs[0]
        path = os.path.join(OUT_DIR, "shot_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))
        with open(path, "wb") as f:
            f.write(data)
        _job_log(jid, "豆包：完成 %.2f MB" % (len(data) / 1048576.0))
        return path, {"engine": "doubao", "model": model,
                      "size_bytes": len(data)}

    def try_qianwen():
        if engine not in ("auto", "qianwen"):
            return None
        _job_log(jid, "千问：开始生成（HappyHorse, %ds, %s）" % (duration, ratio))
        path, meta = m["QW"].generate_video(
            prompt, refs=refs, duration=duration, ratio=ratio,
            log=lambda *a: _job_log(jid, "  " + " ".join(map(str, a))))
        _job_log(jid, "千问：完成 %.2f MB" % (meta["size_bytes"] / 1048576.0))
        return path, meta

    # 先豆包
    try:
        r = try_doubao()
        if r:
            return r
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        errors.append("doubao: " + msg[:160])
        if any(k in msg for k in _QUOTA_HINTS):
            _mark_doubao_dead(msg)
            _job_log(jid, "豆包：判定额度/权限不可用 → 切千问")
        else:
            _job_log(jid, "豆包失败（非额度原因）：%s" % msg[:120])

    # 再千问
    try:
        r = try_qianwen()
        if r:
            return r
    except Exception as e:  # noqa: BLE001
        errors.append("qianwen: " + str(e)[:160])
        _job_log(jid, "千问失败：%s" % str(e)[:120])

    raise RuntimeError("所有引擎都失败 | " + " || ".join(errors))


# ------------------------------------------------------------------ 工具实现

def _do_character(jid, desc, ratio="9:16"):
    m = _mods()
    _job_log(jid, "开始生成角色四视图")
    prompt = m["SB"].CHARACTER_TEMPLATE.format(desc=desc)
    urls, tab, _all = m["SB"]._gen_image_multitab(
        prompt, ratio=ratio, log=lambda *a: _job_log(jid, "  " + " ".join(map(str, a))))
    path = m["SB"]._dl(urls, "character_%s" % time.strftime("%Y%m%d_%H%M%S"), tab=tab)
    _job_log(jid, "角色图完成：%s" % os.path.basename(path))
    return {"file": path, "kind": "character"}


def _do_scene(jid, desc, ratio="9:16"):
    m = _mods()
    _job_log(jid, "开始生成场景图")
    prompt = m["SB"].SCENE_TEMPLATE.format(desc=desc)
    urls, tab, _all = m["SB"]._gen_image_multitab(
        prompt, ratio=ratio, log=lambda *a: _job_log(jid, "  " + " ".join(map(str, a))))
    path = m["SB"]._dl(urls, "scene_%s" % time.strftime("%Y%m%d_%H%M%S"), tab=tab)
    _job_log(jid, "场景图完成：%s" % os.path.basename(path))
    return {"file": path, "kind": "scene"}


# ------------------------------------------------------------------ MCP 工具

server = MCPServer(
    name="storyboard",
    instructions=(
        "文案 → 分镜视频 全链路工具集（走已登录的夸克浏览器，不消耗 API 额度）。\n"
        "典型用法：\n"
        "1. gen_character 生成角色四视图（单张图，4 个角度）\n"
        "2. gen_scene 生成场景图\n"
        "3. gen_video 用「角色图 + 场景图 + 分镜提示词」生成视频；\n"
        "   视频引擎默认 auto = 先豆包，豆包额度用尽自动切千问。\n"
        "4. gen_storyboard 一键跑完整链路（含 1-4 段视频）。\n"
        "⚠️ 生图约 20-60 秒、生视频每段 2-3 分钟，这些工具都是**异步 job**：\n"
        "   立即返回 job_id，用 job_status 轮询直到 status=done。\n"
        "   提示词里可用「第1张图/第2张图」指代角色图和场景图。"
    ),
)


def storyboard_health() -> str:
    """检查豆包生图/生视频、千问视频通道是否就绪。返回 JSON。"""
    try:
        m = _mods()
        out = {
            "doubao_image": m["DIMG"].ready(),
            "doubao_video": m["DVID"].ready(),
            "qianwen": m["QW"].ready(),
        }
        out["doubao_marked_dead"] = _doubao_dead()
        if _DOUBAO_DEAD["reason"]:
            out["doubao_dead_reason"] = _DOUBAO_DEAD["reason"][:200]
        return json.dumps(out, ensure_ascii=False, indent=2)
    except Exception as e:  # noqa: BLE001
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def gen_character(description: str, ratio: str = "9:16") -> str:
    """生成角色四视图（单张拼版：半身特写 + 正面/侧面/背面三视图）。

    参数
    ----
    description : 角色描述（越具体越好：年龄、服装、发型、气质、风格）
    ratio       : 画面比例，默认 9:16

    返回 JSON：{job_id, status, hint}，用 job_status(job_id) 轮询结果。
    """
    jid = _new_job("character", description[:60])
    _run_async(jid, lambda j: _do_character(j, description, ratio))
    return json.dumps({"job_id": jid, "status": "running",
                       "hint": "约 20-60 秒，用 job_status 查询"},
                      ensure_ascii=False)


def gen_scene(description: str, ratio: str = "9:16") -> str:
    """生成场景图（电影感概念图，无人物）。

    参数
    ----
    description : 场景描述（地点、时间、天气、氛围、光线）
    ratio       : 画面比例，默认 9:16

    返回 JSON：{job_id, status, hint}
    """
    jid = _new_job("scene", description[:60])
    _run_async(jid, lambda j: _do_scene(j, description, ratio))
    return json.dumps({"job_id": jid, "status": "running",
                       "hint": "约 20-60 秒，用 job_status 查询"},
                      ensure_ascii=False)


def gen_video(prompt: str, character_image: str = "", scene_image: str = "",
              duration: int = 5, ratio: str = "9:16",
              model: str = "Seedance 2.0 Mini", engine: str = "auto") -> str:
    """生成单段视频（图生视频）。

    参数
    ----
    prompt          : 分镜提示词（动作/运镜/氛围）
    character_image : 角色图本地绝对路径（可空，但至少需 1 张参考图）
    scene_image     : 场景图本地绝对路径
    duration        : 时长秒数，默认 5（豆包支持 5/10；千问 2/5/15/45）
    ratio           : 比例，默认 9:16
    model           : 豆包模型名，默认 Seedance 2.0 Mini
    engine          : auto（默认，豆包优先→千问）/ doubao / qianwen

    返回 JSON：{job_id, status}，用 job_status 轮询。
    """
    refs = [p for p in (character_image, scene_image) if p and os.path.exists(p)]
    if not refs:
        return json.dumps({"error": "至少需要 1 张参考图（character_image 或 scene_image）",
                           "given": {"character_image": character_image,
                                     "scene_image": scene_image}},
                          ensure_ascii=False)
    jid = _new_job("video", prompt[:60])
    _run_async(jid, lambda j: dict(zip(("file", "meta"),
                                       _gen_video_one(j, prompt, refs, duration,
                                                      ratio, model, engine))))
    return json.dumps({"job_id": jid, "status": "running",
                       "hint": "每段约 2-3 分钟，用 job_status 查询"},
                      ensure_ascii=False)


def gen_storyboard(script: str, shots: str, duration: int = 5,
                   ratio: str = "9:16", engine: str = "auto",
                   character_image: str = "", scene_image: str = "") -> str:
    """一键跑完整分镜：角色四视图 + 场景图 + N 段视频。

    参数
    ----
    script  : 完整文案/故事（用于推导角色与场景）
    shots   : 分镜提示词，多段用 || 分隔，例如 "镜头1…||镜头2…"
    duration: 每段时长秒数，默认 5
    ratio   : 比例，默认 9:16
    engine  : auto / doubao / qianwen
    character_image / scene_image : 可复用已有的角色图/场景图（传了就跳过生成）

    返回 JSON：{job_id, status}，用 job_status 轮询（可能耗时 5-10 分钟）。
    """
    segs = [s.strip() for s in (shots or "").split("||") if s.strip()]
    if not segs:
        return json.dumps({"error": "shots 不能为空，多段用 || 分隔"}, ensure_ascii=False)
    jid = _new_job("storyboard", "%d 段" % len(segs))

    def _work(j):
        m = _mods()
        res = {"character": character_image or None,
               "scene": scene_image or None,
               "videos": []}

        # Step1 角色图
        if not res["character"]:
            _job_log(j, "== Step1 角色四视图 ==")
            r = _do_character(j, script, ratio)
            res["character"] = r["file"]
        else:
            _job_log(j, "复用已有角色图：%s" % os.path.basename(character_image))

        # Step2 场景图
        if not res["scene"]:
            _job_log(j, "== Step2 场景图 ==")
            r = _do_scene(j, script, ratio)
            res["scene"] = r["file"]
        else:
            _job_log(j, "复用已有场景图：%s" % os.path.basename(scene_image))

        # Step3 视频
        refs = [p for p in (res["character"], res["scene"]) if p and os.path.exists(p)]
        for idx, seg in enumerate(segs, 1):
            _job_log(j, "== Step3 视频 %d/%d ==" % (idx, len(segs)))
            pr = seg
            if "第1张图" not in pr and "第2张图" not in pr and len(refs) >= 2:
                pr = seg + "（参考第1张图的人物与第2张图的场景）"
            path, meta = _gen_video_one(j, pr, refs, duration, ratio,
                                        "Seedance 2.0 Mini", engine)
            res["videos"].append({"file": path, "meta": meta,
                                  "prompt": seg})
        return res

    _run_async(jid, _work)
    return json.dumps({"job_id": jid, "status": "running",
                       "segments": len(segs),
                       "hint": "含 %d 段视频，约 5-10 分钟，用 job_status 查询" % len(segs)},
                      ensure_ascii=False)


def job_status(job_id: str) -> str:
    """查询任务进度与结果。

    参数
    ----
    job_id : gen_character / gen_scene / gen_video / gen_storyboard 返回的 id

    返回 JSON：{id, kind, status(running/done/failed), progress[], result, error, elapsed}
    """
    with _JOBS_LOCK:
        j = _JOBS.get(job_id)
        if j is None:
            return json.dumps({"error": "job 不存在: %s" % job_id,
                               "available": list(_JOBS.keys())[-10:]},
                              ensure_ascii=False)
        snap = dict(j)
        snap["progress"] = list(j["progress"])
    return json.dumps(snap, ensure_ascii=False, indent=2)


def job_list() -> str:
    """列出所有任务（最近的在后）。返回 JSON 数组。"""
    with _JOBS_LOCK:
        out = [{"id": j["id"], "kind": j["kind"], "status": j["status"],
                "desc": j["desc"], "elapsed": j["elapsed"]}
               for j in _JOBS.values()]
    return json.dumps(out, ensure_ascii=False, indent=2)


def list_outputs(limit: int = 20) -> str:
    """列出已产出的文件（角色图/场景图/视频），按时间倒序。"""
    try:
        files = []
        for fn in os.listdir(OUT_DIR):
            if not fn.lower().endswith((".png", ".jpg", ".jpeg", ".mp4")):
                continue
            p = os.path.join(OUT_DIR, fn)
            st = os.stat(p)
            files.append({"file": p, "name": fn,
                          "size_mb": round(st.st_size / 1048576.0, 2),
                          "mtime": time.strftime("%Y-%m-%d %H:%M:%S",
                                                 time.localtime(st.st_mtime))})
        files.sort(key=lambda x: x["mtime"], reverse=True)
        return json.dumps(files[:max(1, limit)], ensure_ascii=False, indent=2)
    except Exception as e:  # noqa: BLE001
        return json.dumps({"error": str(e)}, ensure_ascii=False)


# 注册工具
server.add_tool(storyboard_health, name="storyboard_health",
                description="检查豆包生图/生视频、千问视频通道是否就绪")
server.add_tool(gen_character, name="gen_character",
                description="生成角色四视图拼版图（异步 job，返回 job_id）")
server.add_tool(gen_scene, name="gen_scene",
                description="生成场景图（异步 job，返回 job_id）")
server.add_tool(gen_video, name="gen_video",
                description="生成单段图生视频，豆包优先、失败自动切千问（异步 job）")
server.add_tool(gen_storyboard, name="gen_storyboard",
                description="一键跑完整分镜：角色图+场景图+N段视频（异步 job）")
server.add_tool(job_status, name="job_status",
                description="查询任务进度与结果")
server.add_tool(job_list, name="job_list",
                description="列出所有任务")
server.add_tool(list_outputs, name="list_outputs",
                description="列出已产出的图片和视频文件")


if __name__ == "__main__":
    server.run(transport="stdio")
