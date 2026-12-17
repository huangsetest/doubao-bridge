/**
 * 千问视频（浏览器直连 · Wan 3.0 / HappyHorse 1.1 / Seedance 2.5）
 *
 * 通过本机桥接 http://127.0.0.1:8095 的 /v1/videos/generations，
 * 驱动已登录浏览器在 create.qianwen.com 网页上出视频，不消耗 API 额度。
 * 支持 1~2 张参考图（首帧/尾帧、多参考），网页上传控件原生 multiple。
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

const version = "1.2.0";

function withRatio(prompt: string, ratio?: string, hasRefs = false) {
  // 有参考图时千问会自动切成「自适应」（比例跟参考图走），再写死比例反而互相打架
  if (!ratio || hasRefs) return prompt;
  return `${prompt}（画面比例 ${ratio}）`;
}

function translateRefs(prompt: string): string {
  return prompt.replace(/\{\{\s*ref\s*(\d+)\s*\}\}/gi, (_m, i: string) => `第${i}张图`);
}

function toBase64(data: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < data.length; i += chunk) {
    const slice = data.subarray(i, i + chunk);
    binary += String.fromCharCode.apply(null, Array.from(slice) as unknown as number[]);
  }
  return btoa(binary);
}

function splitDataUrl(value: string): { mimeType: string; payload: string } {
  const comma = value.indexOf(",");
  if (comma < 0) return { mimeType: "image/png", payload: value };
  const head = value.slice(0, comma);
  const mime = head.slice(5).split(";")[0] || "image/png";
  return { mimeType: mime, payload: value.slice(comma + 1) };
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
  if (!/^https?:/i.test(url)) throw new Error("参考素材地址无效，只支持 HTTP(S) 地址或素材数据");
  const res = await context.tool.fetch(url);
  if (!res.ok) throw new Error(`读取参考素材失败，HTTP ${res.status}`);
  const buf = new Uint8Array(await res.arrayBuffer());
  const ct = res.headers.get("content-type") || input.mimeType || "image/png";
  return `data:${ct.split(";")[0]};base64,${toBase64(buf)}`;
}

export default {
  id: "qianwenVideo",
  label: "千问视频（Wan 3.0 / HappyHorse）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiM2MTVDRUQiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiM5QjhDRkYiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxwYXRoIGQ9Ik0yNSAyMGwxOCAxMi0xOCAxMnoiIGZpbGw9IiNmZmYiIG9wYWNpdHk9Ii45NSIvPjwvc3ZnPg==",
  version,
  readme: `用本机已登录的千问网页出视频（create.qianwen.com → 视频生成），不消耗 API 额度。
 需要桥接服务（127.0.0.1:8095）运行，并保持夸克浏览器里 create.qianwen.com 登录。
 支持 1~2 张图：1 张=单图参考，2 张=多参考（Wan 3.0 为首尾帧过渡）；驱动一次直塞隐藏 input，
 参考图区出现「图片1 图片2」即成功。有参考图时比例走「自适应」，跟参考图原比例。
 模型（720P/5s 实测积分）：HappyHorse 1.1=30、Wan 3.0=45、Wan 3.0 Prime=45、
 Seedance 2.5 Flash=85、Seedance 2.5=125。
 ⚠️ 积分不够时桥接会在点生成前就报错，不会白扣；若点生成后弹会员购买窗，报「额度不足」。`,
  rules,
  models: [
    {
      id: "qianwen-happyhorse",
      label: "HappyHorse 1.1（细腻生动 · 30 积分）",
      type: "video",
      mode: ["text", "singleImage", ["imageReference:2"]],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3"],
      durationResolutionMap: [{ duration: [5, 10], resolution: ["720P", "1080P"] }],
    },
    {
      id: "qianwen-wan3",
      label: "Wan 3.0（影视级镜头语言 · 45 积分）",
      type: "video",
      mode: ["text", "singleImage", "startEndRequired"],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3"],
      durationResolutionMap: [{ duration: [5, 10], resolution: ["720P", "1080P"] }],
    },
    {
      id: "qianwen-wan3-prime",
      label: "Wan 3.0 Prime（最强质量 · 45 积分）",
      type: "video",
      mode: ["text", "singleImage", "startEndRequired"],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3"],
      durationResolutionMap: [{ duration: [5, 10], resolution: ["720P", "1080P"] }],
    },
    {
      id: "qianwen-seedance-flash",
      label: "Seedance 2.5 Flash（同品质低价 · 85 积分）",
      type: "video",
      mode: ["text", "singleImage", ["imageReference:2"]],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3"],
      durationResolutionMap: [{ duration: [5, 10], resolution: ["720P", "1080P"] }],
    },
    {
      id: "qianwen-seedance",
      label: "Seedance 2.5（全能参考 · 125 积分）",
      type: "video",
      mode: ["text", "singleImage", ["imageReference:2"]],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3"],
      durationResolutionMap: [{ duration: [5, 10], resolution: ["720P", "1080P"] }],
    },
  ] satisfies ProviderModel[],
  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(20 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const frames: string[] = [];
    if (request.firstFrame) frames.push(await toDataUrl(this, request.firstFrame));
    if (request.lastFrame) frames.push(await toDataUrl(this, request.lastFrame));
    for (const image of (request.images ?? []).slice(0, 2 - frames.length)) {
      frames.push(await toDataUrl(this, image));
    }
    const model = typeof request.model === "string" ? request.model.trim() : "";

    const response = await this.tool.fetch(`${baseUrl}/v1/videos/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: model || "qianwen-happyhorse",
        prompt: withRatio(translateRefs(request.prompt), request.ratio, frames.length > 0),
        images: frames,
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
      throw new Error(`千问视频失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("千问视频未返回成片地址");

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
