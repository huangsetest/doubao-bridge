/**
 * 仙宫云 MiniMax H3 视频（本机云桥 · xiangongyun.com）
 * 经 127.0.0.1:8095 → 8189 云桥 → 云端 RTX 4090 出片，音画同生（mp4 自带音轨）。
 * 生成后空闲 5 分钟自动释放 GPU，下次生成重新抢卡。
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

function translateRefs(prompt: string): string {
  return prompt.replace(/\{\{\s*ref\s*(\d+)\s*\}\}/gi, (_m, i: string) => `第${i}张图`);
}

function toBase64(data: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < data.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, Array.from(data.subarray(i, i + 0x8000)) as unknown as number[]);
  }
  return btoa(binary);
}

function splitDataUrl(value: string): { mimeType: string; payload: string } {
  const comma = value.indexOf(",");
  if (comma < 0) return { mimeType: "image/png", payload: value };
  const head = value.slice(0, comma);
  return { mimeType: head.slice(5).split(";")[0] || "image/png", payload: value.slice(comma + 1) };
}

async function toDataUrl(context: { tool: { fetch: typeof fetch } }, input: MediaInput): Promise<string> {
  if (input.type === "base64") {
    const split = splitDataUrl(input.data);
    return `data:${input.mimeType || split.mimeType};base64,${split.payload}`;
  }
  if (input.type === "binary") {
    return `data:${input.mimeType || "image/png"};base64,${toBase64(input.data)}`;
  }
  const url = (input.url || "").trim();
  if (!/^https?:/i.test(url)) throw new Error("参考素材地址无效");
  const res = await context.tool.fetch(url);
  if (!res.ok) throw new Error(`读取参考素材失败，HTTP ${res.status}`);
  return `data:${res.headers.get("content-type") || input.mimeType || "image/png"};base64,${toBase64(new Uint8Array(await res.arrayBuffer()))}`;
}

export default {
  id: "xiangongyunVideo",
  label: "仙宫云视频（MiniMax H3 · 云端4090）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCI+PHJlY3Qgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0IiByeD0iMTQiIGZpbGw9IiMxYTFiMmEiLz48cGF0aCBkPSJNMTggMjBsMTggMTItMTggMTJ6IiBmaWxsPSIjZmZiZjNmIi8+PC9zdmc+",
  version,
  readme: `用本机云桥（8189）在仙宫云 RTX 4090 上跑 MiniMax H3 出视频，音画同生（mp4 自带配音/字幕）。
 需要：① 桥接服务 8095 运行中；② 云桥 8189 运行中（启动器左下「云服务运行中」）。
 生成后实例空闲 5 分钟自动释放 GPU，下次生成会自动重新抢卡部署（冷启动 1~12 分钟）。
 单次时长 0.2~30 秒；挂 1 张参考图即首帧图生视频，不挂则文生视频。
 费用约 ¥1.99/小时，30 秒纯生成约 6.5~7.5 分钟。首次抢卡时会 Xen 部署，请耐心等。`,
  rules,
  models: [
    {
      id: "xiangongyun-video",
      label: "仙宫云 MiniMax H3（云端4090·音画同生）",
      type: "video",
      mode: ["text", "singleImage"],
      imageRatios: ["3:4", "16:9", "9:16", "1:1"],
      durationResolutionMap: [
        { duration: [5, 10, 15, 20, 30], resolution: ["480P", "720P", "1080P"] },
      ],
    },
  ] satisfies ProviderModel[],
  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(25 * 60_000), ...(this.signal ? [this.signal] : [])]);
    const frames: string[] = [];
    for (const image of (request.images ?? []).slice(0, 1)) frames.push(await toDataUrl(this, image));

    const res = await this.tool.fetch(`${baseUrl}/v1/videos/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "xiangongyun-video",
        prompt: translateRefs(request.prompt),
        images: frames,
        duration: request.duration ?? 8,
        ratio: request.ratio ?? "3:4",
        resolution: request.resolution ?? "480P",
      }),
      signal,
    });
    if (!res.ok) {
      let message = `HTTP ${res.status}`;
      try {
        const body = (await res.json()) as { error?: { message?: string } | string };
        message = (typeof body?.error === "string" ? body.error : body?.error?.message) || message;
      } catch { /* ignore */ }
      throw new Error(`仙宫云视频失败：${message}`);
    }
    const data = (await res.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? []).map((i) => i?.url).filter((u): u is string => !!u);
    if (!urls.length) throw new Error("仙宫云视频未返回成片地址");

    const out: MediaAsset[] = [];
    for (const url of urls) {
      const r = await this.tool.fetch(url, { signal });
      if (!r.ok) throw new Error(`下载成片失败（HTTP ${r.status}）`);
      out.push({ mediaType: "video", type: "binary", data: new Uint8Array(await r.arrayBuffer()), mimeType: "video/mp4" } as MediaAsset);
    }
    return out;
  },
} satisfies ProviderDefinition<typeof rules>;
