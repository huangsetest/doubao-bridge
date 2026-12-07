#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仙宫云 MiniMax H3 视频驱动 —— 经本机 8189 云桥转发到云端 RTX 4090。

链路：
    doubao-bridge(8095) → 本驱动 → 8189 云桥 → 仙宫云 4090 → 产物回写本地 ComfyUI/output/

要点（见 skill yunqiao-comfyui-video）：
  - 所有执行请求走 8189，绝不用 8188（本地 CPU 占位模型会报 Load VAE failed）。
  - 实例 stage=disconnected/provisioning 时先 fire-and-forget deploy，不等响应，
    避免客户端超时打断服务端状态机（会造成假售罄死循环）。
  - 以 bridge.log 的「产物已落盘 filename=...」marker 为准，不轮询 history。
  - MiniMax H3 音画同生，输出 mp4 自带 AAC 音轨，无需 Load Audio。
  - 释放策略由云桥 config.yaml 的 idle_timeout/idle_minutes:5 控制（空闲5分钟自动释放）。
"""
import http.client
import json
import mimetypes
import os
import time
import uuid
import urllib.request
import urllib.error

import cloud_bridge_manager as bridge_mgr

BRIDGE = "http://127.0.0.1:8189"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CLOUD_ROOT = r"C:\Users\Administrator\Downloads\云桥ComfyUI整合包v1.0"
LOG = os.environ.get("XIANGONGYUN_LOG", os.path.join(CLOUD_ROOT, "cloud-bridge", "logs", "bridge.log"))
OUTPUT_DIR = os.path.join(CLOUD_ROOT, "ComfyUI", "output", "video")

FL2VA = 'minimax_h3_fl2va_int8_convrot.safetensors'
TEXT_ENC = 'qwen3vl_32b_minimax_h3_int8_convrot.safetensors'
VIDEO_VAE = 'minimax_h3_video_vae_fp16.safetensors'
AUDIO_VAE = 'minimax_h3_audio_vae_fp32.safetensors'
LORA = 'minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors'


def _log(log, msg):
    if log:
        log("  仙宫云：" + str(msg))


def status():
    try:
        return json.load(urllib.request.urlopen(BRIDGE + "/bridge/api/status", timeout=6)).get("session", {})
    except Exception:
        return {}


def _post_fire_and_forget(path, body=b"{}"):
    """fire-and-forget：短超时 + Connection: close，避免打断服务端状态机。"""
    try:
        c = http.client.HTTPConnection("127.0.0.1", 8189, timeout=3)
        c.request("POST", path, body=body,
                  headers={"Content-Type": "application/json", "Connection": "close"})
        r = c.getresponse()
        r.read()
        return r.status
    except Exception:
        return None  # 超时预期，服务端仍在执行


def ensure_instance(log=None, timeout=900):
    """确保实例就绪；disconnected 时触发 deploy 并等到 comfy_base 有效。"""
    s = status()
    stage = s.get("stage")
    base = s.get("comfy_base")
    _log(log, "实例状态 stage=%s comfy_base=%s" % (stage, "OK" if base else "空"))
    if base:
        return True  # comfy_base 有效即可硬提交（stage 多为假象）
    if stage in ("disconnected", "released", "failed", ""):
        _log(log, "触发抢卡部署（fire-and-forget）")
        _post_fire_and_forget("/bridge/api/session/deploy")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(6)
        s = status()
        if s.get("comfy_base"):
            _log(log, "实例已就绪 stage=%s" % s.get("stage"))
            return True
        if s.get("stage") == "failed":
            _log(log, "实例失败：%s" % str(s.get("detail"))[:100])
            return False
    _log(log, "抢卡部署超时（%.0fs）" % timeout)
    return False


def upload_image(path, log=None):
    """multipart 上传本地图片到 8189，返回云端文件名供 LoadImage 引用。"""
    boundary = "----" + uuid.uuid4().hex
    fname = os.path.basename(path)
    ctype = mimetypes.guess_type(path)[0] or "image/jpeg"
    data = open(path, "rb").read()
    body = (("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\n"
             "Content-Type: %s\r\n\r\n" % (boundary, fname, ctype)).encode("utf-8")
            + data + ("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    req = urllib.request.Request(BRIDGE + "/upload/image", data=body,
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    resp = urllib.request.urlopen(req, timeout=60)
    result = json.loads(resp.read().decode("utf-8", "ignore"))
    name = result.get("name") or result.get("filename") or fname
    _log(log, "上传参考图 -> %s" % name)
    return name


def _node(cls, inputs):
    return {"class_type": cls, "inputs": dict(inputs)}


def build_workflow(image_name, prompt, seconds, prefix, seed,
                   resolution="480P", ratio="3:4", width=480, height=640):
    """MiniMax H3 首帧参考生视频 API 工作流（官方 Easy 模板的 API 格式）。"""
    return {
        '1': _node('MiniMaxH3EasyLoader', {'fl2va_model': FL2VA, 'ref2va_model': FL2VA,
                   'text_encoder': TEXT_ENC, 'video_vae': VIDEO_VAE, 'audio_vae': AUDIO_VAE}),
        '15': _node('LoadImage', {'image': image_name}),
        '2': _node('MiniMaxH3Easy', {
            'h3_bundle': ['1', 0], 'media': ['15', 0], 'mode': 'image', 'prompt': prompt,
            'resolution': resolution, 'aspect_ratio': ratio, 'width': width, 'height': height,
            'seconds': float(seconds), 'advanced': False, 'fps': 24.0,
            'keyframe_role': 'first', 'ref_image_size': 'match', 'reference_mention_mode': 'index',
            'prompt_optimizer_settings': False, 'prompt_optimizer_scene_guide': 'none'}),
        '24': _node('LoraLoaderModelOnly', {'model': ['2', 0], 'lora_name': LORA, 'strength_model': 1.0}),
        '34': _node('ModelAttentionBackend', {'model': ['24', 0], 'attention': 'comfy kitchen attention'}),
        '13': _node('MiniMaxH3EasyOutput', {'h3_context': ['2', 1]}),
        '4': _node('BasicGuider', {'model': ['34', 0], 'conditioning': ['13', 0]}),
        '5': _node('BasicScheduler', {'model': ['34', 0], 'scheduler': 'simple', 'steps': 8, 'denoise': 1.0}),
        '7': _node('KSamplerSelect', {'sampler_name': 'euler'}),
        '6': _node('RandomNoise', {'noise_seed': seed}),
        '8': _node('SamplerCustomAdvanced', {'noise': ['6', 0], 'guider': ['4', 0],
                   'sampler': ['7', 0], 'sigmas': ['5', 0], 'latent_image': ['13', 1]}),
        '9': _node('VAEDecode', {'samples': ['8', 0], 'vae': ['13', 2]}),
        '10': _node('VAEDecodeAudio', {'samples': ['8', 1], 'vae': ['13', 3]}),
        '11': _node('CreateVideo', {'images': ['9', 0], 'audio': ['10', 0], 'fps': ['13', 4]}),
        '12': _node('SaveVideo', {'video': ['11', 0], 'filename_prefix': 'video/' + prefix, 'format': 'auto'}),
        '25': _node('RAMCleanup', {'anything': ['11', 0], 'clean_file_cache': True,
                  'clean_processes': True, 'clean_dlls': True, 'retry_times': 3}),
    }


def submit(workflow, log=None, retries=10):
    payload = json.dumps({"prompt": workflow, "client_id": "xg-" + str(int(time.time()))}).encode("utf-8")
    for _ in range(retries):
        try:
            req = urllib.request.Request(BRIDGE + "/prompt", data=payload,
                                         headers={"Content-Type": "application/json"})
            resp = urllib.request.urlopen(req, timeout=20)
            body = resp.read().decode("utf-8", "ignore")
            _log(log, "提交 -> %s %s" % (resp.status, body[:160]))
            if resp.status == 200:
                return True
        except urllib.error.HTTPError as e:
            _log(log, "HTTP %s %s" % (e.code, e.read().decode("utf-8", "ignore")[:160]))
        except Exception as e:
            _log(log, "提交异常 %s %s" % (type(e).__name__, str(e)[:120]))
        time.sleep(4)
    return False


def _log_offset():
    try:
        return os.path.getsize(LOG) if os.path.exists(LOG) else 0
    except Exception:
        return 0


def wait_landed(prefix, timeout=900, log=None, offset=0):
    """等 bridge.log 出现该 prefix 的落盘 marker，返回产物绝对路径。"""
    _log(log, "等待落盘（marker: %s）" % prefix)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with open(LOG, "rb") as f:
                if offset:
                    f.seek(offset)
                text = f.read().decode("utf-8", "ignore")
            for line in text.splitlines():
                if prefix in line and ("落盘" in line or "save" in line.lower()):
                    # 从日志行解析本地产物路径
                    path = None
                    if "local=" in line:
                        path = line.split("local=", 1)[1].strip().strip('"')
                    if not path or not os.path.exists(path):
                        path = os.path.join(OUTPUT_DIR, prefix + "_00001_.mp4")
                    _log(log, "产物落盘 %s" % path)
                    return path if os.path.exists(path) else None
        except Exception:
            pass
        s = status()
        if s.get("stage") == "failed":
            _log(log, "实例失败：%s" % str(s.get("detail"))[:120])
            return None
        time.sleep(8)
    _log(log, "落盘超时（%.0fs）" % timeout)
    return None


def generate_video(prompt, refs=None, duration=5, ratio="3:4", resolution="480P",
                   timeout=900, log=None):
    """生成视频，返回 [(mp3/mp4 字节, "mp4")]。供 bridge 的 _video_urls 消费。"""
    prompt = (prompt or "").strip()
    if not prompt:
        raise RuntimeError("仙宫云：提示词不能为空")
    seconds = max(0.2, min(30.0, float(duration or 5)))
    # 懒启动：只有真正要生成时才拉起 8189 云桥（平时豆包桥一个服务即可）
    if not bridge_mgr.ensure(log=log):
        raise RuntimeError("仙宫云云桥(8189)启动失败")
    if not ensure_instance(log=log, timeout=min(timeout, 900)):
        raise RuntimeError("仙宫云实例未就绪（抢卡/部署失败）")

    prefix = "xg_" + uuid.uuid4().hex[:8]
    offset = _log_offset()
    image_name = "ComfyUI_temp_anoxe_00001_.png"  # 无图时的占位（云端镜像内置）
    if refs:
        image_name = upload_image(refs[0], log=log)

    # 480P 默认 480x640（3:4）；按 ratio 简单推导
    w, h = 480, 640
    if ratio == "16:9":
        w, h = 640, 360
    elif ratio == "9:16":
        w, h = 360, 640
    elif ratio == "1:1":
        w, h = 512, 512

    wf = build_workflow(image_name, prompt, seconds, prefix,
                        int(time.time()) % 10**12, resolution, ratio, w, h)
    if not submit(wf, log=log):
        raise RuntimeError("仙宫云：提交工作流失败（8189 /prompt）")
    path = wait_landed(prefix, timeout=timeout, log=log, offset=offset)
    if not path:
        raise RuntimeError("仙宫云：产物落盘超时或实例失败")
    return [(open(path, "rb").read(), "mp4")]


def ready():
    """给 /v1/engines 探活用。只读，绝不触发云桥懒启动。"""
    mgr = bridge_mgr.ready()
    out = {"managed": mgr.get("managed"), "bridge": mgr.get("healthy"),
           "exe_found": mgr.get("exe_found")}
    if mgr.get("healthy"):
        try:
            s = status()
            out.update({"stage": s.get("stage"),
                        "comfy_base": bool(s.get("comfy_base")),
                        "release": s.get("release_strategy")})
        except Exception as e:
            out["error"] = str(e)
    return out
