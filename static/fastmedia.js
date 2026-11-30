/* [담당 C] 브라우저에서 강의 영상을 아주 작게 줄이는 도구 (서버가 약해서 무거운 일은 브라우저가 한다)
 *
 * 1) sniff      : 파일이 MP4인지 MPEG-TS(이름만 .mp4인 녹화 파일이 많음)인지 앞부분으로 판단
 * 2) demuxTS    : MPEG-TS에서 소리(AAC/ADTS)만 꺼내고, 일정 간격으로 화면 키프레임을 디코딩해 바뀐 화면만 캡처
 * 3) toSpeechOgg: AAC 소리를 받아쓰기용 16kHz 모노 Opus(24kbps)로 다시 압축 → 1시간 ≈ 11MB
 *                 (WebCodecs 사용. 지원하지 않는 브라우저면 null을 돌려주고 AAC를 그대로 올린다)
 */
(() => {
  const SR = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---------- 1) 형식 판단 ----------
  async function sniff(f) {
    const b = new Uint8Array(await f.slice(0, 400).arrayBuffer());
    if (b[0] === 0x47 && b[188] === 0x47) return { kind: "ts", size: 188, skip: 0 };
    if (b[4] === 0x47 && b[196] === 0x47) return { kind: "ts", size: 192, skip: 4 }; // M2TS(블루레이·캠코더)
    return { kind: "mp4" };
  }

  // ---------- 장면이 바뀐 화면만 남기기 (64x36 회색조 비교) ----------
  function sceneFilter(maxFrames) {
    const sw = 64, sh = 36;
    const small = document.createElement("canvas");
    small.width = sw; small.height = sh;
    const sctx = small.getContext("2d", { willReadFrequently: true });
    const big = document.createElement("canvas");
    const bctx = big.getContext("2d");
    let prev = null;
    const frames = [];
    return {
      frames,
      async offer(src, w, h, t) {
        sctx.drawImage(src, 0, 0, sw, sh);
        const px = sctx.getImageData(0, 0, sw, sh).data;
        const gray = new Float32Array(sw * sh);
        for (let i = 0; i < gray.length; i++) gray[i] = px[i * 4] * 0.3 + px[i * 4 + 1] * 0.59 + px[i * 4 + 2] * 0.11;
        let changed = !prev;
        if (prev) {
          let n = 0;
          for (let i = 0; i < gray.length; i++) if (Math.abs(gray[i] - prev[i]) > 30) n++;
          changed = n / gray.length > 0.03;
        }
        if (!changed) return;
        prev = gray;
        big.width = 960; big.height = Math.round(960 * (h / w || 9 / 16));
        bctx.drawImage(src, 0, 0, big.width, big.height);
        const blob = await new Promise((r) => big.toBlob(r, "image/jpeg", 0.7));
        if (blob) frames.push(new File([blob], `frame_${String(Math.round(t)).padStart(6, "0")}.jpg`, { type: "image/jpeg" }));
      },
      result() {
        if (frames.length <= maxFrames) return frames;
        const keep = [];
        for (let i = 0; i < maxFrames; i++) keep.push(frames[Math.round(i * (frames.length - 1) / (maxFrames - 1))]);
        return keep;
      },
    };
  }

  // ---------- 2) MPEG-TS 읽기 ----------
  // H.264 SPS에서 WebCodecs 코덱 이름(avc1.PPCCLL)을 만든다
  function avcCodec(au) {
    for (let i = 0; i + 4 < au.length; i++) {
      if (au[i] === 0 && au[i + 1] === 0 && au[i + 2] === 1 && (au[i + 3] & 0x1f) === 7) {
        const h = (x) => x.toString(16).padStart(2, "0");
        return "avc1." + h(au[i + 4]) + h(au[i + 5]) + h(au[i + 6]);
      }
    }
    return null;
  }
  function hasIDR(au) {
    for (let i = 0; i + 3 < au.length; i++) {
      if (au[i] === 0 && au[i + 1] === 0 && au[i + 2] === 1 && (au[i + 3] & 0x1f) === 5) return true;
    }
    return false;
  }
  const concat = (parts, len) => {
    const out = new Uint8Array(len);
    let o = 0;
    for (const p of parts) { out.set(p, o); o += p.length; }
    return out;
  };

  async function demuxTS(f, fmt, { onProgress = () => {}, maxFrames = 150, wantFrames = true } = {}) {
    const PS = fmt.size, SK = fmt.skip;
    let pmtPid = -1, audioPid = -1, videoPid = -1, audioType = 0, videoType = 0;
    const pes = {};                 // pid → { parts, len }
    const audioParts = [];
    let audioLen = 0, firstPts = null, lastPts = 0;
    const scene = wantFrames ? sceneFilter(maxFrames) : null;
    let decoder = null, decoderFailed = !wantFrames || !("VideoDecoder" in window);
    let lastShot = -1e9, decodeWaiter = null;

    const pts = (p, o) => ((p[o] >> 1) & 7) * 1073741824 + p[o + 1] * 4194304 + ((p[o + 2] >> 1) * 32768)
      + p[o + 3] * 128 + (p[o + 4] >> 1);

    async function shoot(au, t) {
      if (decoderFailed) return;
      try {
        if (!decoder) {
          const codec = avcCodec(au);
          if (!codec) return;
          decoder = new VideoDecoder({
            output: async (frame) => {
              try { await scene.offer(frame, frame.displayWidth, frame.displayHeight, frame.timestamp / 1e6); }
              finally { frame.close(); if (decodeWaiter) { decodeWaiter(); decodeWaiter = null; } }
            },
            error: () => { decoderFailed = true; if (decodeWaiter) { decodeWaiter(); decodeWaiter = null; } },
          });
          const cfg = { codec, optimizeForLatency: true };
          const ok = await VideoDecoder.isConfigSupported(cfg).catch(() => ({ supported: false }));
          if (!ok.supported) { decoderFailed = true; return; }
          decoder.configure(cfg);
        }
        const done = new Promise((r) => { decodeWaiter = r; });
        decoder.decode(new EncodedVideoChunk({ type: "key", timestamp: Math.round(t * 1e6), data: au }));
        await Promise.race([decoder.flush().then(() => done), sleep(3000)]);
      } catch (e) {
        decoderFailed = true;
      }
    }

    async function finishPES(pid) {
      const cur = pes[pid];
      if (!cur || !cur.len) return;
      const p = concat(cur.parts, cur.len);
      pes[pid] = null;
      if (p[0] !== 0 || p[1] !== 0 || p[2] !== 1) return;
      const hdrLen = p[8], flags = p[7];
      const body = p.subarray(9 + hdrLen);
      const t = flags & 0x80 ? pts(p, 9) / 90000 : null;
      if (pid === audioPid) {
        audioParts.push(body);
        audioLen += body.length;
      } else if (pid === videoPid) {
        // 녹화 장비에 따라 한 화면이 여러 PES(슬라이스)로 나뉘어 온다. 시각(PTS)이 같거나 없는 조각은
        // 이어 붙여 한 장면을 다 모은 뒤 디코딩한다(일부만 디코딩하면 아래쪽이 검게 나온다).
        if (t !== null && au && t !== au.t) await flushAU();
        if (!au) {
          if (t === null) return;
          au = { t, parts: [], len: 0 };
        }
        au.parts.push(body.slice());
        au.len += body.length;
      }
    }

    let au = null;
    async function flushAU() {
      const cur = au;
      au = null;
      if (!cur) return;
      const t = cur.t;
      if (firstPts === null) firstPts = t;
      lastPts = Math.max(lastPts, t);
      // 지금까지 읽은 양으로 전체 길이를 어림해서 캡처 간격(3~20초)을 정한다
      const est = (t - firstPts) / Math.max(readFrac, 0.01);
      const step = Math.min(20, Math.max(3, est / 400));
      if (decoderFailed || t - lastShot < step) return;
      const data = concat(cur.parts, cur.len);
      if (!hasIDR(data)) return;
      lastShot = t;
      await shoot(data, t - firstPts);
    }

    function parseSection(payload, pusi) {
      let o = pusi ? 1 + payload[0] : 0;
      return payload.subarray(o);
    }

    const CH = 4 * 1024 * 1024 - ((4 * 1024 * 1024) % PS);
    let readFrac = 0, carry = new Uint8Array(0);
    for (let off = 0; off < f.size; off += CH) {
      const fresh = new Uint8Array(await f.slice(off, off + CH).arrayBuffer());
      const buf = carry.length ? concat([carry, fresh], carry.length + fresh.length) : fresh;
      let i = 0;
      for (; i + PS <= buf.length; i += PS) {
        const k = i + SK;
        if (buf[k] !== 0x47) {  // 동기가 어긋나면 다음 0x47을 찾는다
          let j = k + 1;
          while (j < buf.length && buf[j] !== 0x47) j++;
          i = j - SK - PS;
          continue;
        }
        const pusi = buf[k + 1] & 0x40, pid = ((buf[k + 1] & 0x1f) << 8) | buf[k + 2], afc = (buf[k + 3] >> 4) & 3;
        let o = k + 4;
        if (afc & 2) o += 1 + buf[k + 4];
        if (!(afc & 1) || o >= k + 188) continue;
        const payload = buf.subarray(o, k + 188);
        if (pid === 0 && pmtPid < 0) {                       // PAT → PMT 위치
          const s = parseSection(payload, pusi);
          const end = Math.min(3 + (((s[1] & 0x0f) << 8) | s[2]) - 4, s.length);
          for (let x = 8; x + 4 <= end; x += 4) {
            const prog = (s[x] << 8) | s[x + 1];
            if (prog) { pmtPid = ((s[x + 2] & 0x1f) << 8) | s[x + 3]; break; }
          }
        } else if (pid === pmtPid && audioPid < 0) {         // PMT → 소리·영상 위치
          const s = parseSection(payload, pusi);
          const end = Math.min(3 + (((s[1] & 0x0f) << 8) | s[2]) - 4, s.length);
          let x = 12 + (((s[10] & 0x0f) << 8) | s[11]);
          while (x + 5 <= end) {
            const type = s[x], epid = ((s[x + 1] & 0x1f) << 8) | s[x + 2];
            if (audioPid < 0 && (type === 0x0f || type === 0x03 || type === 0x04)) { audioPid = epid; audioType = type; }
            if (videoPid < 0 && type === 0x1b) { videoPid = epid; videoType = type; }
            x += 5 + (((s[x + 3] & 0x0f) << 8) | s[x + 4]);
          }
        } else if (pid === audioPid || (pid === videoPid && !decoderFailed)) {
          if (pusi) await finishPES(pid);
          if (pusi || pes[pid]) {
            const cur = pes[pid] || (pes[pid] = { parts: [], len: 0 });
            cur.parts.push(payload.slice());
            cur.len += payload.length;
          }
        }
      }
      carry = buf.slice(i);
      readFrac = Math.min((off + fresh.length) / f.size, 1);
      onProgress(readFrac);
    }
    await finishPES(audioPid);
    if (videoPid >= 0) { await finishPES(videoPid); await flushAU(); }
    if (decoder) { try { decoder.close(); } catch (e) { /* 이미 닫힘 */ } }
    if (audioPid < 0 || !audioLen) throw new Error("TS: 소리 트랙을 찾지 못함");
    const isMp3 = audioType !== 0x0f;
    const audio = new Blob(audioParts, { type: isMp3 ? "audio/mpeg" : "audio/aac" });
    return {
      audio, isMp3,
      duration: firstPts !== null ? lastPts - firstPts : 0,
      frames: scene ? scene.result() : [],
      videoDecoded: !decoderFailed && !!decoder,
    };
  }

  // ---------- 3) 받아쓰기용 Opus(Ogg)로 다시 압축 ----------
  const CRC = (() => {
    const t = new Uint32Array(256);
    for (let i = 0; i < 256; i++) {
      let r = i << 24;
      for (let j = 0; j < 8; j++) r = r & 0x80000000 ? (r << 1) ^ 0x04c11db7 : r << 1;
      t[i] = r >>> 0;
    }
    return t;
  })();
  function oggPage(packets, granule, serial, seq, type) {
    const lacing = [];
    for (const p of packets) {
      let n = p.length;
      while (n >= 255) { lacing.push(255); n -= 255; }
      lacing.push(n);
    }
    const bodyLen = packets.reduce((s, p) => s + p.length, 0);
    const page = new Uint8Array(27 + lacing.length + bodyLen);
    const dv = new DataView(page.buffer);
    page.set([0x4f, 0x67, 0x67, 0x53, 0, type]);
    dv.setUint32(6, granule % 4294967296, true);
    dv.setUint32(10, Math.floor(granule / 4294967296), true);
    dv.setUint32(14, serial, true);
    dv.setUint32(18, seq, true);
    page[26] = lacing.length;
    page.set(lacing, 27);
    let o = 27 + lacing.length;
    for (const p of packets) { page.set(p, o); o += p.length; }
    let crc = 0;
    for (let i = 0; i < page.length; i++) crc = ((crc << 8) ^ CRC[((crc >>> 24) ^ page[i]) & 0xff]) >>> 0;
    dv.setUint32(22, crc, true);
    return page;
  }

  // ADTS 묶음에서 프레임을 하나씩 꺼낸다
  function* adtsFrames(u8) {
    let i = 0;
    while (i + 7 <= u8.length) {
      if (u8[i] !== 0xff || (u8[i + 1] & 0xf0) !== 0xf0) { i++; continue; }
      const len = ((u8[i + 3] & 3) << 11) | (u8[i + 4] << 3) | (u8[i + 5] >> 5);
      if (len < 7 || i + len > u8.length) break;
      yield u8.subarray(i, i + len);
      i += len;
    }
  }

  async function toSpeechOgg(adtsBlob, name, onProgress = () => {}) {
    if (!("AudioDecoder" in window) || !("AudioEncoder" in window)) return null;
    const u8 = new Uint8Array(await adtsBlob.arrayBuffer());
    const first = adtsFrames(u8).next().value;
    if (!first) return null;
    const aot = (first[2] >> 6) + 1, sfi = (first[2] >> 2) & 15, ch = ((first[2] & 1) << 2) | (first[3] >> 6);
    const inRate = SR[sfi], inCh = ch || 2, OUT = 16000;
    const asc = new Uint8Array([(aot << 3) | (sfi >> 1), ((sfi & 1) << 7) | ((ch || 2) << 3)]);
    const decCfg = { codec: "mp4a.40.2", sampleRate: inRate, numberOfChannels: inCh, description: asc };
    const encCfg = { codec: "opus", sampleRate: OUT, numberOfChannels: 1, bitrate: 24000 };
    const [d, e] = await Promise.all([
      AudioDecoder.isConfigSupported(decCfg).catch(() => ({})),
      AudioEncoder.isConfigSupported(encCfg).catch(() => ({})),
    ]);
    if (!d.supported || !e.supported) return null;

    const packets = [];
    let head = null, failed = null;
    const encoder = new AudioEncoder({
      output: (chunk, meta) => {
        if (!head && meta && meta.decoderConfig && meta.decoderConfig.description) {
          head = new Uint8Array(meta.decoderConfig.description);
        }
        const b = new Uint8Array(chunk.byteLength);
        chunk.copyTo(b);
        packets.push([b, Math.round((chunk.duration || 20000) * 48 / 1000)]);
      },
      error: (err) => { failed = err; },
    });
    encoder.configure(encCfg);

    // 모노로 합치고 16kHz로 바꾼다(선형 보간, 조각 사이 위치를 이어 감)
    const ratio = inRate / OUT;
    let pos = 0, tail = 0, outTs = 0;
    const decoder = new AudioDecoder({
      output: (ad) => {
        const n = ad.numberOfFrames, chs = ad.numberOfChannels;
        const mono = new Float32Array(n);
        const tmp = new Float32Array(n);
        for (let c = 0; c < chs; c++) {
          ad.copyTo(tmp, { planeIndex: c, format: "f32-planar" });
          for (let i = 0; i < n; i++) mono[i] += tmp[i] / chs;
        }
        ad.close();
        const outN = Math.floor((n - pos) / ratio);
        if (outN <= 0) { pos -= n; return; }
        const out = new Float32Array(outN);
        for (let k = 0; k < outN; k++) {
          const x = pos + k * ratio, i0 = Math.floor(x), fr = x - i0;
          const a = i0 < 0 ? tail : mono[i0], b = i0 + 1 < n ? mono[i0 + 1] : mono[n - 1];
          out[k] = a + (b - a) * fr;
        }
        pos = pos + outN * ratio - n;
        tail = mono[n - 1];
        encoder.encode(new AudioData({ format: "f32", sampleRate: OUT, numberOfFrames: outN, numberOfChannels: 1,
                                       timestamp: Math.round(outTs * 1e6 / OUT), data: out }));
        outTs += outN;
      },
      error: (err) => { failed = err; },
    });
    decoder.configure(decCfg);

    const total = u8.length;
    let ts = 0, cnt = 0;
    const frameUs = 1024 * 1e6 / inRate;
    for (const fr of adtsFrames(u8)) {
      const hl = fr[1] & 1 ? 7 : 9;   // CRC 유무에 따라 머리말 7 또는 9바이트
      decoder.decode(new EncodedAudioChunk({ type: "key", timestamp: Math.round(ts), data: fr.subarray(hl) }));
      ts += frameUs;
      if (++cnt % 200 === 0) {
        onProgress(Math.min((fr.byteOffset + fr.length) / total, 1));
        while ((decoder.decodeQueueSize > 100 || encoder.encodeQueueSize > 100) && !failed) await sleep(1);
        if (failed) break;
      }
    }
    if (!failed) await decoder.flush().catch((err) => { failed = err; });
    if (!failed) await encoder.flush().catch((err) => { failed = err; });
    try { decoder.close(); encoder.close(); } catch (err) { /* 이미 닫힘 */ }
    if (failed || !packets.length) return null;

    if (!head) {  // OpusHead를 직접 만든다
      head = new Uint8Array(19);
      head.set([0x4f, 0x70, 0x75, 0x73, 0x48, 0x65, 0x61, 0x64, 1, 1]);
      new DataView(head.buffer).setUint16(10, 312, true);
      new DataView(head.buffer).setUint32(12, OUT, true);
    }
    const vendor = new TextEncoder().encode("lecture-summarizer");
    const tags = new Uint8Array(8 + 4 + vendor.length + 4);
    tags.set(new TextEncoder().encode("OpusTags"));
    new DataView(tags.buffer).setUint32(8, vendor.length, true);
    tags.set(vendor, 12);

    const serial = (Math.random() * 0xffffffff) >>> 0;
    const pages = [oggPage([head], 0, serial, 0, 2), oggPage([tags], 0, serial, 1, 0)];
    let seq = 2, granule = 0;
    for (let i = 0; i < packets.length; i += 50) {
      const group = packets.slice(i, i + 50);
      for (const [, dur] of group) granule += dur;
      const last = i + 50 >= packets.length;
      pages.push(oggPage(group.map(([b]) => b), granule, serial, seq++, last ? 4 : 0));
    }
    onProgress(1);
    return new File(pages, name.replace(/\.[^.]+$/, "") + ".ogg", { type: "audio/ogg" });
  }

  window.LSMedia = { sniff, demuxTS, toSpeechOgg };
})();
