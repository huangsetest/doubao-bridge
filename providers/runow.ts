/**
 * RunningHub生图（浏览器直连 · 支持参考图）
 *
 * 不调用官方 API，而是通过本机桥接服务 http://127.0.0.1:8095 驱动
 * 浏览器在网页上出图。
 *
 * 依赖：C:\\doubao-bridge\\bridge.py 正在运行，且浏览器里 runninghub.cn/runow 可正常访问。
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

function toBase64(data: ArrayBuffer | Uint8Array): string {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    const slice = bytes.subarray(i, i + chunk);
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
  if (!/^https?:/i.test(url)) {
    throw new Error("参考素材地址无效，只支持 HTTP(S) 地址或素材数据");
  }
  const res = await context.tool.fetch(url);
  if (!res.ok) throw new Error(`读取参考素材失败，HTTP ${res.status}`);
  const buf = new Uint8Array(await res.arrayBuffer());
  const ct = res.headers.get("content-type") || input.mimeType || "image/png";
  return `data:${ct.split(";")[0]};base64,${toBase64(buf)}`;
}

export default {
  id: "runow",
  label: "RunningHub（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0iIzExMTExMSIvPjxwYXRoIGQ9Ik0yMCA0NlYxOGgxM2E5IDkgMCAwIDEgMCAxOGgtNGwxMCAxMCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjRDRGRjNGIiBzdHJva2Utd2lkdGg9IjUuMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIi8+PGNpcmNsZSBjeD0iNDQiIGN5PSIyMCIgcj0iMy42IiBmaWxsPSIjRDRGRjNGIi8+PC9zdmc+",
  version,
  readme: `用本机已登录的 RunningHub「Runow」网页出图，模型「全能图片2.0-低价版」。\n 计费：新额度没用完时免费（实测前 3~4 张 free:true），用完后 1K/2K 每张 19 积分、4K 30 积分，从账户余额扣。\n 支持参考图（最多 6 张）：驱动会把图上传到创作区，站点按「图片 1/2/3」编号，提示词里写 {{ref 1}} 可精确指向第 1 张。\n 需要桥接服务运行（127.0.0.1:8095），并保持浏览器里 runninghub.cn 处于登录状态。\n 出图 2K（9:16 约 1536×2752 的 JPG 原图，约 4.8MB），仅在画面左上角有一个很淡的「AI生成」标记。\n 单张约 35~40 秒；一次提交 1 张（节点里要几张就循环几次）。\n 不进自动降级链路，只有节点里显式选它才会用。`,
  rules,
  models: [
    {
      id: "runow-image",
      label: "RunningHub 全能图片2.0（2K 无水印·≈19 积分/张）",
      type: "image",
      mode: ["text", "multiReference"],
      imageRatios: ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"],
    },
  ] satisfies ProviderModel[],
  async generateImage(request: ImageRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(12 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const refs: string[] = [];
    for (const image of (request.images ?? []).slice(0, 6)) {
      refs.push(await toDataUrl(this, image));
    }

    const response = await this.tool.fetch(`${baseUrl}/v1/images/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "runow-image",
        prompt: withRatio(request.prompt, request.ratio),
        n: request.n ?? 1,
        images: refs,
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
      throw new Error(`RunningHub生图失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("RunningHub未返回图片地址");

    return urls.map((url) => ({ mediaType: "image", type: "url", url }) as MediaAsset);
  },
} satisfies ProviderDefinition<typeof rules>;
