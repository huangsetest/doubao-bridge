/**
 * dola 视频（字节海外版 Dola AI · Dreamina Seedance）
 *
 * 通过本机桥接 http://127.0.0.1:8095 的 /v1/videos/generations，
 * 走夸克专用实例（SOCKS5 出口 → VPS）驱动 www.dola.com 网页出片，不消耗 API 额度。
 *
 * ⚠️ 2026-12-09 实测：账号「近 7 天的免费额度用完了」，dola 提示
 *   2026-12-15 01:25（GMT+08:00）恢复，且设置里没有会员/充值入口。
 *   额度恢复前调用会返回「额度已用尽」，链路本身已打通（填参数/填词/发送均正常）。
 * ⚠️ 暂不支持参考图/首尾帧：网页端只做纯文生视频，传了会直接报错而不是静默丢掉。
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

export default {
  id: "dolaVideo",
  label: "dola 视频（Dreamina Seedance）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImQiIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiNGRjZCNkIiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiNGRkE1NEMiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNkKSIvPjxjaXJjbGUgY3g9IjMyIiBjeT0iMjIiIHI9IjYiIGZpbGw9IiNmZmYiLz48cGF0aCBkPSJNMjAgNDJjMC02LjYgNS40LTEyIDEyLTEyczEyIDUuNCAxMiAxMnoiIGZpbGw9IiNmZmYiLz48L3N2Zz4=",
  version,
  readme: `用本机已登录的 dola 网页（www.dola.com）出视频，不消耗 API 额度。
 需要桥接服务（127.0.0.1:8095）+ 夸克专用代理实例（CDP 9444，SOCKS5 出口 127.0.0.1:10888 → VPS，
 因为 dola 对大陆 IP 报「您所在的国家/地区不可用」）。
 模型：Dreamina Seedance 2.0 Fast / 1.0；比例 3:4 / 4:3 / 9:16 / 16:9 / 1:1 / 21:9；时长 4~10s。
 只支持纯文生视频（不带参考图/首尾帧）。
 ⚠️ 账号额度：dola 是纯免费产品，近 7 天额度用完后要等到下一个周期
 （本次提示 2026-12-15 01:25 恢复），期间会报「额度已用尽」。`,
  rules,
  models: [
    {
      id: "dola-seedance-2-0-fast",
      label: "Dreamina Seedance 2.0 Fast（默认 · 出片快）",
      type: "video",
      mode: ["text"],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3", "21:9"],
      durationResolutionMap: [{ duration: [4, 10], resolution: ["720P"] }],
    },
    {
      id: "dola-seedance-1-0",
      label: "Dreamina Seedance 1.0（稳定版）",
      type: "video",
      mode: ["text"],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3", "21:9"],
      durationResolutionMap: [{ duration: [4, 10], resolution: ["720P"] }],
    },
  ] satisfies ProviderModel[],
  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(20 * 60_000), ...(this.signal ? [this.signal] : [])]);
    const model = typeof request.model === "string" ? request.model.trim() : "";

    if (request.firstFrame || request.lastFrame || (request.images ?? []).length > 0) {
      throw new Error("dola 视频暂不支持参考图/首尾帧，请改用其他渠道或去掉参考图");
    }

    const response = await this.tool.fetch(`${baseUrl}/v1/videos/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: model || "dola-seedance-2-0-fast",
        prompt: request.prompt,
        duration: request.duration ?? 5,
        ratio: request.ratio ?? "9:16",
        resolution: request.resolution ?? "720P",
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
      throw new Error(`dola 视频失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("dola 视频未返回成片地址");

    const out: MediaAsset[] = [];
    for (const url of urls) {
      const res = await this.tool.fetch(url, { signal });
      if (!res.ok) throw new Error(`下载成片失败（HTTP ${res.status}）`);
      const buf = new Uint8Array(await res.arrayBuffer());
      if (!buf.length) throw new Error("成片是空文件");
      out.push({ mediaType: "video", type: "binary", data: buf, mimeType: "video/mp4" } as MediaAsset);
    }
    return out;
  },
} satisfies ProviderDefinition<typeof rules>;
