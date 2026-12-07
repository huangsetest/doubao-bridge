/**
 * 即梦视频（浏览器直连 · Seedance）
 *
 * 不调用官方 API，而是通过本机桥接 http://127.0.0.1:8095 驱动
 * 已登录的浏览器在 jimeng.jianying.com 的视频页出片。
 *
 * 分镜用法：把上一张分镜图连到节点的「首帧」，提示词写运动描述，
 * 桥接会把首帧图拖进页面的参考帧格子（即梦视频页只认拖拽，不认 file input）。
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
  id: "jimengVideo",
  label: "即梦视频（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiM2QzRCRkYiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiNGRjZGQTUiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxwYXRoIGQ9Ik0yNSAyMGwxOCAxMi0xOCAxMnoiIGZpbGw9IiNmZmYiIG9wYWNpdHk9Ii45NSIvPjxjaXJjbGUgY3g9IjQ0IiBjeT0iMjAiIHI9IjQiIGZpbGw9IiNmZmYiIG9wYWNpdHk9Ii44Ii8+PC9zdmc+",
  version,
  readme: `用本机已登录的即梦网页出视频（Seedance），不消耗 API 额度，只扣即梦积分。\n 需要桥接服务运行（127.0.0.1:8095），并保持浏览器里 jimeng.jianying.com 登录。\n 支持首帧/尾帧参考：把资产图连到节点的「首帧」即可（即梦只认拖拽上传）。\n 一条 5s 720P 约 10 积分；页面默认就是 9:16 / 720P / 5s。\n 提示词里的 {{ref N}} 会翻译成「第N张图」。`,
  rules,
  models: [
    {
      id: "jimeng-video",
      label: "即梦视频（Seedance 1.0 Fast）",
      type: "video",
      mode: ["text", "singleImage"],
      imageRatios: ["9:16", "16:9", "1:1", "4:3", "3:4", "2:1"],
      durationResolutionMap: [
        { duration: [5, 10], resolution: ["720P", "1080P"] },
      ],
    },
  ] satisfies ProviderModel[],
  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    // 网页端出片 1~5 分钟，给足 20 分钟
    const signal = AbortSignal.any([AbortSignal.timeout(20 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const frames: string[] = [];
    if (request.firstFrame) frames.push(await toDataUrl(this, request.firstFrame));
    if (request.lastFrame) frames.push(await toDataUrl(this, request.lastFrame));
    for (const image of (request.images ?? []).slice(0, 2 - frames.length)) {
      frames.push(await toDataUrl(this, image));
    }

    const response = await this.tool.fetch(`${baseUrl}/v1/videos/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "jimeng-video",
        prompt: withRatio(translateRefs(request.prompt), request.ratio),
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
      throw new Error(`即梦视频失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("即梦视频未返回成片地址");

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
