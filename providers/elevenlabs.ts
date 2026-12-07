/**
 * ElevenLabs 语音合成（浏览器直连 · elevenlabs.io）
 * 通过本机桥接 127.0.0.1:8095 复用已登录的 ElevenLabs 网页会话取凭据并出 mp3。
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

const version = "1.0.1";

export default {
  id: "elevenlabs",
  label: "ElevenLabs 语音合成",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCI+PHJlY3Qgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0IiByeD0iMTQiIGZpbGw9IiMxRTExMUIiLz48cGF0aCBkPSJNMTggMjBoMjR2MjRIMTh6IiBmaWxsPSJub25lIiBzdHJva2U9IiNmZmYiIHN0cm9rZS13aWR0aD0iNCIvPjwvc3ZnPg==",
  version,
  readme: `用本机已登录的 ElevenLabs 网页出语音（elevenlabs.io → Speech Synthesis）。
需要桥接服务运行（127.0.0.1:8095），并保持浏览器里 elevenlabs.io 处于登录状态（凭据直接从网页 localStorage 取，不用手填 API Key）。
内置 29 个官方音色，输出 mp3（44.1kHz / 128kbps），单次文本上限 4500 字。
ElevenLabs 经典 TTS 没有语速/音量/音调参数，这三项请保持默认值。`,
  rules,
  models: [
    {
      id: "elevenlabs-tts",
      label: "ElevenLabs 语音合成（mp3）",
      type: "audio",
      voices: [
        { title: "George（温暖叙事）", voice: "JBFqnCBsd6RMkjVDRZzb" },
        { title: "Rachel（亲和客服）", voice: "21m00Tcm4TlvDq8ikWAM" },
        { title: "Roger（随性放松）", voice: "CwhRBWXzGAHq8TQ4Fs17" },
        { title: "Sarah（成熟稳重）", voice: "EXAVITQu4vr4xnSDxMaL" },
        { title: "Laura（活泼搞怪）", voice: "FGY2WhTYpPnrIDTdsKH5" },
        { title: "Charlie（自信有力）", voice: "IKne3meq5aSn9XLyUdCD" },
        { title: "Callum（低沉年轻）", voice: "N2lVS1w4EtoT3dr4eOWO" },
        { title: "River（平稳中性）", voice: "SAz9YHcvj6GT2YYXdXww" },
        { title: "Harry（热血战士）", voice: "SOYHLrjzK2X1ezoPC6cr" },
        { title: "Liam（社媒达人）", voice: "TX3LPaxmHKxFdv7VOQHJ" },
        { title: "Alice（清晰教师）", voice: "Xb7hH8MSUJpSbSDYk0k2" },
        { title: "Matilda（专业知性）", voice: "XrExE9yKIg1WjnnlVkGX" },
        { title: "Will（阳光乐观）", voice: "bIHbv24MWmeRgasZH58o" },
        { title: "Jessica（俏皮温暖）", voice: "cgSgspJ2msm6clMCkdW9" },
        { title: "Eric（沉稳可信）", voice: "cjVigY5qzO86Huf0OWal" },
        { title: "Bella（专业明亮）", voice: "hpp4J3VqNfWAUOO0d1Us" },
        { title: "Chris（亲和接地气）", voice: "iP95p4xoKVk53GoZ742B" },
        { title: "Brian（低沉共鸣）", voice: "nPczCjzI2devNBz1zQrb" },
        { title: "Daniel（稳播音）", voice: "onwK4e9ZLuTAKqWW03F9" },
        { title: "Lily（丝绒女声）", voice: "pFZP5JQG7iQjIQuC4Bku" },
        { title: "Adam（浑厚有力）", voice: "pNInz6obpgDQGcFmaJgB" },
        { title: "Bill（睿智成熟）", voice: "pqHfZKP75CvOlQylNhV4" },
        { title: "Domi（沉稳播报）", voice: "AZnzlk1XvdvUeBnXmlld" },
        { title: "Josh（年轻活力）", voice: "TxGEqnHWrfWFTfGW9XjX" },
        { title: "Arnold（浑厚权威）", voice: "VR6AewLTigWG4xSOukaG" },
        { title: "Sam（温和叙事）", voice: "yoZ06aMxZJJ28mfd3POQ" },
        { title: "Elli（灵动女声）", voice: "MF3mGyEYCl7XYWbV9V6O" },
        { title: "Charlotte（优雅女声）", voice: "XB0fDUnXU5powFXDhCwa" },
        { title: "Clyde（低沉磁性）", voice: "2EiwWnXFnvU5JabPnv8n" },
      ],
    },
  ] satisfies ProviderModel[],
  async generateAudio(this: ProviderContext, request: AudioRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(5 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const text = (request.text ?? request.prompt ?? "").trim();
    if (!text) throw new Error("ElevenLabs：请输入要朗读的文本");
    if (request.images?.length) throw new Error("ElevenLabs 语音合成不支持参考图");
    if (request.audios?.length) throw new Error("ElevenLabs 语音合成不支持参考音频");
    if (request.speed !== undefined && Math.abs(request.speed - 1) > 1e-6)
      throw new Error("ElevenLabs 暂不支持语速调节（speed 只能为 1）");
    if (request.volume !== undefined && Math.abs(request.volume) > 1e-6)
      throw new Error("ElevenLabs 暂不支持音量调节（volume 只能为 0）");
    if (request.pitch !== undefined && Math.abs(request.pitch) > 1e-6)
      throw new Error("ElevenLabs 暂不支持音调调节（pitch 只能为 0）");

    const url = `${baseUrl}/v1/audio/speech`;
    const payload = JSON.stringify({
      model: "elevenlabs-tts",
      input: text,
      voice: request.voice || "",
      response_format: request.format || "mp3",
    });

    // 桥接是本地常驻服务（看门狗托管），偶发重启窗口内会 ECONNREFUSED / fetch failed。
    // 这里最多重试 3 次（间隔 3s），避免一次抖动就让整个节点报错；仍失败再给可读的中文提示。
    let res: Response | undefined;
    let lastErr: unknown;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        res = await this.tool.fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: payload,
          signal,
        });
        break;
      } catch (err) {
        lastErr = err;
        if (attempt < 2) await new Promise((r) => setTimeout(r, 3_000));
      }
    }
    if (!res) {
      const raw = String((lastErr as { message?: string })?.message ?? lastErr);
      const offline = /ECONNREFUSED|ECONNRESET|fetch failed|Unable to connect|connection refused/i.test(raw);
      throw new Error(
        offline
          ? `ElevenLabs 语音合成失败：连不上本机桥接 ${baseUrl}（桥接没在跑）。` +
            `请双击 C:\\doubao-bridge\\start-bridge.cmd 启动，等 5~10 秒后点重新生成。原始错误：${raw}`
          : `ElevenLabs 语音合成失败：${raw}`,
      );
    }
    if (!res.ok) {
      let message = `HTTP ${res.status}`;
      try {
        const body = (await res.json()) as { error?: { message?: string } | string };
        message = (typeof body?.error === "string" ? body.error : body?.error?.message) || message;
      } catch { /* 二进制错误体，忽略 */ }
      throw new Error(`ElevenLabs 语音合成失败：${message}`);
    }
    const data = new Uint8Array(await res.arrayBuffer());
    if (data.length < 512) throw new Error("ElevenLabs 返回的音频为空");
    const ctype = (res.headers.get("content-type") || "audio/mpeg").split(";")[0];
    return [{ mediaType: "audio", type: "binary", data, mimeType: ctype } as MediaAsset];
  },
} satisfies ProviderDefinition<typeof rules>;
