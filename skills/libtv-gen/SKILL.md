---
name: libtv-gen
description: Generate images and videos on LibTV (libtv.com) through the local doubao-bridge at 127.0.0.1:8095, including image-to-video (图生视频), image-to-image (图生图), text-to-image/video, checking LibTV readiness and credits, and adding or debugging a LibTV model. Use when the user mentions LibTV, libtv-image, libtv-video, 图生视频, 图生图, 桥接生图/生视频, or asks why LibTV generation failed.
agent_created: true
---

# LibTV 生图 / 生视频（本机桥接）

LibTV 的所有生成能力都走本机桥接 **`http://127.0.0.1:8095`**，桥接再驱动 Chrome（CDP 9222）
操作 `libtv.com` 的**对话创作**页面。**不要**直接写 CDP 脚本重造这套流程，也不要碰画布。

## 开工前：两件事必须先确认

```bash
python scripts/libtv.py health
```

1. 桥接活着（返回 `{"ok": true, ...}`）。没活就双击「BrowserBridge.exe」面板，
   或跑 `C:\doubao-bridge\start-bridge.cmd`，再查一次。
2. `libtv` 那行 `logged_in` 为 `true`。为 `false` 时先在 Chrome 打开 `https://www.libtv.com/`
   登录，再重试。

余额不足时 LibTV 不报错，而是弹会员购买浮层，桥接会转成一句
「LibTV 积分不足」——看到这句就是没积分了，别反复重试。

## 出图

```bash
# 文生图
python scripts/libtv.py image --prompt "雨夜霓虹街道，电影感" --out ./out

# 图生图（--ref 可给多次，最多 3 张）
python scripts/libtv.py image --prompt "改成水彩插画风格" --ref 角色设定.png --out ./out
```

默认模型 Seedream 5.5、2K，不附图 5 积分 / 附图 6 积分，约 80 秒。
**图片生成没有「图生图」开关，附图就是图生图。**

## 出视频

```bash
# 文生视频
python scripts/libtv.py video --prompt "海边漫步，电影感光影" --out ./out

# 图生视频（推荐：给 1 张首帧/参考图）
python scripts/libtv.py video --prompt "参考图中角色，站在古着店门口，缓缓转身" --ref 角色.png --out ./out
```

默认 H3-Highspeed（35 积分，5s / 720P），约 1 分钟。

## 直接用 HTTP（需要接别的程序时）

```bash
curl -s http://127.0.0.1:8095/v1/models            # 看模型 id
curl -s -X POST http://127.0.0.1:8095/v1/images/generations \
  -H "Content-Type: application/json" \
  -d '{"model":"libtv-image","prompt":"水彩插画，古着店门口","images":["data:image/png;base64,..."]}'
```

两个端点都返回 `{"data":[{"url":"http://127.0.0.1:8095/files/xxx"}]}`，
`url` 直接下载就是成品。视频端点额外收 `duration` / `ratio` / `resolution`。

## 失败排查顺序

1. `libtv.py health` —— 桥接没起 / 没登录，占九成
2. 报「积分不足」—— 去 libtv.com 右上角看余额（视频 35，生图 5~6）
3. 报「发送按钮不可用」「创作模式里没有…」—— 页面加载慢或弹了浮层，
   手动在 Chrome 里看一眼那个标签页，关掉浮层再重试
4. 还不行再看 `C:\doubao-bridge\bridge.log` 里最后 20 行 `libtv：` 开头的日志

## 改驱动之前

驱动在 `C:\doubao-bridge\libtv_driver.py`，改动只需重启桥接，**不用重打包 exe**。
顺序、选择器、踩过的坑全部记在 `references/chat-sop.md`，先读它再动手——
那里的三条硬约束（模式最后切、提示词只能追加、每次先清草稿）违反任何一条，
结果都会「看起来成功、其实没用参考图」。
