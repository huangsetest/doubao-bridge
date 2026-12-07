/**
 * 百度文心生图（浏览器直连）
 *
 * 不调用官方 API，而是通过本机桥接服务 http://127.0.0.1:8095 驱动
 * 已登录的夸克浏览器在网页上出图。
 *
 * 依赖：C:\\doubao-bridge\\bridge.py 正在运行，且浏览器里 wenxin.baidu.com 保持登录。
 */

const rules = [
  {
    type: "input",
    field: "baseUrl" as const,
    title: "桥接服务地址",
    value: "http://127.0.0.1:8095",
    props: { placeholder: "http://127.0.0.1:8095" },
  },
] as const;

const version = "1.1.0";

function withRatio(prompt: string, ratio?: string) {
  if (!ratio) return prompt;
  return `${prompt}（画面比例 ${ratio}）`;
}

export default {
  id: "baidu",
  label: "百度文心（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiMyQjZCRkYiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiMwMEMyRkYiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxjaXJjbGUgY3g9IjIyIiBjeT0iMjQiIHI9IjQuNCIgZmlsbD0iI2ZmZiIgb3BhY2l0eT0iLjk1Ii8+PGNpcmNsZSBjeD0iMzIiIGN5PSIxOSIgcj0iNC40IiBmaWxsPSIjZmZmIiBvcGFjaXR5PSIuOTUiLz48Y2lyY2xlIGN4PSI0MiIgY3k9IjI0IiByPSI0LjQiIGZpbGw9IiNmZmYiIG9wYWNpdHk9Ii45NSIvPjxwYXRoIGQ9Ik0zMiAzMmM3IDAgMTIgNS4yIDEyIDExcy01IDktMTIgOS0xMi0zLjItMTItOSA1LTExIDEyLTExeiIgZmlsbD0iI2ZmZiIgb3BhY2l0eT0iLjk1Ii8+PC9zdmc+",
  version,
  readme: `用本机已登录的百度文心助手网页出图，不消耗 API 额度。\n 需要桥接服务运行（127.0.0.1:8095），并保持浏览器里 wenxin.baidu.com 处于登录状态。\n 2026-12 改版后：驱动会先点「图片生成」再按节点比例选中 9:16/1:1 等，\n 出图 9:16 为 720×1280、16:9 为 1280×720（约 90~190KB），带「百度AI」水印。\n 一次提交固定出 4 张，桥接按 n 取前几张；单张约 25~70 秒。\n 暂不支持参考图。`,
  rules,
  models: [
    {
      id: "baidu-image",
      label: "百度文心生图（720×1280 带水印）",
      type: "image",
      mode: ["text"],
      imageRatios: ["1:1", "4:3", "3:4", "16:9", "9:16"],
    },
  ] satisfies ProviderModel[],
  async generateImage(request: ImageRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    // 网页端出图较慢（1~7 分钟），给足 12 分钟
    const signal = AbortSignal.any([AbortSignal.timeout(12 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const response = await this.tool.fetch(`${baseUrl}/v1/images/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "baidu-image",
        prompt: withRatio(request.prompt, request.ratio),
        n: request.n ?? 1,
        fallback: false,
      }),
      signal,
    });

    if (!response.ok) {
      let message = `HTTP ${response.status}`;
      try {
        const body = (await response.json()) as { error?: { message?: string } | string };
        const err = body?.error;
        message = (typeof err === "string" ? err : err?.message) || message;
      } catch {
        /* 忽略解析失败 */
      }
      throw new Error(`百度文心生图失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("百度文心未返回图片地址");

    return urls.map((url) => ({ mediaType: "image", type: "url", url }) as MediaAsset);
  },
} satisfies ProviderDefinition<typeof rules>;
