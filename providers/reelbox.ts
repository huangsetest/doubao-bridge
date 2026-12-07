/**
 * ReelBox Studio 出片适配器（ToonFlow 媒体供应商）
 *
 * 平台：https://h3.coolhs.com   文档：https://h3.coolhs.com/docs
 * 引擎：MiniMax H3（文生视频 / 图生视频 / 参考素材 / 视频放大）
 * 鉴权：Authorization: Bearer <卡密>
 * 计费：下单即扣一次额度，失败或取消自动退回，成功不退；成片保留 3 天
 *
 * 流程：上传素材拿 ref -> POST /api/v1/jobs 下单 -> 轮询 -> 下载 MP4
 * 说明：档位名与平台 GET /api/v1/presets 返回的 name 完全一致；
 *       family=template 的三个模板走 workflow_id，其余走 preset。
 *
 * 注意：id / label / version / models / rules 必须写成字面量，宿主用静态解析读取它们。
 */

const DEFAULT_BASE = "https://h3.coolhs.com";
/** 文档建议 3-5 秒轮询一次。 */
const POLL_INTERVAL = 4000;
/** 出片总等待上限（文档建议 90 分钟）。 */
const TOTAL_TIMEOUT = 90 * 60 * 1000;
const SUBMIT_TIMEOUT = 60 * 1000;
const UPLOAD_TIMEOUT = 180 * 1000;
const STATUS_TIMEOUT = 60 * 1000;
const DOWNLOAD_TIMEOUT = 600 * 1000;
/** 自选画幅时长边上限，且边长须为 32 的倍数。 */
const MAX_LONG_SIDE = 1440;
const SIDE_STEP = 32;

type PresetSpec = {
  /** 提交给平台的 preset 名（template 家族留空）。 */
  preset?: string;
  /** 目录模板代号，走 workflow_id。 */
  workflowId?: string;
  /** 平台锁死的画幅；自选画幅时留空。 */
  fixedSize?: [number, number];
  /** 允许的时长（秒）；留空表示该档不传时长。 */
  seconds: number[];
  defaultSeconds: number;
  maxImages: number;
  maxVideos: number;
  maxAudios: number;
  /** 放大档：单条 video + height，不要 prompt。 */
  upscale?: boolean;
  /** 动作迁移：1 张角色图 + 1 条驱动视频。 */
  motion?: boolean;
};

const SPECS: Record<string, PresetSpec> = {
  reference: { preset: "reference", seconds: [2, 3, 4, 5, 6, 7, 8], defaultSeconds: 8, maxImages: 8, maxVideos: 3, maxAudios: 3 },
  tail_frame: { preset: "tail_frame", seconds: [2, 3, 4, 5, 6, 7, 8], defaultSeconds: 8, maxImages: 2, maxVideos: 0, maxAudios: 0 },
  standard: { preset: "standard", fixedSize: [1344, 768], seconds: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], defaultSeconds: 15, maxImages: 7, maxVideos: 3, maxAudios: 3 },
  standard_portrait: { preset: "standard_portrait", fixedSize: [768, 1344], seconds: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], defaultSeconds: 15, maxImages: 7, maxVideos: 3, maxAudios: 3 },
  plus_20: { preset: "plus_20", fixedSize: [1184, 672], seconds: [20], defaultSeconds: 20, maxImages: 9, maxVideos: 3, maxAudios: 3 },
  plus_20_portrait: { preset: "plus_20_portrait", fixedSize: [672, 1184], seconds: [20], defaultSeconds: 20, maxImages: 9, maxVideos: 3, maxAudios: 3 },
  plus_30: { preset: "plus_30", fixedSize: [1184, 672], seconds: [30], defaultSeconds: 30, maxImages: 9, maxVideos: 3, maxAudios: 3 },
  plus_30_portrait: { preset: "plus_30_portrait", fixedSize: [672, 1184], seconds: [30], defaultSeconds: 30, maxImages: 9, maxVideos: 3, maxAudios: 3 },
  martial_arts: { workflowId: "martial_arts", fixedSize: [1344, 768], seconds: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], defaultSeconds: 8, maxImages: 9, maxVideos: 3, maxAudios: 3 },
  dialogue_scene: { workflowId: "dialogue_scene", fixedSize: [1344, 768], seconds: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], defaultSeconds: 8, maxImages: 9, maxVideos: 3, maxAudios: 3 },
  mood_film: { workflowId: "mood_film", fixedSize: [1184, 672], seconds: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], defaultSeconds: 8, maxImages: 9, maxVideos: 3, maxAudios: 3 },
  motion_transfer: { preset: "motion_transfer", seconds: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], defaultSeconds: 8, maxImages: 1, maxVideos: 1, maxAudios: 0, motion: true },
  upscale: { preset: "upscale", seconds: [], defaultSeconds: 0, maxImages: 0, maxVideos: 1, maxAudios: 0, upscale: true },
};

const rules = [
  {
    type: "input",
    field: "apiKey" as const,
    title: "卡密（形如 7PQ9-8Z2M-4DJQ）",
    value: "",
    props: { type: "password", showPassword: true, autocomplete: "off" },
  },
  {
    type: "input",
    field: "baseUrl" as const,
    title: "站点地址",
    value: "https://h3.coolhs.com",
    props: { placeholder: "https://h3.coolhs.com" },
  },
] as const;

const version = "2.1.3";

function normalizeBase(value: unknown): string {
  const raw = typeof value === "string" && value.trim() ? value.trim() : DEFAULT_BASE;
  return raw.replace(/\/+$/, "").replace(/\/api\/v1$/i, "").replace(/\/v1$/i, "");
}

function normalizeCard(value: unknown): string {
  if (typeof value !== "string") return "";
  return value.trim().replace(/^Bearer\s+/i, "").trim();
}

function mergedSignal(context: ProviderContext, timeoutMs: number): AbortSignal {
  const timeout = AbortSignal.timeout(timeoutMs);
  return context.signal ? AbortSignal.any([timeout, context.signal]) : timeout;
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  return new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, ms);
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    signal.addEventListener("abort", abort, { once: true });
  });
}

async function errorText(response: { status: number; text(): Promise<string> }): Promise<string> {
  let raw = "";
  try {
    raw = await response.text();
  } catch {
    raw = "";
  }
  if (!raw) return `HTTP ${response.status}`;
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const message = typeof parsed.message === "string" ? parsed.message : "";
    const code = typeof parsed.error === "string" ? parsed.error : "";
    if (code === "invalid_card") return "卡密无效或已停用，请到 h3.coolhs.com 顶栏核对当前卡密";
    if (code === "card_exhausted") return "这张卡密的次数已用完或已过期，无法再下单（查任务和取成片不受影响）";
    if (message && code) return `HTTP ${response.status}（${code}）：${message}`;
    if (message) return `HTTP ${response.status}：${message}`;
    const detail = parsed.detail;
    if (typeof detail === "string" && detail) return `HTTP ${response.status}：${detail}`;
    if (detail && typeof detail === "object") return `HTTP ${response.status}：${JSON.stringify(detail).slice(0, 200)}`;
  } catch {
    // 非 JSON，原样截断返回
  }
  return `HTTP ${response.status}：${raw.slice(0, 200)}`;
}

async function requestJson(context: ProviderContext, url: string, init: RequestInit, timeoutMs: number): Promise<Record<string, unknown>> {
  const signal = mergedSignal(context, timeoutMs);
  const response = await context.tool.fetch(url, { ...init, signal });
  if (!response.ok) throw new Error(await errorText(response));
  const payload = await response.json();
  if (!payload || typeof payload !== "object") throw new Error("平台返回的内容不是有效 JSON");
  return payload as Record<string, unknown>;
}

const EXTENSIONS: Record<string, string> = {
  "image/png": "png",
  "image/jpeg": "jpg",
  "image/webp": "webp",
  "image/gif": "gif",
  "image/bmp": "bmp",
  "video/mp4": "mp4",
  "video/quicktime": "mov",
  "video/webm": "webm",
  "audio/mpeg": "mp3",
  "audio/mp3": "mp3",
  "audio/wav": "wav",
  "audio/x-wav": "wav",
  "audio/mp4": "m4a",
  "audio/aac": "aac",
  "audio/ogg": "ogg",
};

function extensionOf(mimeType: string, fallback: string): string {
  return EXTENSIONS[mimeType.toLowerCase()] || fallback;
}

/** 把任意来源的素材统一成可上传的字节。 */
async function mediaBytes(
  context: ProviderContext,
  input: MediaInput,
  fallbackMime: string,
  timeoutMs: number,
): Promise<{ data: Uint8Array; mimeType: string }> {
  if (input.type === "binary") {
    return { data: input.data, mimeType: input.mimeType || fallbackMime };
  }
  if (input.type === "base64") {
    const trimmed = input.data.trim();
    const matched = /^data:([^;,]+);base64,([\s\S]*)$/i.exec(trimmed);
    const payload = (matched ? matched[2] : trimmed).replace(/\s/g, "");
    if (!payload) throw new Error("参考素材内容为空");
    // 宿主沙箱没有 atob，只能走注入的 Buffer
    const data = new Uint8Array(Buffer.from(payload, "base64"));
    return { data, mimeType: input.mimeType || (matched ? matched[1].toLowerCase() : fallbackMime) };
  }
  const url = typeof input.url === "string" ? input.url.trim() : "";
  if (!/^https?:\/\//i.test(url)) throw new Error("参考素材地址需要是 HTTP 或 HTTPS 地址");
  const signal = mergedSignal(context, timeoutMs);
  const response = await context.tool.fetch(url, { signal });
  if (!response.ok) throw new Error(`读取素材失败（HTTP ${response.status}）`);
  const contentType = response.headers.get("content-type") || "";
  return {
    data: new Uint8Array(await response.arrayBuffer()),
    mimeType: input.mimeType || contentType.split(";")[0].trim() || fallbackMime,
  };
}

/** 上传素材换取平台内可用的 ref。 */
async function upload(
  context: ProviderContext,
  base: string,
  card: string,
  path: string,
  field: string,
  input: MediaInput,
  fallbackMime: string,
): Promise<string> {
  const media = await mediaBytes(context, input, fallbackMime, UPLOAD_TIMEOUT);
  // 宿主沙箱不保证有 FormData / File，这里手搓 multipart。
  const boundary = `----toonflow${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`;
  const filename = `ref.${extensionOf(media.mimeType, "bin")}`;
  const encoder = new TextEncoder();
  const head = encoder.encode(
    `--${boundary}\r\nContent-Disposition: form-data; name="${field}"; filename="${filename}"\r\nContent-Type: ${media.mimeType}\r\n\r\n`,
  );
  const tail = encoder.encode(`\r\n--${boundary}--\r\n`);
  const body = new Blob([head, media.data, tail]);
  const payload = await requestJson(context, `${base}${path}`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${card}`,
      "Content-Type": `multipart/form-data; boundary=${boundary}`,
    },
    body,
  }, UPLOAD_TIMEOUT);
  const items = Array.isArray(payload.items) ? payload.items : [];
  for (const item of items) {
    if (item && typeof item === "object") {
      const ref = (item as Record<string, unknown>).ref;
      if (typeof ref === "string" && ref) return ref;
    }
  }
  const single = payload.ref;
  if (typeof single === "string" && single) return single;
  const data = payload.data && typeof payload.data === "object" ? (payload.data as Record<string, unknown>) : undefined;
  if (data && typeof data.ref === "string" && data.ref) return data.ref;
  throw new Error("素材上传成功但平台没有返回 ref");
}

/** 按画面比例算出自选画幅尺寸：长边 1440，两边对齐 32。 */
function sizeFromRatio(ratio: string | undefined): { width: number; height: number } | undefined {
  if (!ratio) return undefined;
  const matched = /^(\d{1,2}):(\d{1,2})$/.exec(ratio.trim());
  if (!matched) return undefined;
  const ratioWidth = Number(matched[1]);
  const ratioHeight = Number(matched[2]);
  if (!ratioWidth || !ratioHeight) return undefined;
  const align = (value: number) => Math.max(SIDE_STEP, Math.round(value / SIDE_STEP) * SIDE_STEP);
  if (ratioWidth >= ratioHeight) {
    return { width: MAX_LONG_SIDE, height: Math.min(MAX_LONG_SIDE, align((MAX_LONG_SIDE * ratioHeight) / ratioWidth)) };
  }
  return { width: Math.min(MAX_LONG_SIDE, align((MAX_LONG_SIDE * ratioWidth) / ratioHeight)), height: MAX_LONG_SIDE };
}

/** 把平台返回的失败原因翻成能直接照做的提示（分类沿用官网前端的判定规则）。 */
function friendlyFailure(raw: string): string {
  const reason = raw.trim() || "平台没有返回失败原因";
  if (/当前尺寸或时长无法生成|显存|画面开得太大|out of memory|\boom\b|vram|allocation on device|cuda/i.test(reason)) {
    return `${reason}｜本次未出片，次数已退回。这一档对显存压力大（30 秒档尤其容易踩到），建议改用 20 秒或 15 秒档，或换横屏版本。`;
  }
  if (/超时|timeout/i.test(reason)) return `${reason}｜生成超时，次数已退回，可以直接再试一次。`;
  if (/没有拿到视频|no video/i.test(reason)) return `${reason}｜本次未出片，次数已退回，建议重试。`;
  if (/不支持画面描述|no node for text|exposes no node/i.test(reason)) return `${reason}｜这一档不接受画面描述，请把提示词清空。`;
  if (/余额不足|insufficient|top up/i.test(reason)) return `${reason}｜卡密额度不足或平台维护中，次数已退回。`;
  return `${reason}｜本次未出片；平台对失败的订单会自动退回次数。`;
}

/** 适配器把素材作为 ref 随请求传，画布里的 {{ref N}} 占位要换成平台认的引用写法。 */
function translateRefs(prompt: string, template: boolean): string {
  return prompt.replace(/\{\{\s*ref\s*(\d+)\s*\}\}/gi, (_matched, index: string) =>
    template ? `<Picture ${index}>` : `@图片${index}`,
  );
}

/** 放大档的清晰度：短边像素，只接受 480 / 720 / 1080。 */
function upscaleHeight(resolution: string | undefined): number {
  const matched = /(\d{3,4})/.exec((resolution ?? "").trim());
  const value = matched ? Number(matched[1]) : 1080;
  const allowed = [480, 720, 1080];
  if (allowed.includes(value)) return value;
  return allowed.reduce((best, item) => (Math.abs(item - value) < Math.abs(best - value) ? item : best), 720);
}

export default {
  id: "reelbox",
  label: "ReelBox 出片",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCI+PHJlY3Qgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0IiByeD0iMTQiIGZpbGw9IiMyNTYzRUIiLz48cGF0aCBkPSJNMjUgMTkuNSA0NSAzMiAyNSA0NC41eiIgZmlsbD0iI2ZmZiIvPjwvc3ZnPg==",
  version,
  readme: `## ReelBox 出片

底层引擎 MiniMax H3，支持文生视频 / 图生视频 / 参考素材 / 视频放大，按卡密计费。

**卡密获取**：登录 [h3.coolhs.com](https://h3.coolhs.com) 后，网页顶栏会显示剩余次数，卡密形如 \`7PQ9-8Z2M-4DJQ\`。

**计费说明**：下单即扣一次额度，失败或取消自动退回；成片保留 3 天，请及时下载。

**素材引用**：内置档在描述里用 \`@图片1\`，目录模板用 \`<Picture 1>\`；画布里的 \`{{ref N}}\` 会被自动换成对应写法。

**注意**：30 秒档对显存压力最大，平台偶发「当前尺寸或时长无法生成」，失败的订单平台会自动退回次数；经常失败就降到 20 秒或 15 秒档。`,
  rules,
  models: [
    {
      id: "reference",
      label: "贴合参考图（2-8 秒 · 自选画幅）",
      type: "video",
      mode: ["text", "singleImage", "startFrameOptional", ["imageReference:8", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      imageRatios: ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8], resolution: ["自适应（长边 1440）"] }],
    },
    {
      id: "tail_frame",
      label: "首尾过渡（2-8 秒）",
      type: "video",
      mode: ["startEndRequired"],
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8], resolution: ["自适应（长边 1440）"] }],
    },
    {
      id: "standard",
      label: "15 秒 · 横屏 1344×768",
      type: "video",
      mode: ["text", ["imageReference:7", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], resolution: ["1344x768"] }],
    },
    {
      id: "standard_portrait",
      label: "15 秒 · 竖屏 768×1344",
      type: "video",
      mode: ["text", ["imageReference:7", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], resolution: ["768x1344"] }],
    },
    {
      id: "plus_20",
      label: "20 秒 · 横屏 1184×672",
      type: "video",
      mode: ["text", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [20], resolution: ["1184x672"] }],
    },
    {
      id: "plus_20_portrait",
      label: "20 秒 · 竖屏 672×1184",
      type: "video",
      mode: ["text", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [20], resolution: ["672x1184"] }],
    },
    {
      id: "plus_30",
      label: "30 秒 · 横屏 1184×672（较吃显存）",
      type: "video",
      mode: ["text", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [30], resolution: ["1184x672"] }],
    },
    {
      id: "plus_30_portrait",
      label: "30 秒 · 竖屏 672×1184（较吃显存）",
      type: "video",
      mode: ["text", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [30], resolution: ["672x1184"] }],
    },
    {
      id: "martial_arts",
      label: "模板 · 武打动作（2-15 秒 · 1344×768）",
      type: "video",
      mode: ["text", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], resolution: ["1344x768"] }],
    },
    {
      id: "dialogue_scene",
      label: "模板 · 文戏对白（2-15 秒 · 1344×768）",
      type: "video",
      mode: ["text", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], resolution: ["1344x768"] }],
    },
    {
      id: "mood_film",
      label: "模板 · 氛围短片（2-15 秒 · 1184×672）",
      type: "video",
      mode: ["text", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], resolution: ["1184x672"] }],
    },
    {
      id: "motion_transfer",
      label: "动作迁移 · 1 角色图 + 1 驱动视频",
      type: "video",
      mode: [["imageReference:1", "videoReference:1"]],
      durationResolutionMap: [{ duration: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], resolution: ["竖屏 720x1280"] }],
    },
    {
      id: "upscale",
      label: "视频变清晰 · SeedVR2（480/720/1080）",
      type: "video",
      mode: [["videoReference:1"]],
      durationResolutionMap: [{ duration: [0], resolution: ["1080", "720", "480"] }],
    },
  ] satisfies ProviderModel[],

  async generateVideo(this: ProviderContext, request: VideoRequest): Promise<MediaAsset[]> {
    this.signal?.throwIfAborted();
    const card = normalizeCard(this.config.apiKey);
    if (!card) throw new Error("请先在媒体模型设置里填写 ReelBox 卡密");
    const base = normalizeBase(this.config.baseUrl);
    const model = typeof request.model === "string" ? request.model.trim() : "";
    const spec = SPECS[model];
    if (!spec) throw new Error(`不认识的出片档位：${model}`);

    const rawPrompt = typeof request.prompt === "string" ? request.prompt.trim() : "";
    const prompt = translateRefs(rawPrompt, Boolean(spec.workflowId));
    const images = [...(request.images ?? [])];
    const videos = [...(request.videos ?? [])];
    const audios = [...(request.audios ?? [])];
    const frames: MediaInput[] = [];
    if (request.firstFrame) frames.push(request.firstFrame);
    if (request.lastFrame) frames.push(request.lastFrame);
    if (frames.length) images.unshift(...frames);

    if (spec.upscale) {
      if (!videos.length) throw new Error("视频变清晰需要上传一条待处理的视频");
      if (videos.length > 1) throw new Error("视频变清晰一次只能处理一条视频");
      if (images.length) throw new Error("视频变清晰不需要参考图");
    } else if (spec.motion) {
      if (images.length !== 1) throw new Error("动作迁移需要且只需要 1 张角色图");
      if (videos.length !== 1) throw new Error("动作迁移需要且只需要 1 条驱动视频");
    } else {
      if (images.length > spec.maxImages) throw new Error(`${model} 最多支持 ${spec.maxImages} 张参考图`);
      if (videos.length > spec.maxVideos) throw new Error(`${model} 最多支持 ${spec.maxVideos} 条参考视频`);
      if (audios.length > spec.maxAudios) throw new Error(`${model} 最多支持 ${spec.maxAudios} 段参考音频`);
      if (!prompt && !images.length && !videos.length) throw new Error("请填写视频描述，或至少上传一张参考图");
      if (audios.length && !images.length && !videos.length) throw new Error("参考音频不能单独使用，请同时提供参考图或参考视频");
    }

    this.signal?.throwIfAborted();

    // 1. 上传素材换取平台 ref
    const imageRefs: string[] = [];
    for (const image of images) {
      imageRefs.push(await upload(this, base, card, "/api/v1/uploads", "files", image, "image/png"));
    }
    const videoRefs: string[] = [];
    for (const video of videos) {
      videoRefs.push(await upload(this, base, card, "/api/v1/uploads/video", "file", video, "video/mp4"));
    }
    const audioRefs: string[] = [];
    for (const audio of audios) {
      audioRefs.push(await upload(this, base, card, "/api/v1/uploads/audio", "file", audio, "audio/mpeg"));
    }

    // 2. 组装下单参数（平台字段名：images / ref_videos / ref_audios / video）
    const body: Record<string, unknown> = {};
    if (spec.workflowId) body.workflow_id = spec.workflowId;
    else body.preset = spec.preset;
    if (prompt && !spec.upscale) body.prompt = prompt;
    if (imageRefs.length) body.images = imageRefs;
    if (spec.upscale || spec.motion) {
      body.video = videoRefs[0] ?? "";
    } else if (videoRefs.length) {
      body.ref_videos = videoRefs;
    }
    if (audioRefs.length) body.ref_audios = audioRefs;

    if (spec.upscale) {
      body.height = upscaleHeight(request.resolution);
    }
    // 自选画幅：只有 direct 家族（reference / tail_frame）认 width/height。
    if (!spec.upscale && !spec.fixedSize && !spec.motion) {
      const size = sizeFromRatio(request.ratio);
      if (size) {
        body.width = size.width;
        body.height = size.height;
      }
    }

    if (spec.seconds.length) {
      let seconds = request.duration !== undefined ? Math.round(Number(request.duration)) : spec.defaultSeconds;
      if (!Number.isFinite(seconds) || seconds <= 0) seconds = spec.defaultSeconds;
      if (!spec.seconds.includes(seconds)) {
        seconds = spec.seconds.reduce((best, value) => (Math.abs(value - seconds) < Math.abs(best - seconds) ? value : best), spec.seconds[0]);
      }
      if (seconds > 0) body.seconds = seconds;
    }

    const idempotencyKey = `toonflow-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    const jobPayload = await requestJson(this, `${base}/api/v1/jobs`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${card}`,
        "Content-Type": "application/json",
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify(body),
    }, SUBMIT_TIMEOUT);

    const job = jobPayload.job && typeof jobPayload.job === "object" ? (jobPayload.job as Record<string, unknown>) : undefined;
    const jobId = job && typeof job.id === "string" ? job.id : "";
    if (!jobId) throw new Error("下单成功但平台没有返回任务编号");

    // 3. 轮询直到出片
    let current = job as Record<string, unknown>;
    const deadline = Date.now() + TOTAL_TIMEOUT;
    while (true) {
      const status = String(current.status ?? "").toLowerCase();
      if (status === "done" || status === "completed" || status === "success") break;
      if (status === "failed" || status === "error") {
        throw new Error(friendlyFailure(typeof current.error === "string" ? current.error : ""));
      }
      if (status === "cancelled" || status === "canceled") throw new Error("任务已被取消，次数已退回。");
      if (Date.now() > deadline) throw new Error("等待出片超时（90 分钟），任务可能仍在平台排队，可稍后到网页查看");
      await sleep(POLL_INTERVAL, mergedSignal(this, STATUS_TIMEOUT + POLL_INTERVAL));
      this.signal?.throwIfAborted();
      const payload = await requestJson(this, `${base}/api/v1/jobs/${encodeURIComponent(jobId)}`, {
        headers: { Authorization: `Bearer ${card}` },
      }, STATUS_TIMEOUT);
      const next = payload.job && typeof payload.job === "object" ? (payload.job as Record<string, unknown>) : payload;
      current = next;
    }

    // 4. 取回 MP4
    const signal = mergedSignal(this, DOWNLOAD_TIMEOUT);
    const response = await this.tool.fetch(`${base}/api/v1/jobs/${encodeURIComponent(jobId)}/video?download=1`, {
      headers: { Authorization: `Bearer ${card}` },
      signal,
    });
    if (!response.ok) throw new Error(`下载成片失败（HTTP ${response.status}）：${await errorText(response)}`);
    const data = new Uint8Array(await response.arrayBuffer());
    if (!data.length) throw new Error("平台返回的成片是空文件");
    return [{ mediaType: "video", type: "binary", data, mimeType: "video/mp4" }];
  },
} satisfies ProviderDefinition<typeof rules>;
