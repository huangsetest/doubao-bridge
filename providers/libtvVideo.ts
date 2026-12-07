/**
 * LibTV 视频（浏览器直连 · libtv.com）
 * 通过本机桥接 127.0.0.1:8095 驱动已登录的夸克画布「首帧生成视频」。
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
  id: "libtvVideo",
  label: "LibTV 视频（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCI+PHJlY3Qgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0IiByeD0iMTYiIGZpbGw9IiMxMTI3NjAiLz48cGF0aCBkPSJNMjUgMjBsMTggMTItMTggMTJ6IiBmaWxsPSIjZmZmIi8+PC9zdmc+",
  version,
  readme: `用本机已登录的 LibTV 网页出视频（libtv.com → 对话创作 /agent，不碰画布）。
 需要桥接服务运行（127.0.0.1:8095），并保持 Chrome 里 libtv.com 登录。
 默认模型 H3-Highspeed（35 积分，支持文生 / 首尾帧 / 多模态参考），可用环境变量 LIBTV_CHAT_MODEL 更换。
 挂 1~3 张参考图时驱动会：清空草稿 → 传图 → 追加写提示词 → 最后切「图生视频」→ 发送，
 图片直塞隐藏 input，不弹系统文件面板。注意余额不足时 LibTV 会弹会员/购买浮层并报「积分不足」。`,
  rules,
  models: [
    {
      id: "libtv-video",
      label: "LibTV 视频（对话创作）",
      type: "video",
      mode: ["text", "singleImage", "multiImage"],
      imageRatios: ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
      durationResolutionMap: [{ duration: [5], resolution: ["720P"] }],
    },
  ] satisfies ProviderModel[],
  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(20 * 60_000), ...(this.signal ? [this.signal] : [])]);
    const frames: string[] = [];
    for (const image of (request.images ?? []).slice(0, 3)) frames.push(await toDataUrl(this, image));

    const res = await this.tool.fetch(`${baseUrl}/v1/videos/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "libtv-video",
        prompt: withRatio(translateRefs(request.prompt), frames.length ? "" : request.ratio),
        images: frames,
        duration: request.duration ?? 5,
        ratio: request.ratio ?? "16:9",
        resolution: request.resolution ?? "720P",
      }),
      signal,
    });
    if (!res.ok) {
      let message = `HTTP ${res.status}`;
      try {
        const body = (await res.json()) as { error?: { message?: string } | string };
        message = (typeof body?.error === "string" ? body.error : body?.error?.message) || message;
      } catch { /* ignore */ }
      throw new Error(`LibTV 视频失败：${message}`);
    }
    const data = (await res.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? []).map((i) => i?.url).filter((u): u is string => !!u);
    if (!urls.length) throw new Error("LibTV 视频未返回成片地址");

    const out: MediaAsset[] = [];
    for (const url of urls) {
      const r = await this.tool.fetch(url, { signal });
      if (!r.ok) throw new Error(`下载成片失败（HTTP ${r.status}）`);
      out.push({ mediaType: "video", type: "binary", data: new Uint8Array(await r.arrayBuffer()), mimeType: "video/mp4" } as MediaAsset);
    }
    return out;
  },
} satisfies ProviderDefinition<typeof rules>;
