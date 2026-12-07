/**
 * Runow 视频（浏览器直连 · RunningHub 国内站）
 *
 * 通过本机桥接 http://127.0.0.1:8095 的 /v1/videos/generations，
 * 驱动已登录浏览器在 runninghub.cn 出视频。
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
  id: "runowVideo",
  label: "Runow 视频（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiM4NUU5MDciLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiNDMEY0NkQiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxwYXRoIGQ9Ik0yMCAxOGgyNHYyOEgyMHoiIGZpbGw9Im5vbmUiIHN0cm9rZT0iI2ZmZiIgc3Ryb2tlLXdpZHRoPSI1Ii8+PHBhdGggZD0iTTI4IDI2bDEyIDYtMTIgNnoiIGZpbGw9IiNmZmYiLz48L3N2Zz4=",
  version,
  readme: `用本机已登录的 RunningHub Runow 网页出视频（runninghub.cn → 视频）。\n 需要桥接服务运行（127.0.0.1:8095），并保持夸克浏览器里 runninghub.cn 登录。\n 默认模型「Minimax H3-RH增强版」页面标注**免费**；要换模型设环境变量\n RUNOW_VIDEO_MODEL（如 "Seedance 2.5" / "可灵 4.0" / "HappyHorse 1.1"）。\n 支持参考图（最多 3 张），比例按节点设置，时长固定 10 秒，默认质量 768P。\n 实测：免费模型约 9~10 分钟出片，成片从 <video><source> 抓取；默认 20 分钟超时。`,
  rules,
  models: [
    {
      id: "runow-video",
      label: "Runow 视频（Minimax H3-RH · 免费）",
      type: "video",
      mode: ["text", "singleImage"],
      imageRatios: ["9:16", "16:9", "1:1", "3:4", "4:3", "2:3", "3:2", "21:9"],
      durationResolutionMap: [{ duration: [10], resolution: ["480P", "768P", "1080P"] }],
    },
  ] satisfies ProviderModel[],
  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(20 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const frames: string[] = [];
    for (const image of (request.images ?? []).slice(0, 3)) {
      frames.push(await toDataUrl(this, image));
    }

    const response = await this.tool.fetch(`${baseUrl}/v1/videos/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "runow-video",
        prompt: withRatio(translateRefs(request.prompt), frames.length ? "" : request.ratio),
        images: frames,
        duration: request.duration ?? 10,
        ratio: request.ratio ?? "9:16",
        resolution: request.resolution ?? "768P",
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
      throw new Error(`Runow 视频失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("Runow 视频未返回成片地址");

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
