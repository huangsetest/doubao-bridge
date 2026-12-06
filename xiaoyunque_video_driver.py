# -*- coding: utf-8 -*-
"""小云雀（xiaoyunque.com）视频生成驱动。

状态：骨架已就位，待接入。

已知（2026-12-03 探测）：
- 官方 CLI（@pippit-dev/cli）的 `generate-video` 最靠谱，但 `generate_ak`
  返回「非vip用户，无法使用该功能」，即 **CLI 授权需要会员**。
- 网页端是「Agent 对话式」：首页点「视频生成」后输入框变视频模式，
  有 `+`（上传图）、比例（16:9）、清晰度（720P）、费用（+200 积分）。
  输入框是 tiptap/ProseMirror（和豆包同款），paste 事件可填。
"""

XIAOYUNQUE_URL = "https://www.xiaoyunque.com/home?tab_name=home"


def ready():
    return {"cdp": False, "error": "小云雀视频驱动尚未实现（CLI 需会员，网页版待接）"}


def generate_video(prompt, refs=None, duration=5, ratio="9:16", resolution="720P",
                   timeout=900, log=print):
    raise RuntimeError("小云雀视频驱动尚未实现（CLI 授权要求会员，网页版待接）")
