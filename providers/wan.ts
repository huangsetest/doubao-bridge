/**
 * 通义万相生图（浏览器直连）
 *
 * 不调用官方 API，而是通过本机桥接服务 http://127.0.0.1:8095 驱动
 * 已登录的夸克浏览器在网页上出图。
 *
 * 依赖：C:\\doubao-bridge\\bridge.py 正在运行，且浏览器里 create.wan.video 保持登录。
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

const version = "1.0.0";

function withRatio(prompt: string, ratio?: string) {
  if (!ratio) return prompt;
  return `${prompt}（画面比例 ${ratio}）`;
}

export default {
  id: "wan",
  label: "通义万相（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiM3QjVDRkYiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiNCNDdCRkYiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxwYXRoIGQ9Ik0xNCAyMGw3IDI0IDgtMTcgOCAxNyA3LTI0IiBmaWxsPSJub25lIiBzdHJva2U9IiNmZmYiIHN0cm9rZS13aWR0aD0iNC42IiBzdHJva2UtbGluZWNhcD0icm91bmQiIHN0cm9rZS1saW5lam9pbj0icm91bmQiLz48Y2lyY2xlIGN4PSI0NyIgY3k9IjE3IiByPSIzLjQiIGZpbGw9IiNmZmYiIG9wYWNpdHk9Ii45Ii8+PC9zdmc+",
  version,
  readme: `用本机已登录的通义万相网页出图（Wan2.7 Pro），不消耗 API 额度。\n 需要桥接服务运行（127.0.0.1:8095），并保持浏览器里 create.wan.video 处于登录状态。\n 出图 2K 无水印（9:16 约 1530×2720），一次提交固定 4 张、扣 2 积分（≈0.5 积分/张，是所有通道里最便宜的）。\n 积分靠每日签到领 6 分（1 天有效），积分 0 时提交按钮会被禁用。\n 暂不支持参考图；需要锁人物一致性请用千问。`,
  rules,
  models: [
    {
      id: "wan-image",
      label: "万相生图（Wan2.7 Pro·2K 无水印）",
      type: "image",
      mode: ["text"],
      imageRatios: ["1:1", "16:9", "9:16", "4:3", "3:4"],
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
        model: "wan-image",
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
      throw new Error(`通义万相生图失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("通义万相未返回图片地址");

    return urls.map((url) => ({ mediaType: "image", type: "url", url }) as MediaAsset);
  },
} satisfies ProviderDefinition<typeof rules>;
