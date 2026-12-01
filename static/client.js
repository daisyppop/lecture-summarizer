/*
 * [담당 B] 브라우저에서 영상을 줄여서 올리기.
 *
 * 큰 강의 영상(수 GB)을 그대로 서버·Gemini로 보내면 업로드도 오래 걸리고 한도에도 걸린다.
 * 그래서 사용자 컴퓨터에서 먼저 줄인 뒤 결과만 올린다.
 *   1) 소리: mp4 안의 AAC 오디오를 재인코딩 없이 그대로 꺼낸다(mp4box.js) → 원본의 2~5% 크기
 *   2) 화면: 영상을 일정 간격으로 훑으며 화면이 바뀐 순간만 캡처한다(슬라이드 넘김 감지)
 *   3) 짧고 작은 영상은 줄이지 않고 원본 그대로 보낸다(화면+소리를 Gemini가 직접 봄)
 *   4) 줄이기에 실패하면(mp4가 아님 등) 용량 한도 안에서 원본을 올리고 서버가 처리한다
 * 결과는 진행률이 보이게 직접 업로드하고(gradio_api/upload), 받은 경로를 숨겨둔 칸(#ls-job)으로 서버에 넘긴다.
 */
(() => {
  const CFG = Object.assign(
    { directMaxMin: 10, directMaxMB: 150, maxFrames: 150, rawMaxMB: 1024 },
    window.LS_CFG || {}
  );
  const VIDEO_RE = /\.(mp4|mov|m4v|mkv|webm|avi|wmv|flv|3gp)$/i;
  const AUDIO_RE = /\.(mp3|m4a|aac|wav|ogg|flac|opus)$/i;
  const SR = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350];
  let busy = false;

  // 진행 중이면 돌아가는 원과 함께, 오류면 원 없이 붉은 글씨로
  // isErr: true(빨간 오류) / "note"(돌아가는 원 없이 안내만) / false(처리 중, 원이 돈다)
  const status = (msg, isErr = false) => document.querySelectorAll(".ls-status").forEach((el) => {
    el.textContent = msg || "";
    el.classList.toggle("err", isErr === true);
    el.classList.toggle("note", isErr === "note");
  });
  const setBusy = (b) => {
    busy = b;
    document.querySelectorAll(".ls-composer").forEach((el) => el.classList.toggle("compressing", b));
  };
  const serverBusy = () => !!document.querySelector('.ls-composer[data-state="busy"]');
  const mb = (n) => n >= 1073741824 ? (n / 1073741824).toFixed(1) + "GB"
    : n >= 1048576 ? (n / 1048576).toFixed(n > 104857600 ? 0 : 1) + "MB"
    : Math.max(1, Math.round(n / 1024)) + "KB";
  const stem = (name) => name.replace(/\.[^.]+$/, "");
  const once = (el, ev, ms) => new Promise((res, rej) => {
    const t = setTimeout(() => { el.removeEventListener(ev, h); rej(new Error(ev + " timeout")); }, ms);
    const h = () => { clearTimeout(t); el.removeEventListener(ev, h); res(); };
    el.addEventListener(ev, h);
  });

  // 숨겨진 파일 선택 칸(화면이 다시 그려져도 사라지지 않게 body에 직접 붙인다)
  function fileInput() {
    let inp = document.getElementById("ls-input");
    if (!inp) {
      inp = document.createElement("input");
      inp.type = "file";
      inp.id = "ls-input";
      inp.multiple = true;
      inp.accept = "video/*,audio/*,.pdf,.pptx,.docx,.hwp,.hwpx,.xlsx,.txt,.md,.png,.jpg,.jpeg,.webp,.mkv,.avi,.mov";
      inp.style.display = "none";
      document.body.appendChild(inp);
    }
    return inp;
  }

  // ---------- 입력: 글 입력·보내기, + 로 파일 선택, 끌어다 놓기 ----------
  let draft = "";  // 화면이 다시 그려져도 쓰던 글이 사라지지 않게 기억
  const inputs = () => [...document.querySelectorAll(".ls-composer .ls-input")];
  const visibleInput = () => inputs().find((t) => t.offsetParent !== null) || inputs()[0];
  // 글 길이에 맞춰 입력칸 높이를 바꾼다. 소수점 반올림 때문에 1px 넘쳐서 위아래 화살표 스크롤바가
  // 생기지 않도록, 최대 높이(200px)를 넘을 때만 스크롤을 켠다.
  const autosize = (t) => {
    t.style.height = "auto";
    const h = t.scrollHeight;  // 스크롤은 overflow:hidden 으로 막으므로 여유를 더하지 않는다(높이가 흔들리지 않게)
    t.style.height = Math.min(h, 200) + "px";
    t.style.overflowY = h > 200 ? "auto" : "hidden";
  };

  // 학생 정보(이니셜·이름·학번): 글에 쓰면 기억해 두고, 제출 파일 만들 때 같이 보낸다
  const profile = () => { try { return JSON.parse(localStorage.getItem("ls_profile") || "{}"); } catch (e) { return {}; } };
  function rememberProfile(text) {
    const p = profile();
    const pick = (re, k) => { const m = (text || "").match(re); if (m) p[k] = m[1]; };
    pick(/이니셜\s*[:은는=]?\s*([A-Za-z][A-Za-z0-9_]{1,15})/, "initials");
    pick(/이름\s*[:은는=]?\s*([가-힣]{2,5})/, "name");
    pick(/학번\s*[:은는=]?\s*(\d{6,12})/, "sid");
    try { localStorage.setItem("ls_profile", JSON.stringify(p)); } catch (e) { /* 무시 */ }
    return p;
  }
  function sendJob(obj) {
    obj.profile = rememberProfile(obj.chat || obj.text || "");
    const box = document.querySelector("#ls-job textarea, #ls-job input");
    if (!box) throw new Error("화면을 새로고침해 주세요.");
    box.value = JSON.stringify(Object.assign({ nonce: Date.now() + Math.random() }, obj));
    box.dispatchEvent(new Event("input", { bubbles: true }));
  }
  function takeText() {
    const t = draft.trim();
    draft = "";
    inputs().forEach((x) => { x.value = ""; autosize(x); });
    return t;
  }
  // ---------- 화면 캡처 사본(IndexedDB): 서버 파일이 사라지면 이것으로 보여준다 ----------
  const shots = (() => {
    const KEEP = 3;  // 최근 3번 올린 강의의 화면만 보관
    let dbp = null;
    const db = () => dbp || (dbp = new Promise((res, rej) => {
      const r = indexedDB.open("ls-shots", 1);
      r.onupgradeneeded = () => r.result.createObjectStore("frames");
      r.onsuccess = () => res(r.result);
      r.onerror = () => rej(r.error);
    }));
    const tx = async (mode, fn) => {
      const d = await db();
      return new Promise((res, rej) => {
        const t = d.transaction("frames", mode);
        const out = fn(t.objectStore("frames"));
        t.oncomplete = () => res(out && out.result);
        t.onerror = () => rej(t.error);
      });
    };
    return {
      async save(batch, files) {
        if (!files.length || !window.indexedDB) return;
        try {
          await tx("readwrite", (st) => { files.forEach((f) => st.put(f, f.name)); });
          const list = JSON.parse(localStorage.getItem("ls_shot_batches") || "[]").filter((b) => b !== batch);
          list.push(batch);
          const drop = list.splice(0, Math.max(0, list.length - KEEP));
          localStorage.setItem("ls_shot_batches", JSON.stringify(list));
          if (drop.length) {
            await tx("readwrite", (st) => {
              const r = st.openCursor();
              r.onsuccess = () => {
                const c = r.result;
                if (!c) return;
                if (drop.some((b) => String(c.key).endsWith(`_${b}.jpg`))) c.delete();
                c.continue();
              };
            });
          }
        } catch (e) { /* 저장 공간이 없으면 건너뜀 */ }
      },
      async get(name) {
        try { return await tx("readonly", (st) => st.get(name)); } catch (e) { return null; }
      },
    };
  })();
  // 대화창 이미지가 깨지면(서버가 다시 시작돼 파일이 지워짐) 브라우저 사본으로 바꾸고, 없으면 숨긴다
  document.addEventListener("error", async (e) => {
    const img = e.target;
    if (!img || img.tagName !== "IMG" || !img.closest || !img.closest("#chat") || img.dataset.lsTried) return;
    img.dataset.lsTried = "1";
    const name = decodeURIComponent((img.getAttribute("src") || "").split("?")[0].split("/").pop() || "");
    const blob = /^frame_\d+_\w+\.jpg$/.test(name) ? await shots.get(name) : null;
    if (blob) img.src = URL.createObjectURL(blob);
    else img.style.display = "none";
  }, true);

  // 정리한 강의 데이터를 브라우저에 저장해 둔다(서버가 다시 시작돼도 대화를 이어 가기 위해)
  const LEC_KEY = "ls_lectures";
  let lastLec = "";
  setInterval(() => {
    const box = document.querySelector("#ls-lec textarea, #ls-lec input");
    if (!box || !box.value || box.value === lastLec) return;
    lastLec = box.value;
    try { localStorage.setItem(LEC_KEY, box.value); } catch (e) { /* 저장 공간이 부족하면 건너뜀 */ }
  }, 1000);
  const savedLectures = () => { try { return JSON.parse(localStorage.getItem(LEC_KEY) || "[]"); } catch (e) { return []; } };

  function sendChat() {
    if (busy || serverBusy()) return;
    const box = visibleInput();
    if (box && box.value.trim()) draft = box.value;  // 입력 이벤트가 안 온 경우(자동완성 등)에도 입력칸 글을 쓴다
    if (staged.length) {  // 고른 파일이 있으면: 보내기 버튼을 눌렀을 때 분석 시작(글은 정리 방향 요청으로)
      const files = staged;
      staged = [];
      renderStaged();
      return handle(files);
    }
    const text = draft.trim();
    if (!text) { if (box) box.focus(); return; }
    takeText();
    stick = true;  // 보내면 맨 아래로 따라간다
    scrollToBottom(true);
    sendJob({ chat: text, lectures: savedLectures() });
  }
  const openPicker = () => {
    if (busy || serverBusy()) return;
    const inp = fileInput();
    inp.value = "";
    inp.click();
  };

  document.addEventListener("click", (e) => {
    const x = e.target.closest(".ls-chip-x");
    if (x) { staged.splice(Number(x.dataset.i), 1); renderStaged(); return; }
    if (e.target.closest(".ls-pick")) return openPicker();
    if (e.target.closest(".ls-go")) return sendChat();
    const c = e.target.closest(".ls-composer");
    if (c && !e.target.closest("textarea")) { const t = c.querySelector(".ls-input"); if (t) t.focus(); }
  });
  document.addEventListener("input", (e) => {
    if (e.target.classList && e.target.classList.contains("ls-input")) {
      draft = e.target.value;
      autosize(e.target);
    }
  });
  document.addEventListener("keydown", (e) => {
    const t = e.target;
    if (t.classList && t.classList.contains("ls-input") && e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      sendChat();
    } else if ((e.key === "Enter" || e.key === " ") && t.closest && t.closest(".ls-pick")) {
      e.preventDefault();
      openPicker();
    }
  });
  // 입력창이 새로 그려지면: 안내 문구 자리를 글 입력칸으로 바꾸고, 쓰던 글을 되살린다
  function mountInputs() {
    document.querySelectorAll(".ls-composer .ls-hint").forEach((h) => {
      const t = document.createElement("textarea");
      t.className = "ls-input";
      t.rows = 1;
      t.placeholder = h.textContent;
      h.replaceWith(t);
    });
    inputs().forEach((t) => { if (!t.value && draft) { t.value = draft; autosize(t); } });
    if (staged.length && [...document.querySelectorAll(".ls-composer .ls-chips-slot")].some((el) => !el.innerHTML)) renderStaged();
  }
  new MutationObserver(mountInputs).observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener("DOMContentLoaded", mountInputs);

  document.addEventListener("change", (e) => {
    if (e.target.id === "ls-input" && e.target.files.length) stage([...e.target.files]);
  });
  document.addEventListener("dragover", (e) => {
    if (e.dataTransfer && [...e.dataTransfer.types].includes("Files")) {
      e.preventDefault();
      document.body.classList.add("ls-drag");
    }
  });
  document.addEventListener("dragleave", (e) => {
    if (!e.relatedTarget) document.body.classList.remove("ls-drag");
  });
  document.addEventListener("drop", (e) => {
    if (!e.dataTransfer || !e.dataTransfer.files.length) return;
    e.preventDefault();
    document.body.classList.remove("ls-drag");
    if (!busy && !serverBusy()) stage([...e.dataTransfer.files]);
  });

  // ---------- 올릴 파일 담기(영상·소리 1개 + PDF 1개). 보내기 버튼을 눌러야 시작한다 ----------
  let staged = [];
  const DOC_RE = /\.(pdf|pptx|docx|hwp|hwpx|xlsx|txt|md|png|jpe?g|webp)$/i;
  const OLD_RE = /\.(ppt|doc|xls)$/i;  // 옛 오피스 형식은 새 형식으로 저장해서 올려 달라고 한다
  const docLabel = (f) => ({ pdf: "PDF", pptx: "PPT", docx: "워드", hwp: "한글", hwpx: "한글", xlsx: "엑셀",
    txt: "글", md: "글" })[(f.name.split(".").pop() || "").toLowerCase()] || "사진";
  const kindOf = (f) => DOC_RE.test(f.name) ? "pdf"
    : (f.type.startsWith("audio/") || AUDIO_RE.test(f.name)) ? "audio"
    : (f.type.startsWith("video/") || VIDEO_RE.test(f.name)) ? "video" : null;
  const slotOf = (f) => (kindOf(f) === "pdf" ? "pdf" : "media");
  function stage(files) {
    let bad = 0, old = 0;
    for (const f of files) {
      if (OLD_RE.test(f.name)) { old++; continue; }
      if (!kindOf(f)) { bad++; continue; }
      staged = staged.filter((x) => slotOf(x) !== slotOf(f));  // 같은 종류는 새로 고른 것으로 바꾼다
      staged.push(f);
    }
    staged.sort((a, b) => (slotOf(a) === "media" ? -1 : 1) - (slotOf(b) === "media" ? -1 : 1));
    renderStaged();
    if (old) status("ppt·doc·xls 옛 형식은 파워포인트·워드·엑셀에서 '다른 이름으로 저장'으로 pptx·docx·xlsx(또는 PDF)로 바꿔서 올려 주세요.", true);
    else if (bad) status("영상, 소리, 강의자료(PDF·PPT·워드·한글·엑셀·사진) 파일만 올릴 수 있어요.", true);
    const t = visibleInput();
    if (t) t.focus();
  }
  function renderStaged() {
    const label = { audio: "소리", video: "영상" };
    const html = staged.length ? `<div class="ls-chips">${staged.map((f, i) =>
      `<span class="ls-chip"><b>${kindOf(f) === "pdf" ? docLabel(f) : label[kindOf(f)]}</b>${esc(f.name)}<i>${mb(f.size)}</i>`
      + `<span class="ls-chip-x" role="button" data-i="${i}" title="빼기">✕</span></span>`).join("")}</div>` : "";
    document.querySelectorAll(".ls-composer .ls-chips-slot").forEach((el) => { el.innerHTML = html; });
    document.querySelectorAll(".ls-composer").forEach((el) => el.classList.toggle("has-files", staged.length > 0));
    if (!staged.length) { status(""); return; }
    const hasMedia = staged.some((f) => slotOf(f) === "media"), hasPdf = staged.some((f) => slotOf(f) === "pdf");
    status(hasMedia && hasPdf ? "영상과 강의자료를 함께 분석해요. 올리기(↑)를 누르면 시작해요."
      : hasMedia ? "강의자료(PDF·PPT 등)도 같이 넣으면 슬라이드 페이지까지 맞춰 더 정확하게 정리해요. 올리기(↑)를 누르면 시작해요."
      : "강의 영상도 같이 넣으면 교수님이 말한 시험·과제까지 찾아요. 올리기(↑)를 누르면 시작해요.", "note");
  }

  // ---------- 대화 스크롤: 맨 아래를 보고 있으면 새 글을 따라가고, 위를 보고 있으면 '새 답변' 버튼 ----------
  let stick = true;
  const wrap = () => document.querySelector("#chat .bubble-wrap");
  const atBottom = (el) => el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  function scrollToBottom(smooth) {
    const el = wrap();
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
    showNew(false);
  }
  function showNew(on) {
    let b = document.getElementById("ls-new");
    if (!b) {
      b = document.createElement("button");
      b.id = "ls-new";
      b.type = "button";
      b.innerHTML = '<span class="ls-new-arrow"></span>새 답변';
      b.addEventListener("click", () => { stick = true; scrollToBottom(true); });
      document.body.appendChild(b);
    }
    if (on) {  // 입력창 바로 위에 띄운다(입력창 높이는 화면마다 달라서 매번 잰다)
      const dock = document.getElementById("ls-dock");
      if (dock) b.style.bottom = Math.round(innerHeight - dock.getBoundingClientRect().top + 10) + "px";
    }
    b.classList.toggle("on", !!on);
  }
  let watched = null;
  setInterval(() => {  // 대화 영역이 새로 그려질 수 있어서 주기적으로 붙인다
    const el = wrap();
    if (!el || el === watched) return;
    watched = el;
    el.addEventListener("scroll", () => { stick = atBottom(el); if (stick) showNew(false); }, { passive: true });
    new MutationObserver(() => {
      if (stick) el.scrollTop = el.scrollHeight;
      else if (el.scrollHeight - el.scrollTop - el.clientHeight > 160) showNew(true);
    }).observe(el, { childList: true, subtree: true, characterData: true });
  }, 500);

  // ---------- 메인 처리 ----------
  // 파일을 고르자마자 입력창에 '무엇을 올렸는지' 바로 보여준다(영상 확인·압축 전에)
  const esc = (t) => t.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  function showSelected(files) {
    const chips = files.map((f) => {
      const kind = DOC_RE.test(f.name) ? docLabel(f) : (f.type.startsWith("audio/") || AUDIO_RE.test(f.name)) ? "소리" : "영상";
      return `<span class="ls-chip"><b>${kind}</b>${esc(f.name)}<i>${mb(f.size)}</i></span>`;
    }).join("");
    document.querySelectorAll(".ls-composer .ls-chips-slot").forEach((el) => { el.innerHTML = `<div class="ls-chips">${chips}</div>`; });
    status("파일을 확인하는 중이에요…");
  }

  // 진행률이 보이는 업로드 (Gradio 업로드 주소로 직접 보낸다)
  function uploadWithProgress(files, onProgress) {
    return new Promise((resolve, reject) => {
      const fd = new FormData();
      files.forEach((f) => fd.append("files", f, f.name));
      const xhr = new XMLHttpRequest();
      xhr.open("POST", new URL("gradio_api/upload", location.href).toString());
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded, e.total); };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try { resolve(JSON.parse(xhr.responseText)); } catch (e) { reject(e); }
        } else reject(new Error(xhr.status === 413 ? "파일이 너무 커요" : `업로드 실패 (${xhr.status})`));
      };
      xhr.onerror = () => reject(new Error("네트워크 오류로 업로드에 실패했어요"));
      xhr.send(fd);
    });
  }

  const clearChips = () => document.querySelectorAll(".ls-chips-slot").forEach((el) => { el.innerHTML = ""; });


  async function handle(files) {
    setBusy(true);
    stick = true;
    scrollToBottom(true);
    showSelected(files);
    try {
      const out = [];
      const meta = { items: [] };
      for (const f of files) {
        if (DOC_RE.test(f.name)) {
          out.push(f);
          meta.items.push({ kind: "pdf", name: f.name, size: f.size });
          continue;
        }
        if (f.type.startsWith("audio/") || AUDIO_RE.test(f.name)) {
          out.push(f);
          meta.items.push({ kind: "audio", name: f.name, size: f.size });
          continue;
        }
        if (!(f.type.startsWith("video/") || VIDEO_RE.test(f.name))) continue;

        // 이름만 .mp4인 방송·녹화용 MPEG-TS 파일도 브라우저에서 직접 읽는다(브라우저 재생기로는 못 열어서 길이 확인도 건너뜀)
        const fmt = window.LSMedia ? await window.LSMedia.sniff(f).catch(() => ({ kind: "mp4" })) : { kind: "mp4" };
        let dur = fmt.kind === "ts" ? 0 : await getDuration(f).catch(() => 0);
        if (fmt.kind !== "ts" && dur && dur <= CFG.directMaxMin * 60 && f.size <= CFG.directMaxMB * 1048576) {
          out.push(f); // 짧은 영상은 원본 그대로
          meta.items.push({ kind: "video", name: f.name, size: f.size, duration: dur, mode: "direct" });
          continue;
        }

        let audio = null, frames = [], why = "";
        if (fmt.kind === "ts") {
          try {
            const r = await window.LSMedia.demuxTS(f, fmt, {
              maxFrames: CFG.maxFrames,
              onProgress: (p) => status(`영상을 가볍게 줄이는 중… ${Math.round(p * 100)}%`),
            });
            audio = new File([r.audio], stem(f.name) + (r.isMp3 ? ".mp3" : ".aac"), { type: r.audio.type });
            frames = r.frames;
            if (r.duration) dur = r.duration;
          } catch (err) { why = "TS: " + (err && err.message); }
        } else {
          const prog = { a: 0, v: 0 };
          const show = () => status(`영상을 가볍게 줄이는 중… 소리 ${Math.round(prog.a * 100)}% · 화면 ${Math.round(prog.v * 100)}%`);
          show();
          const [a, v] = await Promise.allSettled([
            extractAAC(f, (p) => { prog.a = p; show(); }),
            captureFrames(f, dur, (p) => { prog.v = p; show(); }),
          ]);
          frames = v.status === "fulfilled" ? v.value : [];
          if (a.status === "fulfilled" && a.value) audio = a.value;
          else why = String(a.reason || "empty");
        }
        // 받아쓰기용으로 소리를 아주 작게(16kHz 모노 Opus) — 업로드와 서버 전송이 몇 초로 줄어든다
        let speech = null;
        if (audio && /\.aac$/i.test(audio.name) && window.LSMedia) {
          speech = await window.LSMedia.toSpeechOgg(audio, f.name,
            (p) => status(`소리를 작게 압축하는 중… ${Math.round(p * 100)}%`)).catch(() => null);
        }
        const sound = speech || audio;
        if (sound) {
          out.push(sound, ...frames);
          meta.items.push({
            kind: "compressed", name: f.name, size: f.size, duration: dur, container: fmt.kind,
            audio: sound.name, audio_size: sound.size, frames: frames.length,
          });
        } else if (f.size <= CFG.rawMaxMB * 1048576) {
          console.warn("소리 추출 실패 → 원본 업로드", why);
          out.push(f, ...frames);  // 브라우저가 찍어 둔 화면도 함께 보내 서버가 다시 추출하지 않게
          meta.items.push({ kind: "video", name: f.name, size: f.size, duration: dur, mode: "raw", frames: frames.length,
                            container: fmt.kind, reason: why.slice(0, 200) });
        } else {
          clearChips();
          status(`이 영상은 브라우저에서 줄일 수 없고 ${CFG.rawMaxMB}MB를 넘어서 올릴 수 없어요. mp4로 바꿔서 다시 올려 주세요.`, true);
          return;
        }
      }
      if (!out.length) { clearChips(); status(""); status("강의 영상이나 PDF 파일을 올려 주세요.", true); return; }

      const total = out.reduce((s, x) => s + x.size, 0);
      status(`올리는 중… 0% · 0MB / ${mb(total)}`);
      // 화면 캡처 이름에 이번 올리기 표시를 붙이고, 브라우저에도 저장해 둔다(서버가 다시 시작돼 지워져도 보여주기 위해)
      const batch = Math.random().toString(36).slice(2, 8);
      for (let i = 0; i < out.length; i++) {
        if (/^frame_\d+\.jpg$/.test(out[i].name)) {
          out[i] = new File([out[i]], out[i].name.replace(/\.jpg$/, `_${batch}.jpg`), { type: "image/jpeg" });
        }
      }
      shots.save(batch, out.filter((x) => /^frame_\d+_\w+\.jpg$/.test(x.name)));
      const paths = await uploadWithProgress(out, (done, all) => {
        const pct = Math.floor((done / all) * 100);
        status(`올리는 중… ${pct}% · ${mb(done)} / ${mb(all)}`);
      });
      status("올리기 완료 · 분석을 시작해요…");
      sendJob({ paths, meta, text: takeText() });
    } catch (err) {
      console.error(err);
      clearChips();
      status("처리 중 문제가 생겼어요: " + err.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function getDuration(f) {
    const v = document.createElement("video");
    v.preload = "metadata";
    v.muted = true;
    v.src = URL.createObjectURL(f);
    try {
      await once(v, "loadedmetadata", 15000);
      return isFinite(v.duration) ? v.duration : 0;
    } finally {
      URL.revokeObjectURL(v.src);
    }
  }

  // ---------- 소리: mp4 → AAC(ADTS), 재인코딩 없음 ----------
  function adtsConfig(mp4, track) {
    let aot = 2, sfi = -1, ch = 0;
    try {
      const entry = mp4.getTrackById(track.id).mdia.minf.stbl.stsd.entries[0];
      const dec = entry.esds.esd.findDescriptor(4).findDescriptor(5).data;
      aot = dec[0] >> 3;
      sfi = ((dec[0] & 7) << 1) | (dec[1] >> 7);
      ch = (dec[1] >> 3) & 15;
    } catch (e) { /* 정보가 없으면 아래 기본값 사용 */ }
    if (aot !== 1 && aot !== 2 && aot !== 3 && aot !== 4) aot = 2; // HE-AAC 등은 LC로 표기
    if (sfi < 0 || sfi > 12) sfi = Math.max(0, SR.indexOf(track.audio ? track.audio.sample_rate : 44100));
    if (!ch) ch = (track.audio && track.audio.channel_count) || 2;
    return { aot, sfi, ch };
  }

  function adtsHeader(c, size) {
    const len = size + 7;
    return new Uint8Array([
      0xff, 0xf1,
      ((c.aot - 1) << 6) | (c.sfi << 2) | (c.ch >> 2),
      ((c.ch & 3) << 6) | (len >> 11),
      (len >> 3) & 0xff,
      ((len & 7) << 5) | 0x1f,
      0xfc,
    ]);
  }

  function extractAAC(f, onProgress) {
    return new Promise((resolve, reject) => {
      if (!window.MP4Box) return reject(new Error("mp4box not loaded"));
      const mp4 = window.MP4Box.createFile();
      const parts = [];
      let cfg = null, total = 0, got = 0, finished = false, isMp3 = false;

      const finish = () => {
        if (finished) return;
        finished = true;
        if (!got) return reject(new Error("no audio samples"));
        resolve(isMp3 ? new File(parts, stem(f.name) + ".mp3", { type: "audio/mpeg" })
                      : new File(parts, stem(f.name) + ".aac", { type: "audio/aac" }));
      };
      mp4.onError = (m, msg) => { if (!finished) { finished = true; reject(new Error(msg || m)); } };
      mp4.onReady = (info) => {
        const t = (info.audioTracks || [])[0];
        if (!t) { finished = true; return reject(new Error("no audio track")); }
        isMp3 = /^mp4a\.(6b|69)|^mp3/i.test(t.codec);
        if (!isMp3 && !/^mp4a\.40/.test(t.codec)) { finished = true; return reject(new Error("not AAC: " + t.codec)); }
        if (!isMp3) cfg = adtsConfig(mp4, t);
        total = t.nb_samples;
        mp4.setExtractionOptions(t.id, null, { nbSamples: 4000 });
        mp4.start();
      };
      mp4.onSamples = (id, user, samples) => {
        for (const s of samples) { if (isMp3) parts.push(s.data); else parts.push(adtsHeader(cfg, s.size), s.data); }
        got += samples.length;
        mp4.releaseUsedSamples(id, got);
        if (total) onProgress(Math.min(got / total, 1));
        if (total && got >= total) finish();
      };

      (async () => {
        const CH = 8 * 1024 * 1024;
        let off = 0, guard = 0;
        const maxIter = Math.ceil(f.size / CH) * 3 + 50;
        while (!finished && off < f.size && guard++ < maxIter) {
          const ab = await f.slice(off, off + CH).arrayBuffer();
          const next = mp4.appendBuffer(window.MP4Box.MP4BoxBuffer.fromArrayBuffer(ab, off));
          off = typeof next === "number" && next !== off ? next : off + ab.byteLength;
          if (!total && !cfg) onProgress(Math.min(off / f.size, 0.99) * 0.1);
        }
        mp4.flush();
        setTimeout(finish, 300);
      })().catch((e) => { if (!finished) { finished = true; reject(e); } });
    });
  }

  // ---------- 화면: 바뀐 장면만 캡처 ----------
  async function captureFrames(f, dur, onProgress) {
    const v = document.createElement("video");
    v.preload = "auto";
    v.muted = true;
    v.src = URL.createObjectURL(f);
    try {
      await once(v, "loadedmetadata", 15000);
      const d = isFinite(v.duration) ? v.duration : dur;
      if (!d) return [];
      const step = Math.min(20, Math.max(3, d / 400));
      const sw = 64, sh = 36;
      const small = document.createElement("canvas");
      small.width = sw; small.height = sh;
      const sctx = small.getContext("2d", { willReadFrequently: true });
      const W = 960, H = Math.round(W * ((v.videoHeight || 9) / (v.videoWidth || 16)));
      const big = document.createElement("canvas");
      big.width = W; big.height = H;
      const bctx = big.getContext("2d");

      let prev = null;
      const frames = [];
      for (let t = Math.min(1, d / 2); t < d; t += step) {
        v.currentTime = t;
        try { await once(v, "seeked", 8000); } catch (e) { continue; }
        sctx.drawImage(v, 0, 0, sw, sh);
        const px = sctx.getImageData(0, 0, sw, sh).data;
        const gray = new Float32Array(sw * sh);
        for (let i = 0; i < gray.length; i++) gray[i] = px[i * 4] * 0.3 + px[i * 4 + 1] * 0.59 + px[i * 4 + 2] * 0.11;
        let changed = !prev;
        if (prev) {
          let n = 0;
          for (let i = 0; i < gray.length; i++) if (Math.abs(gray[i] - prev[i]) > 30) n++;
          changed = n / gray.length > 0.03;
        }
        if (changed) {
          bctx.drawImage(v, 0, 0, W, H);
          const blob = await new Promise((r) => big.toBlob(r, "image/jpeg", 0.7));
          if (blob) frames.push(new File([blob], `frame_${String(Math.round(t)).padStart(6, "0")}.jpg`, { type: "image/jpeg" }));
          prev = gray;
        }
        onProgress(Math.min(t / d, 1));
      }
      onProgress(1);
      if (frames.length > CFG.maxFrames) {  // 너무 많으면 골고루 줄인다
        const keep = [];
        for (let i = 0; i < CFG.maxFrames; i++) keep.push(frames[Math.round(i * (frames.length - 1) / (CFG.maxFrames - 1))]);
        return keep;
      }
      return frames;
    } finally {
      URL.revokeObjectURL(v.src);
    }
  }

  window.__LS = { extractAAC, captureFrames, getDuration };  // 테스트용
})();
