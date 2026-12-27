(() => {
  const state = {
    files: [],
    entities: [],
    uncheckedValues: new Set(),
    filterCat: "ALL",
    searchQuery: "",
    mappingData: null,
    mappingFile: null,
    restoreTargetFile: null,
    preset: "general",
    activeJobId: null,
    cancelRequested: false,
    elapsedTimer: null,
    lastDownload: null,
  };

  const PRESET_CATS = {
    general: ["COMPANY", "PERSON", "ID_CARD", "USCC", "BANK_ACCOUNT", "PHONE", "EMAIL", "ADDRESS"],
    ipo_prospectus: [
      "COMPANY", "PERSON", "ID_CARD", "HK_PASSPORT_ID", "USCC",
      "BANK_ACCOUNT", "CASE_NUMBER", "IP_CERT_NO", "PHONE", "EMAIL", "ADDRESS",
    ],
    legal_instrument: [
      "COMPANY", "PERSON", "ID_CARD", "HK_PASSPORT_ID", "USCC",
      "BANK_ACCOUNT", "CASE_NUMBER", "IP_CERT_NO", "LAWYER_LICENSE", "LICENSE_PLATE",
      "PHONE", "EMAIL", "ADDRESS",
    ],
  };

  const PRESET_HINTS = {
    general: "标准脱敏规则 · 零配置即用",
    ipo_prospectus: "中英双语、释义简称联动、港澳/护照、监管白名单",
    legal_instrument: "诉讼/仲裁/公证案号、角色锚点、律师执业证、司法白名单",
  };

  const PREFS_KEY = "local_desensitizer_prefs_v1";
  const SUPPORTED_EXTS = new Set([
    ".doc", ".docx", ".xlsx", ".pptx", ".pdf", ".txt", ".md",
    ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff",
  ]);
  const LEGACY_OFFICE_TIPS = {
    ".xls": ".xlsx",
    ".ppt": ".pptx",
    ".wps": ".docx",
    ".et": ".xlsx",
    ".dps": ".pptx",
  };
  const IMG_EXTS = new Set([".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"]);

  // Elements
  const presetHint = document.getElementById("presetHint");
  const advSummaryMeta = document.getElementById("advSummaryMeta");
  const dropzone = document.getElementById("dropzone");
  const dragOverlay = document.getElementById("dragOverlay");
  const fileInput = document.getElementById("fileInput");
  const folderInput = document.getElementById("folderInput");
  const btnLoadSample = document.getElementById("btnLoadSample");
  const btnPickFiles = document.getElementById("btnPickFiles");
  const btnPickFolder = document.getElementById("btnPickFolder");
  const btnClearFiles = document.getElementById("btnClearFiles");
  const dropNotice = document.getElementById("dropNotice");
  const fileQueueWrap = document.getElementById("fileQueueWrap");
  const fileQueueSummary = document.getElementById("fileQueueSummary");
  const fileQueueList = document.getElementById("fileQueueList");
  const btnAnalyze = document.getElementById("btnAnalyze");
  const btnRedact = document.getElementById("btnRedact");
  const redactStatus = document.getElementById("redactStatus");
  const progressWrap = document.getElementById("progressWrap");
  const progressBar = document.getElementById("progressBar");
  const progressText = document.getElementById("progressText");
  const progressElapsed = document.getElementById("progressElapsed");
  const btnCancelJob = document.getElementById("btnCancelJob");
  const resultBanner = document.getElementById("resultBanner");
  const resultTitle = document.getElementById("resultTitle");
  const resultDesc = document.getElementById("resultDesc");
  const btnRedownload = document.getElementById("btnRedownload");
  const entitySearch = document.getElementById("entitySearch");
  const entityFilterPills = document.getElementById("entityFilterPills");
  const entityCheckCount = document.getElementById("entityCheckCount");

  function setStatus(el, msg, kind = "") {
    el.textContent = msg;
    el.className = "status-msg" + (kind ? ` ${kind}` : "");
  }

  function formatBytes(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function getExt(name) {
    const dot = name.lastIndexOf(".");
    return dot >= 0 ? name.slice(dot).toLowerCase() : "";
  }

  function badgeClass(ext) {
    if (ext === ".pdf") return "pdf";
    if (ext === ".xlsx") return "xlsx";
    if (ext === ".pptx") return "pptx";
    if (IMG_EXTS.has(ext)) return "img";
    if (ext === ".txt" || ext === ".md") return "txt";
    return "";
  }

  function updateAdvSummary() {
    const catCount = document.querySelectorAll('input[name="cat"]:checked').length;
    const customRaw = document.getElementById("customTerms").value.trim();
    const customCount = customRaw ? customRaw.split(/[\n,，;；]+/).map((s) => s.trim()).filter(Boolean).length : 0;
    const parts = [`已选 ${catCount} 类`];
    if (customCount > 0) parts.push(`自定义词 ${customCount} 个`);
    advSummaryMeta.textContent = parts.join(" · ");
  }

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  // Preset switching
  document.querySelectorAll(".preset-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      const mode = pill.dataset.preset;
      state.preset = mode;
      document.querySelectorAll(".preset-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      const enabledSet = new Set(PRESET_CATS[mode] || PRESET_CATS.general);
      document.querySelectorAll('input[name="cat"]').forEach((cb) => {
        cb.checked = enabledSet.has(cb.value);
      });
      const optAliases = document.getElementById("optAliases");
      const optWhitelist = document.getElementById("optWhitelist");
      optAliases.checked = mode === "ipo_prospectus" || mode === "legal_instrument";
      optWhitelist.checked = true;
      presetHint.textContent = PRESET_HINTS[mode] || PRESET_HINTS.general;
      updateAdvSummary();
      savePrefs();
    });
  });

  // Prefs
  function savePrefs() {
    try {
      const strategyEl = document.querySelector('input[name="strategy"]:checked');
      const prefs = {
        preset: state.preset,
        strategy: strategyEl ? strategyEl.value : "placeholder",
        categories: Array.from(document.querySelectorAll('input[name="cat"]:checked')).map((el) => el.value),
        custom_terms: document.getElementById("customTerms").value,
        optAliases: document.getElementById("optAliases").checked,
        optWhitelist: document.getElementById("optWhitelist").checked,
        optStripMeta: document.getElementById("optStripMeta").checked,
        optReversible: document.getElementById("optReversible").checked,
        optReport: document.getElementById("optReport").checked,
        optOcr: document.getElementById("optOcr").checked,
        optRedStamps: document.getElementById("optRedStamps").checked,
      };
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
    } catch (_) {}
  }

  function loadPrefs() {
    try {
      const raw = localStorage.getItem(PREFS_KEY);
      if (!raw) return;
      const p = JSON.parse(raw);
      if (p.preset && PRESET_CATS[p.preset]) {
        state.preset = p.preset;
        document.querySelectorAll(".preset-pill").forEach((pill) => {
          pill.classList.toggle("active", pill.dataset.preset === p.preset);
        });
        presetHint.textContent = PRESET_HINTS[p.preset] || PRESET_HINTS.general;
      }
      if (p.strategy) {
        const r = document.querySelector(`input[name="strategy"][value="${p.strategy}"]`);
        if (r) r.checked = true;
      }
      if (Array.isArray(p.categories)) {
        const cset = new Set(p.categories);
        document.querySelectorAll('input[name="cat"]').forEach((cb) => { cb.checked = cset.has(cb.value); });
      }
      if (typeof p.custom_terms === "string") document.getElementById("customTerms").value = p.custom_terms;
      ["optAliases", "optWhitelist", "optStripMeta", "optReversible", "optReport", "optOcr", "optRedStamps"].forEach((id) => {
        if (typeof p[id] === "boolean") document.getElementById(id).checked = p[id];
      });
      if (p.strategy === "delivery_mask") {
        const optRev = document.getElementById("optReversible");
        optRev.checked = false;
        optRev.disabled = true;
      }
    } catch (_) {}
  }

  // Batch File Queue (append, deduplicate, single remove, clear)
  function fileKey(f) {
    return `${f.name}::${f.size}::${f.lastModified || 0}`;
  }

  function renderFileQueue() {
    const arr = state.files;
    if (!arr.length) {
      fileQueueWrap.classList.add("hidden");
      fileQueueList.innerHTML = "";
      btnAnalyze.disabled = true;
      btnRedact.disabled = true;
      return;
    }

    const totalBytes = arr.reduce((sum, f) => sum + f.size, 0);
    fileQueueSummary.textContent = `待处理 ${arr.length} 份文件 · 共 ${formatBytes(totalBytes)}（同批次统一编号）`;
    fileQueueList.innerHTML = "";

    arr.forEach((f, idx) => {
      const ext = getExt(f.name);
      const li = document.createElement("li");
      li.className = "file-queue-item";

      const badge = document.createElement("span");
      badge.className = `file-ext-badge ${badgeClass(ext)}`.trim();
      badge.textContent = ext ? ext.slice(1) : "FILE";

      const nameEl = document.createElement("span");
      nameEl.className = "file-name";
      nameEl.textContent = f.name;
      nameEl.title = f.webkitRelativePath || f.name;

      const sizeEl = document.createElement("span");
      sizeEl.className = "file-size";
      sizeEl.textContent = formatBytes(f.size);

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "file-remove";
      rmBtn.textContent = "×";
      rmBtn.title = "从列表移除";
      rmBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        state.files.splice(idx, 1);
        state.entities = [];
        document.getElementById("previewCard").classList.add("hidden");
        renderFileQueue();
      });

      li.append(badge, nameEl, sizeEl, rmBtn);
      fileQueueList.appendChild(li);
    });

    fileQueueWrap.classList.remove("hidden");
    btnAnalyze.disabled = false;
    btnRedact.disabled = false;
  }

  function setDropNotice(msg, kind = "") {
    if (!dropNotice) return;
    if (!msg) {
      dropNotice.textContent = "";
      dropNotice.className = "drop-notice hidden";
      return;
    }
    dropNotice.textContent = msg;
    dropNotice.className = "drop-notice" + (kind ? ` ${kind}` : "");
  }

  function formatSkippedReason(name) {
    if (!name) return "无法识别的文件";
    if (name.startsWith("~$")) return `${name}（Office 临时锁文件）`;
    const ext = getExt(name);
    if (LEGACY_OFFICE_TIPS[ext]) {
      return `${name}（暂不支持 ${ext}，请先另存为 ${LEGACY_OFFICE_TIPS[ext]}）`;
    }
    return ext ? `${name}（暂不支持 ${ext} 格式）` : `${name}（不支持文件夹或无扩展名文件）`;
  }

  function appendFiles(fileList) {
    const incoming = Array.from(fileList || []).filter(Boolean);
    if (!incoming.length) return;

    const existing = new Set(state.files.map(fileKey));
    let added = 0;
    let skipped = 0;
    let duped = 0;
    const skippedDetails = [];

    for (const f of incoming) {
      if (!f.name || f.name.startsWith("~$") || !SUPPORTED_EXTS.has(getExt(f.name))) {
        skipped += 1;
        if (skippedDetails.length < 3) skippedDetails.push(formatSkippedReason(f.name));
        continue;
      }
      const k = fileKey(f);
      if (existing.has(k)) {
        duped += 1;
        continue;
      }
      existing.add(k);
      state.files.push(f);
      added += 1;
    }

    if (added > 0) {
      state.entities = [];
      document.getElementById("previewCard").classList.add("hidden");
      resultBanner.classList.add("hidden");
      renderFileQueue();
      const notes = [`已添加 ${added} 份文件`];
      if (duped > 0) notes.push(`跳过重复 ${duped} 份`);
      if (skipped > 0) {
        notes.push(`已跳过 ${skipped} 份：${skippedDetails.join("；")}${skipped > skippedDetails.length ? "…" : ""}`);
        setDropNotice(`已跳过不支持的文件：${skippedDetails.join("；")}${skipped > skippedDetails.length ? "…" : ""}`, "warn");
      } else {
        setDropNotice("");
      }
      setStatus(redactStatus, notes.join("，"), skipped > 0 ? "" : "ok");
    } else if (skipped > 0 && duped === 0) {
      const msg = `未能添加：${skippedDetails.join("；")}${skipped > skippedDetails.length ? "…" : ""}`;
      setDropNotice(msg, "err");
      setStatus(redactStatus, msg, "err");
    } else if (skipped > 0 && duped > 0) {
      const msg = `未新增文件（重复 ${duped} 份，跳过 ${skipped} 份：${skippedDetails.join("；")}${skipped > skippedDetails.length ? "…" : ""}）`;
      setDropNotice(msg, "err");
      setStatus(redactStatus, msg, "err");
    } else if (duped > 0) {
      const msg = `所选 ${duped} 份文件已在列表中，未重复添加。`;
      setDropNotice(msg, "info");
      setStatus(redactStatus, msg);
    }
  }

  dropzone.addEventListener("click", (e) => {
    if (
      e.target.closest("#fileQueueWrap") ||
      e.target.closest("#dropNotice") ||
      e.target.closest("#btnPickFolder") ||
      e.target.closest("#btnPickFiles") ||
      e.target.closest("#btnLoadSample")
    ) return;
    fileInput.click();
  });
  btnLoadSample.addEventListener("click", (e) => {
    e.stopPropagation();
    const sampleText = [
      "股权转让协议（虚构示例）",
      "",
      "转让方（甲方）：星海创新科技有限公司（以下简称“星海科技”）",
      "法定代表人：张伟",
      "统一社会信用代码：91310115MA1K4ABCDE",
      "注册地址：上海市浦东新区张江路888号3幢12层",
      "联系电话：13800138000",
      "电子邮箱：zhangwei@xinghai-demo.example",
      "",
      "受让方（乙方）：明德投资合伙企业（有限合伙）（以下简称“明德投资”）",
      "执行事务合伙人：李明",
      "身份证号：110101199001011237",
      "收款账号：6222 0210 0111 2222 333",
      "",
      "第一条 标的股权",
      "星海科技同意将其持有的云图数据股份有限公司（以下简称“云图数据”）15% 股权转让予明德投资。",
      "若本协议履行产生争议，双方同意提交北京仲裁委员会仲裁解决（参照中国证券监督管理委员会相关监管规则）。",
      "",
      "第二条 签署与联系",
      "本协议由星海科技与明德投资于2025年6月18日签署。联系人：王芳，电话：+852 2123 4567。",
    ].join("\n");
    const sampleFile = new File(
      [sampleText],
      "示例_股权转让协议（虚构样本）.txt",
      { type: "text/plain;charset=utf-8", lastModified: Date.now() },
    );
    appendFiles([sampleFile]);
    document.getElementById("optAliases").checked = true;
    savePrefs();
    setStatus(redactStatus, "已载入虚构示例合同（可直接点击“扫描预览”或“一键脱敏并导出 ZIP”体验）", "ok");
  });
  btnPickFiles.addEventListener("click", (e) => {
    e.stopPropagation();
    fileInput.click();
  });
  btnPickFolder.addEventListener("click", (e) => {
    e.stopPropagation();
    folderInput.click();
  });
  btnClearFiles.addEventListener("click", (e) => {
    e.stopPropagation();
    state.files = [];
    state.entities = [];
    document.getElementById("previewCard").classList.add("hidden");
    resultBanner.classList.add("hidden");
    setDropNotice("");
    setStatus(redactStatus, "");
    renderFileQueue();
  });

  fileInput.addEventListener("change", () => {
    appendFiles(fileInput.files);
    fileInput.value = "";
  });
  folderInput.addEventListener("change", () => {
    appendFiles(folderInput.files);
    folderInput.value = "";
  });

  // Window-level drag-and-drop protection & overlay
  let dragDepth = 0;
  function hasFiles(e) {
    if (!e.dataTransfer) return false;
    if (Array.from(e.dataTransfer.types || []).some((t) => String(t).toLowerCase() === "files")) return true;
    if (e.dataTransfer.items && Array.from(e.dataTransfer.items).some((it) => it.kind === "file")) return true;
    return Boolean(e.dataTransfer.files && e.dataTransfer.files.length > 0);
  }
  function extractDroppedFiles(dt) {
    if (!dt) return [];
    if (dt.files && dt.files.length) return Array.from(dt.files);
    if (dt.items && dt.items.length) {
      return Array.from(dt.items)
        .filter((it) => it.kind === "file")
        .map((it) => (it.getAsFile ? it.getAsFile() : null))
        .filter(Boolean);
    }
    return [];
  }
  window.addEventListener("dragenter", (e) => {
    if (!hasFiles(e)) return;
    if (document.getElementById("tab-restore").classList.contains("active")) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    dragDepth += 1;
    dragOverlay.classList.remove("hidden");
    dropzone.classList.add("dragover");
  });
  window.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
  });
  window.addEventListener("dragleave", (e) => {
    if (!hasFiles(e)) return;
    if (document.getElementById("tab-restore").classList.contains("active")) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      dragOverlay.classList.add("hidden");
      dropzone.classList.remove("dragover");
    }
  });
  window.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    dragOverlay.classList.add("hidden");
    dropzone.classList.remove("dragover");
    if (document.getElementById("tab-restore").classList.contains("active")) return;
    try {
      const files = extractDroppedFiles(e.dataTransfer);
      if (files.length) {
        appendFiles(files);
      } else {
        const msg = "未读取到拖入的文件，请点击“+ 添加文件”选择。";
        setDropNotice(msg, "err");
        setStatus(redactStatus, msg, "err");
      }
    } catch (err) {
      const msg = `读取拖入文件失败：${err.message || err}`;
      setDropNotice(msg, "err");
      setStatus(redactStatus, msg, "err");
    }
  });

  // Option listeners & prefs
  document.querySelectorAll('input[name="cat"], input[name="strategy"], #optAliases, #optWhitelist, #optStripMeta, #optReversible, #optReport, #optOcr, #optRedStamps').forEach((el) => {
    el.addEventListener("change", () => {
      updateAdvSummary();
      savePrefs();
    });
  });
  document.getElementById("customTerms").addEventListener("input", () => {
    updateAdvSummary();
    savePrefs();
  });
  document.getElementById("btnResetPrefs").addEventListener("click", () => {
    try { localStorage.removeItem(PREFS_KEY); } catch (_) {}
    location.reload();
  });

  loadPrefs();
  updateAdvSummary();

  function collectOptions(includeExcluded = false) {
    const categories = Array.from(document.querySelectorAll('input[name="cat"]:checked')).map((el) => el.value);
    const customRaw = document.getElementById("customTerms").value.trim();
    const customTerms = customRaw
      ? customRaw.split(/[\n,，;；]+/).map((s) => s.trim()).filter(Boolean)
      : [];
    if (customTerms.length && !categories.includes("CUSTOM")) {
      categories.push("CUSTOM");
    }

    const excludedValues = [];
    if (includeExcluded && state.entities.length) {
      for (const v of state.uncheckedValues) {
        excludedValues.push(v);
      }
    }

    const autoAliases = document.getElementById("optAliases").checked;
    if (autoAliases && !categories.includes("DEFINED_ALIAS")) {
      categories.push("DEFINED_ALIAS");
    }

    const strategyEl = document.querySelector('input[name="strategy"]:checked');
    const strategy = strategyEl ? strategyEl.value : "placeholder";

    return {
      preset: state.preset,
      strategy,
      categories,
      custom_terms: customTerms,
      excluded_values: excludedValues,
      reversible: strategy === "placeholder" && document.getElementById("optReversible").checked,
      generate_report: document.getElementById("optReport").checked,
      enable_ocr: document.getElementById("optOcr").checked,
      mask_red_stamps: document.getElementById("optRedStamps").checked,
      auto_extract_aliases: autoAliases,
      enable_whitelist: document.getElementById("optWhitelist").checked,
      strip_metadata: document.getElementById("optStripMeta").checked,
    };
  }

  function parseFilenameFromHeader(header, fallback) {
    if (!header) return fallback;
    const utf8Match = header.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match) {
      try { return decodeURIComponent(utf8Match[1]); } catch (_) {}
    }
    const asciiMatch = header.match(/filename="([^"]+)"/i);
    return asciiMatch ? asciiMatch[1] : fallback;
  }

  let activeDownloadUrl = null;
  function triggerDownload(blob, filename) {
    if (activeDownloadUrl) {
      URL.revokeObjectURL(activeDownloadUrl);
      activeDownloadUrl = null;
    }
    const url = URL.createObjectURL(blob);
    activeDownloadUrl = url;
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  // Elapsed timer & cooperative cancel helpers
  function startJobUi(initialPct, initialText) {
    state.cancelRequested = false;
    progressWrap.classList.remove("hidden");
    progressBar.className = "progress-bar";
    progressBar.style.width = `${initialPct}%`;
    progressText.textContent = `${initialPct}% · ${initialText}`;
    progressElapsed.textContent = "0s";
    btnCancelJob.disabled = false;
    btnCancelJob.classList.remove("hidden");
    const t0 = performance.now();
    if (state.elapsedTimer) clearInterval(state.elapsedTimer);
    state.elapsedTimer = setInterval(() => {
      const sec = Math.floor((performance.now() - t0) / 1000);
      progressElapsed.textContent = `${sec}s`;
    }, 500);
  }

  function stopJobUi(outcome) {
    if (state.elapsedTimer) {
      clearInterval(state.elapsedTimer);
      state.elapsedTimer = null;
    }
    state.activeJobId = null;
    btnCancelJob.classList.add("hidden");
    btnCancelJob.disabled = true;
    btnAnalyze.disabled = !state.files.length;
    btnRedact.disabled = !state.files.length;
    if (outcome === "done") {
      setTimeout(() => {
        if (!state.activeJobId && progressBar.className === "progress-bar") {
          progressWrap.classList.add("hidden");
        }
      }, 1500);
    } else if (outcome === "cancelled") {
      progressBar.className = "progress-bar cancelled";
    } else if (outcome === "error") {
      progressBar.className = "progress-bar error";
    }
  }

  btnCancelJob.addEventListener("click", async () => {
    if (!state.activeJobId || state.cancelRequested) return;
    state.cancelRequested = true;
    btnCancelJob.disabled = true;
    progressText.textContent = "正在取消…";
    try {
      await fetch(`/api/jobs/${state.activeJobId}/cancel`, { method: "POST" });
    } catch (_) {}
  });

  btnRedownload.addEventListener("click", () => {
    if (!state.lastDownload) return;
    triggerDownload(state.lastDownload.blob, state.lastDownload.filename);
  });

  function getFilteredEntities() {
    const q = state.searchQuery.trim().toLowerCase();
    return state.entities.filter((ent) => {
      if (state.filterCat !== "ALL" && ent.category_label !== state.filterCat) return false;
      if (q) {
        const hay = `${ent.value} ${ent.placeholder} ${ent.category_label}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function renderFilterPills() {
    const counts = new Map();
    for (const ent of state.entities) {
      counts.set(ent.category_label, (counts.get(ent.category_label) || 0) + 1);
    }
    entityFilterPills.innerHTML = "";
    const items = [["ALL", `全部 (${state.entities.length})`]];
    for (const [label, cnt] of counts.entries()) {
      items.push([label, `${label} (${cnt})`]);
    }
    for (const [key, text] of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "filter-pill" + (state.filterCat === key ? " active" : "");
      btn.textContent = text;
      btn.addEventListener("click", () => {
        state.filterCat = key;
        renderFilterPills();
        renderEntityTable();
      });
      entityFilterPills.appendChild(btn);
    }
  }

  function updateEntityCheckCount(visibleLen) {
    const total = state.entities.length;
    const checked = total - state.uncheckedValues.size;
    if (!total) {
      entityCheckCount.textContent = "";
      return;
    }
    entityCheckCount.textContent = visibleLen !== total
      ? `已选 ${checked}/${total}（筛选显示 ${visibleLen}）`
      : `已选 ${checked}/${total}`;
  }

  function renderEntityTable() {
    const tbody = document.getElementById("entityTableBody");
    const rows = getFilteredEntities();
    tbody.innerHTML = "";
    updateEntityCheckCount(rows.length);

    if (!state.entities.length) {
      tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:#94a3b8;">未识别到敏感信息</td></tr>';
      return;
    }
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:#94a3b8;">当前筛选条件下无匹配项</td></tr>';
      return;
    }

    for (const ent of rows) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><input type="checkbox" class="entity-check"></td>
        <td></td>
        <td></td>
        <td><span class="ph-chip"></span></td>
        <td></td>
      `;
      const cb = tr.querySelector(".entity-check");
      cb.checked = !state.uncheckedValues.has(ent.value);
      cb.addEventListener("change", () => {
        if (cb.checked) state.uncheckedValues.delete(ent.value);
        else state.uncheckedValues.add(ent.value);
        updateEntityCheckCount(rows.length);
      });
      tr.children[1].textContent = ent.category_label;
      tr.children[2].textContent = ent.value;
      tr.querySelector(".ph-chip").textContent = ent.placeholder;
      tr.children[4].textContent = `${ent.count} 次`;
      tbody.appendChild(tr);
    }
  }

  entitySearch.addEventListener("input", () => {
    state.searchQuery = entitySearch.value;
    renderEntityTable();
  });

  // Analyze (single or batch) via real background progress job
  btnAnalyze.addEventListener("click", async () => {
    if (!state.files.length) return;
    const isBatch = state.files.length > 1;
    btnAnalyze.disabled = true;
    btnRedact.disabled = true;
    resultBanner.classList.add("hidden");
    startJobUi(5, "正在创建扫描任务…");
    setStatus(redactStatus, isBatch ? `正在本地批量扫描 ${state.files.length} 份文件…` : "正在本地扫描识别敏感信息…");

    let outcome = "error";
    try {
      const fd = new FormData();
      state.files.forEach((f) => fd.append("files", f));
      fd.append("options", JSON.stringify(collectOptions(false)));

      const createResp = await fetch("/api/jobs/analyze", { method: "POST", body: fd });
      if (!createResp.ok) {
        const err = await createResp.json().catch(() => ({ detail: createResp.statusText }));
        throw new Error(err.detail || "创建扫描任务失败");
      }
      const { job_id } = await createResp.json();
      state.activeJobId = job_id;

      let job = null;
      while (true) {
        await new Promise((r) => setTimeout(r, 200));
        const stResp = await fetch(`/api/jobs/${job_id}`);
        if (!stResp.ok) throw new Error("无法获取扫描进度");
        job = await stResp.json();
        progressBar.style.width = `${job.progress}%`;
        progressText.textContent = `${job.progress}% · ${job.stage || ""}`;
        if (job.status === "done") break;
        if (job.status === "cancelled") {
          outcome = "cancelled";
          setStatus(redactStatus, "扫描已取消。");
          progressText.textContent = "已取消扫描";
          return;
        }
        if (job.status === "error") throw new Error(job.error || "扫描失败");
      }

      const resResp = await fetch(`/api/jobs/${job_id}/result`);
      if (!resResp.ok) {
        const err = await resResp.json().catch(() => ({ detail: resResp.statusText }));
        throw new Error(err.detail || "获取扫描结果失败");
      }
      const data = await resResp.json();
      state.entities = data.entities || [];
      state.uncheckedValues = new Set();
      state.filterCat = "ALL";
      state.searchQuery = "";
      entitySearch.value = "";

      const skipped = (job && Array.isArray(job.skipped_files)) ? job.skipped_files : [];
      const prefix = isBatch ? `已统一编号 ${data.file_count} 份文件，` : "";
      const skipNote = skipped.length
        ? `（跳过异常文件 ${skipped.length} 份：${skipped.map((s) => `${s.filename}`).join("、")}）`
        : "";
      const summary = `${prefix}共命中 ${data.total_hits} 处敏感信息（去重 ${data.unique_count} 项）` +
        (data.ocr_pages ? `，其中 OCR 识别 ${data.ocr_pages} 页` : "") +
        `${skipNote}。可筛选或取消勾选误判项后点击“一键脱敏并导出 ZIP”。`;
      document.getElementById("previewSummary").textContent = summary;

      renderFilterPills();
      renderEntityTable();

      const snippetWrap = document.getElementById("snippetWrap");
      if (data.preview_snippet) {
        document.getElementById("previewSnippet").textContent = data.preview_snippet;
        snippetWrap.classList.remove("hidden");
      } else {
        snippetWrap.classList.add("hidden");
      }

      document.getElementById("previewCard").classList.remove("hidden");
      outcome = "done";
      setStatus(
        redactStatus,
        skipped.length ? `扫描完成：${data.total_hits} 处命中（跳过 ${skipped.length} 份异常文件）` : `扫描完成：${data.total_hits} 处命中`,
        "ok",
      );
    } catch (err) {
      setStatus(redactStatus, `扫描出错：${err.message}`, "err");
      progressText.textContent = "扫描失败";
    } finally {
      stopJobUi(outcome);
    }
  });

  document.getElementById("btnCheckAll").addEventListener("click", () => {
    for (const ent of getFilteredEntities()) {
      state.uncheckedValues.delete(ent.value);
    }
    renderEntityTable();
  });
  document.getElementById("btnUncheckAll").addEventListener("click", () => {
    for (const ent of getFilteredEntities()) {
      state.uncheckedValues.add(ent.value);
    }
    renderEntityTable();
  });

  // Redact & Export ZIP
  btnRedact.addEventListener("click", async () => {
    if (!state.files.length) return;
    btnAnalyze.disabled = true;
    btnRedact.disabled = true;
    resultBanner.classList.add("hidden");
    btnRedownload.classList.add("hidden");
    startJobUi(4, "正在准备本地任务…");
    setStatus(redactStatus, `正在处理 ${state.files.length} 份文件…`);

    let outcome = "error";
    try {
      const fd = new FormData();
      state.files.forEach((f) => fd.append("files", f));
      const opts = collectOptions(true);
      fd.append("options", JSON.stringify(opts));

      const createResp = await fetch("/api/jobs/redact", { method: "POST", body: fd });
      if (!createResp.ok) {
        const err = await createResp.json().catch(() => ({ detail: createResp.statusText }));
        throw new Error(err.detail || "创建任务失败");
      }
      const { job_id } = await createResp.json();
      state.activeJobId = job_id;

      let job = null;
      while (true) {
        await new Promise((r) => setTimeout(r, 250));
        const stResp = await fetch(`/api/jobs/${job_id}`);
        if (!stResp.ok) throw new Error("无法获取任务进度");
        job = await stResp.json();
        progressBar.style.width = `${job.progress}%`;
        progressText.textContent = `${job.progress}% · ${job.stage || ""}`;
        if (job.status === "done") break;
        if (job.status === "cancelled") {
          outcome = "cancelled";
          setStatus(redactStatus, "脱敏任务已取消，未导出文件。");
          progressText.textContent = "已取消任务";
          return;
        }
        if (job.status === "error") throw new Error(job.error || "脱敏处理失败");
      }

      const dlResp = await fetch(`/api/jobs/${job_id}/download`);
      if (!dlResp.ok) throw new Error("下载交付包失败");
      const blob = await dlResp.blob();
      const cd = dlResp.headers.get("Content-Disposition");
      const hits = dlResp.headers.get("X-Total-Hits") || String(job.total_hits || 0);
      const scanOk = dlResp.headers.get("X-Leak-Scan-Passed") !== "false";
      const outName = parseFilenameFromHeader(cd, "脱敏交付包.zip");
      state.lastDownload = { blob, filename: outName };
      triggerDownload(blob, outName);

      const skipped = (job && Array.isArray(job.skipped_files)) ? job.skipped_files : [];
      const okCount = job ? (job.completed_files || state.files.length) : state.files.length;
      const extras = ["脱敏文件"];
      if (opts.generate_report) extras.push("合规脱敏报告（不含明文）");
      if (opts.reversible) extras.push("mapping.json（用于后续还原）");

      const hasWarn = !scanOk || skipped.length > 0;
      resultBanner.className = "result-banner" + (hasWarn ? " warn" : "");
      resultBanner.querySelector(".result-icon").textContent = hasWarn ? "⚠️" : "✅";
      resultTitle.textContent = `已生成交付包：${outName}（成功 ${okCount} 份` +
        (skipped.length ? ` / 跳过 ${skipped.length} 份` : "") +
        ` · 共替换 ${hits} 处 · 二次复扫${scanOk ? "通过" : "建议人工复核"}）`;
      let desc = `请在弹出窗口中选择保存位置（也可点击右侧“再次下载”）。包内含：${extras.join("、")}。原始文件未被修改。`;
      if (skipped.length) {
        desc += ` 已跳过：${skipped.map((s) => `${s.filename}（${s.reason}）`).join("；")}`;
      }
      resultDesc.textContent = desc;
      btnRedownload.classList.remove("hidden");
      outcome = "done";
      setStatus(redactStatus, "");
    } catch (err) {
      setStatus(redactStatus, `脱敏出错：${err.message}`, "err");
      progressText.textContent = "处理失败";
    } finally {
      stopJobUi(outcome);
    }
  });

  // Strategy radio toggles reversible checkbox automatically
  document.querySelectorAll('input[name="strategy"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      const optRev = document.getElementById("optReversible");
      if (radio.value === "delivery_mask" && radio.checked) {
        optRev.checked = false;
        optRev.disabled = true;
      } else if (radio.value === "placeholder" && radio.checked) {
        optRev.disabled = false;
        optRev.checked = true;
      }
      savePrefs();
    });
  });

  // Restore Tab (unified drag-and-drop boxes)
  const mappingDrop = document.getElementById("mappingDrop");
  const mappingDropText = document.getElementById("mappingDropText");
  const mappingInput = document.getElementById("mappingInput");
  const mappingStatus = document.getElementById("mappingStatus");

  async function loadMappingFile(f) {
    if (!f) return;
    try {
      const text = await f.text();
      const parsed = JSON.parse(text);
      if (!Array.isArray(parsed.entries)) throw new Error("缺少 entries 字段");
      state.mappingData = parsed;
      state.mappingFile = f;
      mappingDropText.textContent = `${f.name}（${formatBytes(f.size)}）`;
      mappingStatus.textContent = `已载入 ${parsed.entries.length} 条映射（来源：${parsed.source_filename || f.name}）`;
      mappingStatus.style.color = "#047857";
    } catch (err) {
      state.mappingData = null;
      state.mappingFile = null;
      mappingDropText.textContent = "拖拽 mapping.json 到这里，或点击选择";
      mappingStatus.textContent = `映射表无效：${err.message}`;
      mappingStatus.style.color = "#b91c1c";
    }
  }

  mappingDrop.addEventListener("click", () => mappingInput.click());
  mappingDrop.addEventListener("dragover", (e) => { e.preventDefault(); e.stopPropagation(); mappingDrop.classList.add("dragover"); });
  mappingDrop.addEventListener("dragleave", () => mappingDrop.classList.remove("dragover"));
  mappingDrop.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    mappingDrop.classList.remove("dragover");
    const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) loadMappingFile(f);
  });
  mappingInput.addEventListener("change", () => {
    loadMappingFile(mappingInput.files[0]);
    mappingInput.value = "";
  });

  const restoreFileDrop = document.getElementById("restoreFileDrop");
  const restoreFileText = document.getElementById("restoreFileText");
  const restoreFileInput = document.getElementById("restoreFileInput");

  function setRestoreTargetFile(f) {
    if (!f) return;
    state.restoreTargetFile = f;
    restoreFileText.textContent = `${f.name}（${formatBytes(f.size)}）`;
  }

  restoreFileDrop.addEventListener("click", () => restoreFileInput.click());
  restoreFileDrop.addEventListener("dragover", (e) => { e.preventDefault(); e.stopPropagation(); restoreFileDrop.classList.add("dragover"); });
  restoreFileDrop.addEventListener("dragleave", () => restoreFileDrop.classList.remove("dragover"));
  restoreFileDrop.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    restoreFileDrop.classList.remove("dragover");
    const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) setRestoreTargetFile(f);
  });
  restoreFileInput.addEventListener("change", () => {
    setRestoreTargetFile(restoreFileInput.files[0]);
    restoreFileInput.value = "";
  });

  document.getElementById("btnRestoreText").addEventListener("click", async () => {
    const status = document.getElementById("restoreTextStatus");
    if (!state.mappingData) {
      setStatus(status, "请先载入 mapping.json", "err");
      return;
    }
    const text = document.getElementById("restoreTextInput").value;
    if (!text) {
      setStatus(status, "请先粘贴待还原文本", "err");
      return;
    }
    try {
      const resp = await fetch("/api/restore/text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, mapping: state.mappingData }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(err.detail || "还原失败");
      }
      const data = await resp.json();
      document.getElementById("restoreTextOutput").value = data.restored_text;
      setStatus(status, `还原完成，共替换 ${data.replacements_count} 处`, "ok");
    } catch (err) {
      setStatus(status, `还原出错：${err.message}`, "err");
    }
  });

  document.getElementById("btnCopyRestored").addEventListener("click", async () => {
    const out = document.getElementById("restoreTextOutput").value;
    const status = document.getElementById("restoreTextStatus");
    if (!out) return;
    try {
      await navigator.clipboard.writeText(out);
      setStatus(status, "已复制到剪贴板", "ok");
    } catch (_) {
      setStatus(status, "复制失败，请手动全选复制", "err");
    }
  });

  document.getElementById("btnRestoreFile").addEventListener("click", async () => {
    const status = document.getElementById("restoreFileStatus");
    const file = state.restoreTargetFile || restoreFileInput.files[0];
    if (!state.mappingFile) {
      setStatus(status, "请先载入 mapping.json", "err");
      return;
    }
    if (!file) {
      setStatus(status, "请选择待还原文件", "err");
      return;
    }
    setStatus(status, "正在还原文件…");
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mapping_file", state.mappingFile);
      const resp = await fetch("/api/restore/file", { method: "POST", body: fd });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(err.detail || "还原失败");
      }
      const blob = await resp.blob();
      const outName = parseFilenameFromHeader(resp.headers.get("Content-Disposition"), "已还原文件");
      const count = resp.headers.get("X-Replacements-Count") || "0";
      triggerDownload(blob, outName);
      setStatus(status, `已生成还原文件：${outName}（替换 ${count} 处，请在弹出窗口中选择保存位置）`, "ok");
    } catch (err) {
      setStatus(status, `还原出错：${err.message}`, "err");
    }
  });
})();
