/**
 * Vidu 生图（浏览器直连 · vidu.cn）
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
  if (!/^https?:/i.test(url)) throw new Error("参考素材地址无效，只支持 HTTP(S) 地址或素材数据");
  const res = await context.tool.fetch(url);
  if (!res.ok) throw new Error(`读取参考素材失败，HTTP ${res.status}`);
  return `data:${res.headers.get("content-type") || input.mimeType || "image/png"};base64,${toBase64(new Uint8Array(await res.arrayBuffer()))}`;
}

export default {
  id: "vidu",
  label: "Vidu（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0iIzBFQTFGRiIvPjxwYXRoIGQ9Ik0yMCAyMGgyNHYyNEgyMHoiIGZpbGw9Im5vbmUiIHN0cm9rZT0iI2ZmZiIgc3Ryb2tlLXdpZHRoPSI1Ii8+PHBhdGggZD0iTTI4IDI4bDEyIDQtMTIgNHoiIGZpbGw9IiNmZmYiLz48L3N2Zz4=",
  version,
  readme: `用本机已登录的 Vidu 网页出图（vidu.cn → 创作 → 参考生图/文生图片）。
 需要桥接服务运行（127.0.0.1:8095），并保持夸克浏览器里 vidu.cn 登录。
 每次生成前会打开顶部礼物图标检查「免费获得积分」里的领取入口；当前站点只有任务积分，没有每日签到按钮。
 支持参考图（最多 3 张），比例 16:9 / 9:16 / 1:1 / 4:3 / 3:4，默认 1080p。`,
  rules,
  models: [
    {
      id: "vidu-image",
      label: "Vidu 生图（文生 / 参考图）",
      type: "image",
      mode: ["text", "multiReference"],
      imageRatios: ["16:9", "9:16", "1:1", "4:3", "3:4"],
    },
  ] satisfies ProviderModel[],
  async generateImage(this: ProviderContext, request: ImageRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(12 * 60_000), ...(this.signal ? [this.signal] : [])]);
    const images: string[] = [];
    for (const image of (request.images ?? []).slice(0, 3)) images.push(await toDataUrl(this, image));

    const res = await this.tool.fetch(`${baseUrl}/v1/images/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "vidu-image",
        prompt: withRatio(translateRefs(request.prompt), images.length ? "" : request.ratio),
        n: request.n ?? 1,
        images,
      }),
      signal,
    });
    if (!res.ok) {
      let message = `HTTP ${res.status}`;
      try {
        const body = (await res.json()) as { error?: { message?: string } | string };
        message = (typeof body?.error === "string" ? body.error : body?.error?.message) || message;
      } catch { /* ignore */ }
      throw new Error(`Vidu 生图失败：${message}`);
    }
    const data = (await res.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? []).map((i) => i?.url).filter((u): u is string => !!u);
    if (!urls.length) throw new Error("Vidu 生图未返回图片地址");

    const out: MediaAsset[] = [];
    for (const url of urls) {
      const r = await this.tool.fetch(url, { signal });
      if (!r.ok) throw new Error(`下载图片失败（HTTP ${r.status}）`);
      const buf = new Uint8Array(await r.arrayBuffer());
      out.push({ mediaType: "image", type: "binary", data: buf, mimeType: "image/png" } as MediaAsset);
    }
    return out;
  },
} satisfies ProviderDefinition<typeof rules>;
