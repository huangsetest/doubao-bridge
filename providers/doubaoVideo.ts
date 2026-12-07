/**
 * 豆包视频（浏览器直连 · 图生视频）
 *
 * 通过本机桥接 http://127.0.0.1:8095 的 /v1/videos/generations，
 * 驱动已登录浏览器在网页上出视频，不消耗 API 额度。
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
  id: "doubaoVideo",
  label: "豆包视频（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiMzQzZFRjAiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiM3REQzRkMiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxwYXRoIGQ9Ik0yNSAyMGwxOCAxMi0xOCAxMnoiIGZpbGw9IiNmZmYiIG9wYWNpdHk9Ii45NSIvPjwvc3ZnPg==",
  version,
  readme: `用本机已登录的豆包网页出视频。\n 需要桥接服务运行（127.0.0.1:8095），并保持浏览器里 doubao.com 登录。\n 豆包走「图生视频 + 二次确认」：必须先给一张首帧图，\n 它会先回一版分镜脚本，桥接会自动确认再等出片。\n 支持双图（首帧 + 尾帧），页面原生 multiple 上传。\n 时长可选 4s / 10s / 15s，比例与清晰度以豆包页面参数栏为准。\n 模型：Seedance 2.0 Mini / 2.0 Fast / 2.0 / 2.5 Flash / 2.5。`,
  rules,
  models: [
    {
      id: "doubao-seedance-2-0-mini",
      label: "豆包 Seedance 2.0 Mini（日常生成）",
      type: "video",
      mode: ["singleImage", "multiImage", "startEndRequired"],
      imageRatios: ["9:16", "16:9", "1:1"],
      durationResolutionMap: [{ duration: [4, 10, 15], resolution: ["720P"] }],
    },
    {
      id: "doubao-seedance-2-0-fast",
      label: "豆包 Seedance 2.0 Fast（快速出片）",
      type: "video",
      mode: ["singleImage", "multiImage", "startEndRequired"],
      imageRatios: ["9:16", "16:9", "1:1"],
      durationResolutionMap: [{ duration: [4, 10, 15], resolution: ["720P"] }],
    },
    {
      id: "doubao-seedance-2-0",
      label: "豆包 Seedance 2.0（进阶画面）",
      type: "video",
      mode: ["singleImage", "multiImage", "startEndRequired"],
      imageRatios: ["9:16", "16:9", "1:1"],
      durationResolutionMap: [{ duration: [4, 10, 15], resolution: ["720P"] }],
    },
    {
      id: "doubao-seedance-2-5-flash",
      label: "豆包 Seedance 2.5 Flash（高性价比）",
      type: "video",
      mode: ["singleImage", "multiImage", "startEndRequired"],
      imageRatios: ["9:16", "16:9", "1:1"],
      durationResolutionMap: [{ duration: [4, 10, 15], resolution: ["720P"] }],
    },
    {
      id: "doubao-seedance-2-5",
      label: "豆包 Seedance 2.5（旗舰质量）",
      type: "video",
      mode: ["singleImage", "multiImage", "startEndRequired"],
      imageRatios: ["9:16", "16:9", "1:1"],
      durationResolutionMap: [{ duration: [4, 10, 15], resolution: ["720P"] }],
    },
  ] satisfies ProviderModel[],
  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(20 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const frames: string[] = [];
    if (request.firstFrame) frames.push(await toDataUrl(this, request.firstFrame));
    if (request.lastFrame) frames.push(await toDataUrl(this, request.lastFrame));
    for (const image of (request.images ?? []).slice(0, 4 - frames.length)) {
      frames.push(await toDataUrl(this, image));
    }
    const model = typeof request.model === "string" ? request.model.trim() : "";

    const response = await this.tool.fetch(`${baseUrl}/v1/videos/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: model || "doubao-seedance-2-0-mini",
        prompt: withRatio(translateRefs(request.prompt), request.ratio),
        images: frames,
        duration: request.duration ?? 10,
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
      throw new Error(`豆包视频失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("豆包视频未返回成片地址");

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
