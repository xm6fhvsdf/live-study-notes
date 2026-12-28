(() => {
  "use strict";

  const TOKEN = (document.querySelector('meta[name="app-token"]') || {}).content || "";
  const ACTIVE = new Set(["starting", "waiting", "live", "finalizing"]);
  const STATUS_LABEL = {
    starting: "正在启动",
    waiting: "等待声音",
    live: "正在聆听",
    finalizing: "正在定稿",
    done: "已定稿",
    error: "出错了",
    interrupted: "已中断",
  };
  const LANGUAGE_LABEL = { zh: "中文讲解", en: "English", auto: "自动识别语言" };
  const DEFAULT_DEVICE_HINT = "先点“开始实时记录”，再切换到视频窗口播放。听到第一段声音才开始计时，所以切窗口的时间不算进去。";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const nodes = {
    loading: $("#loadingScreen"),
    brand: $("#brandLink"),
    homeNav: $("#homeNavBtn"),
    homeView: $("#homeView"),
    liveView: $("#liveView"),
    resumeBanner: $("#resumeBanner"),
    resumeBtn: $("#resumeBtn"),
    startForm: $("#startForm"),
    sourceTabs: $$(".source-tab"),
    loopbackFields: $("#loopbackFields"),
    fileFields: $("#fileFields"),
    deviceSelect: $("#deviceSelect"),
    refreshDevicesBtn: $("#refreshDevicesBtn"),
    deviceHint: $("#deviceHint"),
    fileInput: $("#fileInput"),
    dropZone: $("#dropZone"),
    dropTitle: $("#dropTitle"),
    dropHint: $("#dropHint"),
    uploadProgress: $("#uploadProgress"),
    uploadBar: $("#uploadBar"),
    uploadLabel: $("#uploadLabel"),
    titleInput: $("#titleInput"),
    languageSelect: $("#languageSelect"),
    hintInput: $("#hintInput"),
    startBtn: $("#startBtn"),
    startBtnLabel: $("#startBtnLabel"),
    demoBtn: $("#demoBtn"),
    asrDetail: $("#asrDetail"),
    asrState: $("#asrState"),
    llmDetail: $("#llmDetail"),
    llmState: $("#llmState"),
    audioDetail: $("#audioDetail"),
    audioState: $("#audioState"),
    gpuLabel: $("#gpuLabel"),
    historyList: $("#historyList"),
    historyEmpty: $("#historyEmpty"),
    historyCount: $("#historyCount"),
    sessionEyebrow: $("#sessionEyebrow"),
    sessionTitle: $("#sessionTitle"),
    sessionSub: $("#sessionSub"),
    timer: $("#timer"),
    statusPill: $("#statusPill"),
    stopBtn: $("#stopBtn"),
    backBtn: $("#backBtn"),
    waitingBanner: $("#waitingBanner"),
    waitDevice: $("#waitDevice"),
    sessionAlert: $("#sessionAlert"),
    transcriptPanel: $("#transcriptPanel"),
    segmentCount: $("#segmentCount"),
    transcriptScroll: $("#transcriptScroll"),
    transcriptEmpty: $("#transcriptEmpty"),
    transcriptEmptyTitle: $("#transcriptEmptyTitle"),
    transcriptEmptyText: $("#transcriptEmptyText"),
    transcriptList: $("#transcriptList"),
    interimLine: $("#interimLine"),
    interimText: $("#interimText"),
    noteStatus: $("#noteStatus"),
    exportActions: $("#exportActions"),
    exportBtns: $$(".export-btn"),
    notesScroll: $("#notesScroll"),
    summaryCard: $("#summaryCard"),
    summaryText: $("#summaryText"),
    notesEmpty: $("#notesEmpty"),
    sectionsList: $("#sectionsList"),
    termsSection: $("#termsSection"),
    termsList: $("#termsList"),
    quizSection: $("#quizSection"),
    quizList: $("#quizList"),
    pitfallsSection: $("#pitfallsSection"),
    pitfallsList: $("#pitfallsList"),
    uncertainSection: $("#uncertainSection"),
    uncertainList: $("#uncertainList"),
    notesFoot: $("#notesFoot"),
    toastStack: $("#toastStack"),
  };

  const state = {
    meta: null,
    source: "loopback",
    file: null,
    autoTitle: null,
    session: null,
    currentId: null,
    view: "home",
    startBusy: false,
    stopBusy: false,
    exportBusy: false,
    renderedSegmentCount: 0,
    notesStamp: "",
    lastSectionCount: 0,
    openQuiz: new Set(),
    pollTimer: null,
    polling: false,
    pollFailures: 0,
    metaTimer: null,
    devicesKey: "",
    initialized: false,
  };

  function node(tag, className, text) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined && text !== null) item.textContent = String(text);
    return item;
  }

  function clear(item) {
    if (item) item.replaceChildren();
  }

  function formatTime(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function formatBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(2)} GB`;
    if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(1)} MB`;
    if (value >= 1024) return `${Math.round(value / 1024)} KB`;
    return `${value} B`;
  }

  function formatDateFromTs(ts) {
    if (!ts) return "";
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return "";
    return `${d.getMonth() + 1}月${d.getDate()}日 ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  }

  function setStatusClass(item, baseClass, status) {
    if (!item) return;
    const classes = baseClass.split(" ").filter(Boolean);
    for (const cls of classes) item.classList.remove(cls, `${cls}-waiting`, `${cls}-live`, `${cls}-finalizing`, `${cls}-done`, `${cls}-error`, `${cls}-interrupted`, `${cls}-ok`, `${cls}-busy`, `${cls}-ready`, `${cls}-warning`);
    item.classList.add(...classes);
    item.classList.add(`${baseClass}-${status}`);
  }

  function toast(message, kind = "info", duration = 4200) {
    const item = node("div", `toast toast-${kind}`, message);
    item.setAttribute("role", kind === "error" ? "alert" : "status");
    nodes.toastStack.appendChild(item);
    window.setTimeout(() => {
      item.classList.add("is-leaving");
      window.setTimeout(() => item.remove(), 260);
    }, duration);
  }

  async function api(path, options = {}) {
    const opts = { method: options.method || "GET", headers: new Headers(options.headers || {}) };
    opts.headers.set("X-App-Token", TOKEN);
    if (options.json !== undefined) {
      opts.headers.set("Content-Type", "application/json");
      opts.body = JSON.stringify(options.json);
    } else if (options.body !== undefined) {
      opts.body = options.body;
    }
    let response;
    try {
      response = await fetch(path, { ...opts, cache: "no-store" });
    } catch (_error) {
      throw new Error("无法连接本地服务。请确认随堂记的窗口仍在运行。");
    }
    let data = null;
    const type = response.headers.get("content-type") || "";
    if (type.includes("application/json")) {
      try { data = await response.json(); } catch (_error) { data = null; }
    }
    if (!response.ok) {
      const message = (data && data.detail) ? String(data.detail) : `请求失败（HTTP ${response.status}）`;
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  /* ────────────────────────────── Views ────────────────────────────── */

  function showView(name) {
    state.view = name;
    nodes.homeView.hidden = name !== "home";
    nodes.liveView.hidden = name !== "live";
    document.body.classList.toggle("view-home", name === "home");
    document.body.classList.toggle("view-live", name === "live");
    nodes.homeNav.hidden = name !== "live";
    window.scrollTo(0, 0);
  }

  function closeLoading() {
    if (!nodes.loading || nodes.loading.classList.contains("is-gone")) return;
    nodes.loading.classList.add("is-gone");
    window.setTimeout(() => { nodes.loading.hidden = true; }, 360);
  }

  /* ────────────────────────────── Meta ────────────────────────────── */

  function setEngineState(element, label, className) {
    element.className = `engine-state ${className || ""}`.trim();
    element.textContent = label;
  }

  function renderEngine(meta) {
    const asr = meta.asr || {};
    const llm = meta.llm || {};
    const audio = meta.audio || {};
    const devices = audio.devices || [];
    const hardware = meta.hardware || {};

    const asrLabels = { idle: ["待命", ""], loading: ["加载中", "is-warning"], ready: ["就绪", "is-ready"], error: ["异常", "is-error"] };
    const asrLabel = asrLabels[asr.status] || [asr.status || "检查中", ""];
    setEngineState(nodes.asrState, asrLabel[0], asrLabel[1]);
    if (asr.status === "ready") {
      nodes.asrDetail.textContent = `${asr.device === "cuda" ? "CUDA" : "CPU"} · ${asr.model || "Whisper"}`;
    } else if (asr.status === "error") {
      nodes.asrDetail.textContent = "语音模型未就绪，查看启动窗口";
    } else if (asr.status === "missing") {
      nodes.asrDetail.textContent = "缺少语音模型文件";
    } else {
      nodes.asrDetail.textContent = `${asr.model || "Whisper"} · ${asr.message || "正在检查模型…"}`;
    }

    const llmLabels = { idle: ["待命", ""], stopped: ["待命", ""], starting: ["加载中", "is-warning"], ready: ["就绪", "is-ready"], error: ["异常", "is-error"], missing: ["未安装", "is-error"], external: ["已连接", "is-ready"] };
    const llmLabel = llmLabels[llm.status] || [llm.status || "检查中", ""];
    setEngineState(nodes.llmState, llmLabel[0], llmLabel[1]);
    if (llm.status === "ready") {
      nodes.llmDetail.textContent = `${llm.model || "Qwen3-4B"} · 本机 llama.cpp`;
    } else if (llm.status === "error") {
      nodes.llmDetail.textContent = "本地整理模型异常，查看启动窗口";
    } else if (llm.status === "missing") {
      nodes.llmDetail.textContent = "缺少本地整理模型";
    } else {
      nodes.llmDetail.textContent = `${llm.model || "Qwen3-4B"} · ${llm.message || "正在检查模型…"}`;
    }

    if (devices.length) {
      setEngineState(nodes.audioState, "可用", "is-ready");
      nodes.audioDetail.textContent = `${devices.length} 个播放设备 · ${devices[0].display_name || devices[0].name || "系统声音"}`;
      nodes.deviceHint.classList.remove("is-error");
      nodes.deviceHint.textContent = DEFAULT_DEVICE_HINT;
    } else {
      setEngineState(nodes.audioState, "未检测到", "is-error");
      nodes.audioDetail.textContent = "需要一个正在使用的播放设备";
      nodes.deviceHint.classList.add("is-error");
      nodes.deviceHint.textContent = audio.error
        ? `无法读取系统声音设备：${audio.error}`
        : "没有检测到系统播放设备。请先让电脑播放声音，或刷新设备后重试。";
    }

    if (hardware.gpu) {
      nodes.gpuLabel.textContent = `${hardware.gpu}${hardware.vram_gb ? ` · ${hardware.vram_gb} GB` : ""}`;
    } else {
      nodes.gpuLabel.textContent = "本机 CPU · 离线可用";
    }

    const key = JSON.stringify(devices.map((d) => [d.index, d.name, d.is_default]));
    if (key !== state.devicesKey) {
      state.devicesKey = key;
      const previous = nodes.deviceSelect.value;
      clear(nodes.deviceSelect);
      if (!devices.length) {
        nodes.deviceSelect.appendChild(node("option", "", "未检测到系统声音设备"));
        nodes.deviceSelect.disabled = true;
      } else {
        nodes.deviceSelect.disabled = false;
        for (const device of devices) {
          const option = document.createElement("option");
          option.value = String(device.index);
          option.textContent = `${device.display_name || device.name}${device.is_default ? "（默认播放设备）" : ""}`;
          nodes.deviceSelect.appendChild(option);
        }
        if (devices.some((d) => String(d.index) === previous)) nodes.deviceSelect.value = previous;
        else nodes.deviceSelect.value = String(devices[0].index);
      }
    }

    const demo = Boolean(meta.demo_available);
    nodes.demoBtn.hidden = !demo;
    nodes.resumeBanner.hidden = !meta.active_session_id;
    syncStartUi();
  }

  function renderHistory(history) {
    const items = Array.isArray(history) ? history : [];
    clear(nodes.historyList);
    nodes.historyEmpty.hidden = items.length > 0;
    nodes.historyList.hidden = items.length === 0;
    nodes.historyCount.textContent = items.length ? `${items.length} 份记录 · 保存在本机` : "保存在本机";
    items.forEach((entry, index) => {
      const button = node("button", "history-item");
      button.type = "button";
      button.setAttribute("aria-label", `打开课程：${entry.title || "未命名课程"}`);
      button.addEventListener("click", () => { openSession(entry.id); });

      const badge = node("span", "history-index", String(index + 1).padStart(2, "0"));
      const main = node("span", "history-main");
      main.style.display = "flex";
      main.style.flexDirection = "column";
      main.style.minWidth = "0";
      main.appendChild(node("strong", "", entry.title || "未命名课程"));
      main.appendChild(node("span", "history-summary", entry.summary || "还没有整理出概览。"));

      const meta = node("span", "history-meta");
      const date = node("span", "", formatDateFromTs(entry.created_ts) || "—");
      const length = node("span", "", formatTime(entry.audio_seconds));
      const status = node("span", "history-status", historyStatusLabel(entry.status));
      if (entry.status === "interrupted") status.classList.add("is-interrupted");
      if (entry.status === "error") status.classList.add("is-error");
      meta.append(date, length, status);

      const arrow = node("span", "history-arrow", "→");
      button.append(badge, main, meta, arrow);
      nodes.historyList.appendChild(button);
    });
  }

  function historyStatusLabel(status) {
    if (ACTIVE.has(status)) return "记录中";
    if (status === "done") return "已定稿";
    if (status === "interrupted") return "未完成";
    if (status === "error") return "出错";
    return "草稿";
  }

  async function loadMeta(options = {}) {
    const query = options.refreshAudio ? "?refresh_audio=true" : "";
    const meta = await api(`/api/meta${query}`);
    state.meta = meta;
    renderEngine(meta);
    renderHistory(meta.history || []);
    return meta;
  }

  function scheduleMetaRefresh() {
    window.clearTimeout(state.metaTimer);
    state.metaTimer = null;
    if (state.view !== "home" || !state.meta) return;
    const asrPending = ["idle", "loading"].includes((state.meta.asr || {}).status);
    const llmPending = ["idle", "starting"].includes((state.meta.llm || {}).status);
    if (!asrPending && !llmPending) return;
    state.metaTimer = window.setTimeout(async () => {
      if (state.view !== "home") return;
      try { await loadMeta(); } catch (_error) { /* a later focus/refresh retries */ }
      scheduleMetaRefresh();
    }, 2400);
  }

  function syncStartUi() {
    const active = Boolean(state.meta && state.meta.active_session_id);
    nodes.startBtn.disabled = state.startBusy || active;
    nodes.startBtn.classList.toggle("is-busy", !!state.startBusy);
    if (!state.startBusy) nodes.startBtnLabel.textContent = "开始实时记录";
    nodes.resumeBanner.hidden = !active;
    if (state.meta) nodes.demoBtn.hidden = !state.meta.demo_available;
    nodes.startForm.setAttribute("aria-busy", state.startBusy ? "true" : "false");
  }

  function setStartBusy(busy, label) {
    state.startBusy = busy;
    if (busy && label) nodes.startBtnLabel.textContent = label;
    syncStartUi();
  }

  /* ────────────────────────────── Home interactions ────────────────────────────── */

  function setSource(source) {
    state.source = source === "file" ? "file" : "loopback";
    nodes.sourceTabs.forEach((tab) => {
      const active = tab.dataset.source === state.source;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    nodes.loopbackFields.hidden = state.source !== "loopback";
    nodes.fileFields.hidden = state.source !== "file";
  }

  function setFile(file) {
    if (!file) return;
    if (file.size > 4 * 1024 ** 3) {
      toast("这个文件超过 4 GB。请切成较短片段后再试。", "error", 5500);
      return;
    }
    state.file = file;
    nodes.dropZone.classList.add("has-file");
    nodes.dropTitle.textContent = file.name;
    nodes.dropHint.textContent = `${formatBytes(file.size)} · 将在本机按原速读取`;
    nodes.uploadProgress.hidden = true;
    nodes.uploadBar.style.width = "0%";
    const stem = file.name.replace(/\.[^.]+$/, "") || file.name;
    if (!nodes.titleInput.value.trim() || nodes.titleInput.value === state.autoTitle) {
      nodes.titleInput.value = stem;
      state.autoTitle = stem;
    }
  }

  function resetFilePicker() {
    state.file = null;
    state.autoTitle = null;
    nodes.fileInput.value = "";
    nodes.dropZone.classList.remove("has-file", "is-dragover");
    nodes.dropTitle.textContent = "拖入视频 / 音频，或点击选择";
    nodes.dropHint.textContent = "MP4、MKV、WebM、MP3、WAV… 原文件只保存在这台电脑";
    nodes.uploadProgress.hidden = true;
    nodes.uploadBar.style.width = "0%";
  }

  function uploadFileWithProgress(file, params) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/sessions/file?${params.toString()}`);
      xhr.setRequestHeader("X-App-Token", TOKEN);
      xhr.responseType = "text";
      xhr.upload.onprogress = (event) => {
        if (!event.lengthComputable) return;
        const percent = Math.max(0, Math.min(100, Math.round((event.loaded / event.total) * 100)));
        nodes.uploadBar.style.width = `${percent}%`;
        nodes.uploadLabel.textContent = percent >= 100 ? "文件已读完，正在开始转写…" : `正在读取文件… ${percent}%`;
      };
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText || "{}"); } catch (_error) { data = null; }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(data);
        } else {
          const detail = data && data.detail ? String(data.detail) : `读取文件失败（HTTP ${xhr.status}）`;
          reject(new Error(detail));
        }
      };
      xhr.onerror = () => reject(new Error("读取文件时连接中断。请确认随堂记仍在运行。"));
      xhr.onabort = () => reject(new Error("文件读取已取消。"));
      xhr.send(file);
    });
  }

  async function startLoopback() {
    if (state.startBusy) return;
    if (state.meta && state.meta.active_session_id) {
      await openSession(state.meta.active_session_id);
      return;
    }
    setStartBusy(true, "正在开始…");
    try {
      const deviceValue = nodes.deviceSelect.value;
      const snapshot = await api("/api/sessions", {
        method: "POST",
        json: {
          title: nodes.titleInput.value.trim(),
          language: nodes.languageSelect.value,
          hint: nodes.hintInput.value.trim(),
          device_index: deviceValue === "" ? null : Number(deviceValue),
        },
      });
      enterSession(snapshot);
      toast("已开始等待声音。现在请切换到视频窗口并播放。", "success", 5000);
    } catch (error) {
      toast(error.message || "无法开始记录", "error", 6000);
      try { await loadMeta(); scheduleMetaRefresh(); } catch (_error) { /* ignore */ }
    } finally {
      setStartBusy(false);
    }
  }

  async function startFile() {
    if (state.startBusy) return;
    if (state.meta && state.meta.active_session_id) {
      await openSession(state.meta.active_session_id);
      return;
    }
    if (!state.file) {
      toast("先选择一个视频或音频文件。", "error");
      return;
    }
    setStartBusy(true, "正在读取文件…");
    nodes.uploadProgress.hidden = false;
    nodes.uploadBar.style.width = "0%";
    nodes.uploadLabel.textContent = "正在读取文件…";
    const params = new URLSearchParams({
      name: state.file.name,
      title: nodes.titleInput.value.trim(),
      language: nodes.languageSelect.value,
      hint: nodes.hintInput.value.trim(),
    });
    try {
      const snapshot = await uploadFileWithProgress(state.file, params);
      resetFilePicker();
      enterSession(snapshot);
      toast("文件已接上，正在按原速实时转写。", "success", 4600);
    } catch (error) {
      toast(error.message || "文件读取失败", "error", 7000);
    } finally {
      nodes.uploadProgress.hidden = true;
      setStartBusy(false);
    }
  }

  async function startDemo() {
    if (state.startBusy) return;
    if (state.meta && state.meta.active_session_id) {
      await openSession(state.meta.active_session_id);
      return;
    }
    setStartBusy(true, "正在载入示例课…");
    try {
      const snapshot = await api("/api/demo", {
        method: "POST",
        json: {
          title: nodes.titleInput.value.trim(),
          language: nodes.languageSelect.value,
          hint: nodes.hintInput.value.trim(),
        },
      });
      enterSession(snapshot);
      toast("示例课已开始，按原速实时生成字幕和学习文档。", "success", 5200);
    } catch (error) {
      toast(error.message || "示例课启动失败", "error", 6000);
    } finally {
      setStartBusy(false);
    }
  }

  /* ────────────────────────────── Session polling / enter ────────────────────────────── */

  function resetSessionUi() {
    clear(nodes.transcriptList);
    clear(nodes.sectionsList);
    clear(nodes.termsList);
    clear(nodes.quizList);
    clear(nodes.pitfallsList);
    clear(nodes.uncertainList);
    nodes.transcriptScroll.scrollTop = 0;
    nodes.notesScroll.scrollTop = 0;
    nodes.interimLine.hidden = true;
    nodes.interimText.textContent = "";
    nodes.transcriptEmpty.hidden = false;
    nodes.exportActions.hidden = true;
    nodes.summaryCard.classList.add("is-empty");
    nodes.summaryText.textContent = "等模型听完第一小段，这里会出现这节课的概览。";
    nodes.notesEmpty.hidden = false;
    nodes.termsSection.hidden = true;
    nodes.quizSection.hidden = true;
    nodes.pitfallsSection.hidden = true;
    nodes.uncertainSection.hidden = true;
    state.renderedSegmentCount = 0;
    state.notesStamp = "";
    state.lastSectionCount = 0;
    state.openQuiz.clear();
    state.pollFailures = 0;
    state.stopBusy = false;
  }

  function enterSession(snapshot) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
    state.currentId = snapshot.id;
    state.session = snapshot;
    resetSessionUi();
    showView("live");
    nodes.stopBtn.disabled = false;
    nodes.stopBtn.textContent = "结束并定稿";
    renderSession(snapshot, true);
    if (ACTIVE.has(snapshot.status)) schedulePoll(550);
  }

  async function openSession(sessionId) {
    if (!sessionId) return;
    if (state.meta && state.meta.active_session_id && state.meta.active_session_id !== sessionId) {
      toast("有一节课正在记录中，请先回到它。", "info");
      return;
    }
    try {
      const snapshot = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
      enterSession(snapshot);
    } catch (error) {
      toast(error.message || "无法打开这次课程", "error", 6000);
    }
  }

  function schedulePoll(delay = 700) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = window.setTimeout(pollOnce, delay);
  }

  async function pollOnce() {
    const sessionId = state.currentId;
    if (!sessionId) return;
    state.polling = true;
    try {
      const snapshot = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
      state.polling = false;
      if (state.currentId !== sessionId) return;
      state.pollFailures = 0;
      state.session = snapshot;
      renderSession(snapshot);
      if (ACTIVE.has(snapshot.status)) schedulePoll(650);
    } catch (error) {
      state.polling = false;
      if (state.currentId !== sessionId) return;
      state.pollFailures += 1;
      if (error.status === 404) {
        toast("这次课程记录已不存在。", "error");
        goHome();
        return;
      }
      if (state.pollFailures <= 3) {
        schedulePoll(1400 * state.pollFailures);
      } else {
        toast("和本地服务的连接中断了，正在重试…", "error", 5000);
        schedulePoll(2500);
      }
    }
  }

  async function goHome(options = {}) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
    state.currentId = null;
    state.session = null;
    state.polling = false;
    state.stopBusy = false;
    showView("home");
    document.title = "随堂记 · 本地实时学习文档";
    try {
      await loadMeta();
      scheduleMetaRefresh();
    } catch (error) {
      toast(error.message || "无法读取课程列表", "error", 6000);
    }
    if (!options.silent) window.scrollTo(0, 0);
  }

  async function stopSession() {
    if (!state.session || state.stopBusy) return;
    if (!["waiting", "live"].includes(state.session.status)) return;
    const sessionId = state.session.id;
    state.stopBusy = true;
    nodes.stopBtn.disabled = true;
    nodes.stopBtn.textContent = "正在收尾…";
    try {
      const snapshot = await api(`/api/sessions/${encodeURIComponent(sessionId)}/stop`, { method: "POST" });
      if (state.currentId !== sessionId) return;
      state.session = snapshot;
      renderSession(snapshot);
      if (ACTIVE.has(snapshot.status)) schedulePoll(500);
    } catch (error) {
      toast(error.message || "结束记录失败", "error", 6000);
      state.stopBusy = false;
      nodes.stopBtn.disabled = false;
      nodes.stopBtn.textContent = "结束并定稿";
    }
  }

  /* ────────────────────────────── Live rendering ────────────────────────────── */

  function renderSession(snapshot, isInitial = false) {
    const status = snapshot.status || "waiting";
    const active = ACTIVE.has(status);
    const notes = snapshot.notes || {};
    nodes.sessionTitle.textContent = snapshot.title || "未命名课程";
    nodes.sessionTitle.title = snapshot.title || "未命名课程";
    const date = formatDateFromTs(snapshot.created_ts);
    nodes.sessionSub.textContent = [snapshot.source_label || "", LANGUAGE_LABEL[snapshot.language] || "", date].filter(Boolean).join(" · ");
    nodes.sessionEyebrow.textContent = active ? "LIVE SESSION · 正在记录" : (status === "done" ? "STUDY NOTES · 已定稿" : "SESSION · 记录结束");
    document.title = `${snapshot.title || "随堂记"} · 随堂记`;

    nodes.timer.textContent = formatTime(snapshot.audio_seconds);
    nodes.statusPill.textContent = STATUS_LABEL[status] || status;
    nodes.statusPill.className = `status-pill is-${status}`;
    nodes.waitingBanner.hidden = status !== "waiting";
    nodes.waitDevice.textContent = snapshot.source_label || "";
    nodes.waitDevice.title = snapshot.source_label || "";

    const alertParts = [];
    if (snapshot.error) alertParts.push(snapshot.error);
    else if (snapshot.warning) alertParts.push(snapshot.warning);
    if (snapshot.error && snapshot.warning) alertParts.push(snapshot.warning);
    nodes.sessionAlert.hidden = alertParts.length === 0;
    nodes.sessionAlert.textContent = alertParts.join(" ");
    nodes.sessionAlert.className = `session-alert${snapshot.error ? "" : " is-warning"}`;

    if (status === "waiting" || status === "live") {
      nodes.stopBtn.hidden = false;
      nodes.stopBtn.disabled = false;
      nodes.stopBtn.textContent = "结束并定稿";
    } else if (status === "finalizing") {
      nodes.stopBtn.hidden = false;
      nodes.stopBtn.disabled = true;
      nodes.stopBtn.textContent = "正在定稿…";
    } else {
      nodes.stopBtn.hidden = true;
    }
    if (state.stopBusy && status === "finalizing") nodes.stopBtn.disabled = true;

    nodes.transcriptPanel.classList.toggle("is-listening", status === "live");
    renderTranscript(snapshot);
    renderNotes(snapshot);
    updateNoteStatus(snapshot);
    updateNotesFoot(status, snapshot);
    updateExportUi(snapshot);
  }

  function renderTranscript(snapshot) {
    const segments = Array.isArray(snapshot.segments) ? snapshot.segments : [];
    const scroll = nodes.transcriptScroll;
    const scrollFollow = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 120;
    const list = nodes.transcriptList;

    if (segments.length < state.renderedSegmentCount) {
      clear(list);
      state.renderedSegmentCount = 0;
    }
    for (let i = state.renderedSegmentCount; i < segments.length; i += 1) {
      const segment = segments[i];
      const line = node("div", "transcript-line");
      line.appendChild(node("span", "ts", `[${formatTime(segment.start)}]`));
      line.appendChild(node("p", "", segment.text || ""));
      list.appendChild(line);
    }
    state.renderedSegmentCount = segments.length;
    nodes.segmentCount.textContent = `${segments.length} 段`;

    const interim = snapshot.interim && snapshot.interim.text ? snapshot.interim : null;
    nodes.interimLine.hidden = !interim;
    nodes.interimText.textContent = interim ? interim.text : "";
    const empty = segments.length === 0 && !interim;
    nodes.transcriptEmpty.hidden = !empty;
    const status = snapshot.status;
    if (empty) {
      if (status === "waiting") {
        nodes.transcriptEmptyTitle.textContent = "现在请切换到视频窗口并播放。";
        nodes.transcriptEmptyText.textContent = "听到第一段声音后，字会跟着出现；切窗口的时间不算进时间轴。";
      } else if (status === "finalizing") {
        nodes.transcriptEmptyTitle.textContent = "正在收尾最后一段声音…";
        nodes.transcriptEmptyText.textContent = "已完成的部分会保存在这次记录里。";
      } else if (status === "done") {
        nodes.transcriptEmptyTitle.textContent = "这次没有识别到讲解内容。";
        nodes.transcriptEmptyText.textContent = "请确认视频有声音，并且播放设备就是刚才选择的设备。可以返回再试一次。";
      } else if (status === "error" || status === "interrupted") {
        nodes.transcriptEmptyTitle.textContent = "这次没有记到字幕。";
        nodes.transcriptEmptyText.textContent = "查看上方的提示，返回后重试。";
      } else {
        nodes.transcriptEmptyTitle.textContent = "正在听第一句讲解…";
        nodes.transcriptEmptyText.textContent = "声音响起后，字会跟着出现。";
      }
    }
    if (scrollFollow && (segments.length || interim)) scroll.scrollTop = scroll.scrollHeight;
  }

  function notesStamp(snapshot) {
    const n = snapshot.notes || {};
    const sections = Array.isArray(n.sections) ? n.sections : [];
    const terms = Array.isArray(n.terms) ? n.terms : [];
    const questions = Array.isArray(n.questions) ? n.questions : [];
    const points = sections.reduce((sum, section) => sum + (Array.isArray(section.points) ? section.points.length : 0), 0);
    return [n.updated_at || "", n.finalized ? "final" : "live", n.summary || "", sections.length, points, terms.length, questions.length].join("|");
  }

  function renderNotes(snapshot) {
    const notes = snapshot.notes || {};
    const stamp = notesStamp(snapshot);
    if (stamp === state.notesStamp) return;
    const scroll = nodes.notesScroll;
    const oldTop = scroll.scrollTop;
    const follow = state.lastSectionCount > 0 && scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 120;
    const previousSections = state.lastSectionCount;
    state.notesStamp = stamp;

    const summary = (notes.summary || "").trim();
    nodes.summaryCard.classList.toggle("is-empty", !summary);
    nodes.summaryText.textContent = summary || (snapshot.status === "done" ? "这次记录还没有整理出概览。" : "等模型听完第一小段，这里会出现这节课的概览。");

    const sections = Array.isArray(notes.sections) ? notes.sections : [];
    const terms = Array.isArray(notes.terms) ? notes.terms : [];
    const questions = Array.isArray(notes.questions) ? notes.questions : [];
    const pitfalls = Array.isArray(notes.pitfalls) ? notes.pitfalls : [];
    const uncertain = Array.isArray(notes.uncertain) ? notes.uncertain : [];

    clear(nodes.sectionsList);
    sections.forEach((section, index) => {
      const article = node("article", "note-section");
      const head = node("div", "note-section-head");
      head.appendChild(node("span", "sec-index", String(index + 1).padStart(2, "0")));
      head.appendChild(node("h3", "", section.heading || "要点记录"));
      head.appendChild(node("span", "sec-time", `${formatTime(section.start)} – ${formatTime(section.end)}`));
      article.appendChild(head);
      const points = Array.isArray(section.points) ? section.points : [];
      if (points.length) {
        const list = node("ul", "note-points");
        for (const point of points) list.appendChild(node("li", "", point));
        article.appendChild(list);
      }
      nodes.sectionsList.appendChild(article);
    });
    state.lastSectionCount = sections.length;
    nodes.notesEmpty.hidden = sections.length > 0 || terms.length > 0 || questions.length > 0;

    clear(nodes.termsList);
    for (const term of terms) {
      const row = node("div", "term-row");
      row.appendChild(node("dt", "", term.term || ""));
      row.appendChild(node("dd", "", term.definition || ""));
      nodes.termsList.appendChild(row);
    }
    nodes.termsSection.hidden = terms.length === 0;

    clear(nodes.quizList);
    questions.forEach((item, index) => {
      const question = String(item.question || "");
      const key = `${index}|${question}`;
      const details = node("details", "quiz-item");
      const summaryEl = node("summary");
      summaryEl.appendChild(node("span", "quiz-num", `Q${index + 1}`));
      summaryEl.appendChild(node("span", "", question));
      details.appendChild(summaryEl);
      const answer = node("div", "quiz-answer");
      answer.appendChild(node("strong", "", "参考答案"));
      answer.appendChild(document.createElement("br"));
      answer.appendChild(document.createTextNode(String(item.answer || "")));
      details.appendChild(answer);
      if (state.openQuiz.has(key)) details.open = true;
      details.addEventListener("toggle", () => {
        if (details.open) state.openQuiz.add(key);
        else state.openQuiz.delete(key);
      });
      nodes.quizList.appendChild(details);
    });
    nodes.quizSection.hidden = questions.length === 0;

    clear(nodes.pitfallsList);
    for (const item of pitfalls) nodes.pitfallsList.appendChild(node("li", "", item));
    nodes.pitfallsSection.hidden = pitfalls.length === 0;

    clear(nodes.uncertainList);
    for (const item of uncertain) nodes.uncertainList.appendChild(node("li", "", item));
    nodes.uncertainSection.hidden = uncertain.length === 0;

    if (follow) scroll.scrollTop = scroll.scrollHeight;
    else scroll.scrollTop = Math.min(oldTop, Math.max(0, scroll.scrollHeight - scroll.clientHeight));
    if (previousSections === 0 && sections.length === 0) scroll.scrollTop = 0;
  }

  function updateNoteStatus(snapshot) {
    const status = snapshot.status;
    const model = snapshot.llm || {};
    const noteState = snapshot.note_status || {};
    let text = "准备整理";
    let cls = "";
    if (status === "waiting") {
      text = "等待讲解声音";
    } else if (status === "live" || status === "starting") {
      if (model.status && model.status !== "ready") {
        if (model.status === "error" || model.status === "missing") {
          text = "整理模型未就绪，字幕照常记录";
          cls = "is-error";
        } else {
          text = "整理模型加载中，字幕先到";
          cls = "is-busy";
        }
      } else if (noteState.state === "ok") {
        text = noteState.message || "刚刚更新";
        cls = "is-ok";
      } else if (noteState.state === "retrying" || noteState.state === "error") {
        text = noteState.message || "整理重试中…";
        cls = noteState.state === "error" ? "is-error" : "is-busy";
      } else {
        text = noteState.message || "正在等第一段讲解…";
        cls = "is-busy";
      }
    } else if (status === "finalizing") {
      text = noteState.message || "正在把实时草稿整理成学案…";
      cls = "is-busy";
    } else if (status === "done") {
      text = "已定稿 · 可以下载了";
      cls = "is-ok";
    } else if (status === "interrupted") {
      text = "记录未完成 · 可导出草稿";
      cls = "is-error";
    } else if (status === "error") {
      text = "记录中断";
      cls = "is-error";
    }
    nodes.noteStatus.className = `note-status ${cls}`.trim();
    nodes.noteStatus.textContent = text;
    nodes.noteStatus.title = text;
    nodes.noteStatus.setAttribute("aria-live", "polite");
  }

  function updateNotesFoot(status, snapshot) {
    if (status === "done") {
      nodes.notesFoot.textContent = "已定稿 · 可在上方下载 Markdown 或可打印 HTML";
    } else if (status === "finalizing") {
      nodes.notesFoot.textContent = "正在整合全文 · 稍等片刻";
    } else if (status === "live" || status === "waiting") {
      nodes.notesFoot.textContent = "实时草稿 · 定稿后会重新整理全文";
    } else {
      nodes.notesFoot.textContent = "记录未完成 · 可下载当前草稿";
    }
  }

  function updateExportUi(snapshot) {
    const status = snapshot.status || "";
    const hasContent = Boolean((snapshot.segments || []).length || (snapshot.notes && snapshot.notes.summary));
    const can = !ACTIVE.has(status) && hasContent;
    nodes.exportActions.hidden = !can;
    nodes.exportBtns.forEach((button) => { button.disabled = state.exportBusy; });
  }

  async function downloadExport(format) {
    if (state.exportBusy || !state.currentId || !state.session) return;
    if (ACTIVE.has(state.session.status)) {
      toast("请先结束并定稿，再导出学习文档。", "info");
      return;
    }
    const sessionId = state.currentId;
    state.exportBusy = true;
    updateExportUi(state.session);
    try {
      const response = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/export?format=${format}`, {
        headers: { "X-App-Token": TOKEN },
        cache: "no-store",
      });
      if (!response.ok) {
        let detail = `导出失败（HTTP ${response.status}）`;
        try {
          const data = await response.json();
          if (data && data.detail) detail = data.detail;
        } catch (_error) { /* keep generic */ }
        throw new Error(detail);
      }
      const blob = await response.blob();
      const heading = nodes.sessionTitle.textContent || "随堂记";
      let filename = `${heading}_随堂记.${format === "html" ? "html" : "md"}`;
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
      if (match) {
        try { filename = decodeURIComponent(match[1]); } catch (_error) { /* keep fallback */ }
      }
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 4000);
      toast(format === "html" ? "HTML 已开始下载，可用浏览器打印或另存为 PDF。" : "Markdown 已开始下载。", "success");
    } catch (error) {
      toast(error.message || "导出失败", "error", 6000);
    } finally {
      state.exportBusy = false;
      if (state.session) updateExportUi(state.session);
    }
  }

  /* ────────────────────────────── Bound events ────────────────────────────── */

  function bindEvents() {
    nodes.sourceTabs.forEach((tab) => {
      tab.addEventListener("click", () => setSource(tab.dataset.source));
    });

    nodes.refreshDevicesBtn.addEventListener("click", async () => {
      nodes.refreshDevicesBtn.disabled = true;
      nodes.refreshDevicesBtn.textContent = "刷新中…";
      try {
        await loadMeta({ refreshAudio: true });
        toast("已刷新系统声音设备。", "success", 2500);
      } catch (error) {
        toast(error.message || "刷新设备失败", "error");
      } finally {
        nodes.refreshDevicesBtn.disabled = false;
        nodes.refreshDevicesBtn.textContent = "刷新设备";
      }
    });

    nodes.fileInput.addEventListener("change", () => {
      if (nodes.fileInput.files && nodes.fileInput.files[0]) setFile(nodes.fileInput.files[0]);
    });
    nodes.dropZone.addEventListener("click", () => nodes.fileInput.click());
    nodes.dropZone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        nodes.fileInput.click();
      }
    });
    for (const name of ["dragenter", "dragover"]) {
      nodes.dropZone.addEventListener(name, (event) => {
        event.preventDefault();
        event.stopPropagation();
        nodes.dropZone.classList.add("is-dragover");
      });
    }
    nodes.dropZone.addEventListener("dragleave", (event) => {
      event.preventDefault();
      if (!nodes.dropZone.contains(event.relatedTarget)) nodes.dropZone.classList.remove("is-dragover");
    });
    nodes.dropZone.addEventListener("drop", (event) => {
      event.preventDefault();
      event.stopPropagation();
      nodes.dropZone.classList.remove("is-dragover");
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files[0]) setFile(files[0]);
    });
    window.addEventListener("dragover", (event) => {
      if (state.view === "home" && state.source === "file") event.preventDefault();
    });
    window.addEventListener("drop", (event) => {
      if (state.view === "home" && state.source === "file") event.preventDefault();
    });

    nodes.titleInput.addEventListener("input", () => {
      if (state.autoTitle !== null && nodes.titleInput.value !== state.autoTitle) state.autoTitle = null;
    });

    nodes.startForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (state.startBusy) return;
      if (state.meta && state.meta.active_session_id) {
        openSession(state.meta.active_session_id);
        return;
      }
      if (state.source === "file") startFile();
      else startLoopback();
    });

    nodes.demoBtn.addEventListener("click", () => startDemo());
    nodes.resumeBtn.addEventListener("click", () => {
      const id = state.meta && state.meta.active_session_id;
      if (id) openSession(id);
    });
    nodes.stopBtn.addEventListener("click", () => stopSession());
    nodes.backBtn.addEventListener("click", () => goHome());
    nodes.homeNav.addEventListener("click", () => goHome());
    nodes.brand.addEventListener("click", (event) => {
      event.preventDefault();
      if (state.view === "live") goHome();
      else window.scrollTo({ top: 0, behavior: "smooth" });
    });
    nodes.exportBtns.forEach((button) => {
      button.addEventListener("click", () => downloadExport(button.dataset.export));
    });
    window.addEventListener("beforeunload", (event) => {
      if (state.session && ACTIVE.has(state.session.status)) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }

  async function init() {
    bindEvents();
    setSource("loopback");
    try {
      await loadMeta();
      scheduleMetaRefresh();
      if (state.meta && state.meta.active_session_id) {
        await openSession(state.meta.active_session_id);
      } else {
        showView("home");
      }
    } catch (error) {
      showView("home");
      toast(error.message || "无法连接本地服务", "error", 8000);
    } finally {
      state.initialized = true;
      closeLoading();
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
