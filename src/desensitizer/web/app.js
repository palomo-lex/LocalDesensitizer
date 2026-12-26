(() => {
  const state = {
    files: [],
    entities: [],
    mappingData: null,
    mappingFile: null,
    preset: "general",
  };

  // Preset switching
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
  const presetHint = document.getElementById("presetHint");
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
      if (mode === "ipo_prospectus") {
        optAliases.checked = true;
        optWhitelist.checked = true;
        presetHint.textContent = "已启用：中英双语主体/人名、释义简称联动、港澳/护照、案号、证照号、批注/脚注/文本框、监管白名单";
      } else if (mode === "legal_instrument") {
        optAliases.checked = true;
        optWhitelist.checked = true;
        presetHint.textContent = "已启用：诉讼/仲裁/公证案号、原被告/代理人/审判员/仲裁员、律师执业证、车牌号、法院/仲裁委白名单";
      } else {
        optAliases.checked = false;
        optWhitelist.checked = true;
        presetHint.textContent = "标准脱敏规则 · 零配置即用";
      }
    });
  });

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  const PREFS_KEY = "local_desensitizer_prefs_v1";
  const SUPPORTED_EXTS = new Set([
    ".docx", ".xlsx", ".pptx", ".pdf", ".txt", ".md",
    ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff",
  ]);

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

  // Dropzone & folder selection
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("fileInput");
  const folderInput = document.getElementById("folderInput");
  const btnPickFolder = document.getElementById("btnPickFolder");
  const selectedFile = document.getElementById("selectedFile");
  const btnAnalyze = document.getElementById("btnAnalyze");
  const btnRedact = document.getElementById("btnRedact");
  const redactStatus = document.getElementById("redactStatus");
  const progressWrap = document.getElementById("progressWrap");
  const progressBar = document.getElementById("progressBar");
  const progressText = document.getElementById("progressText");

  function setStatus(el, msg, kind = "") {
    el.textContent = msg;
    el.className = "status-msg" + (kind ? ` ${kind}` : "");
  }

  function formatBytes(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function selectFiles(fileList) {
    const arr = Array.from(fileList || []).filter(Boolean);
    if (!arr.length) return;
    state.files = arr;
    state.entities = [];
    const totalBytes = arr.reduce((sum, f) => sum + f.size, 0);
    if (arr.length === 1) {
      selectedFile.textContent = `已选择：${arr[0].name}（${formatBytes(arr[0].size)}）`;
    } else {
      const preview = arr.slice(0, 3).map((f) => f.name).join("、") + (arr.length > 3 ? ` 等 ${arr.length} 份` : "");
      selectedFile.textContent = `已批量选择 ${arr.length} 份文件（共 ${formatBytes(totalBytes)}）：${preview}`;
    }
    selectedFile.classList.remove("hidden");
    btnAnalyze.disabled = false;
    btnRedact.disabled = false;
    document.getElementById("previewCard").classList.add("hidden");
    setStatus(redactStatus, "");
  }

  function filterSupportedFiles(fileList) {
    return Array.from(fileList || []).filter((f) => {
      if (!f || !f.name) return false;
      if (f.name.startsWith("~$")) return false;
      const dot = f.name.lastIndexOf(".");
      const ext = dot >= 0 ? f.name.slice(dot).toLowerCase() : "";
      return SUPPORTED_EXTS.has(ext);
    });
  }

  dropzone.addEventListener("click", (e) => {
    if (e.target.closest("#btnPickFolder")) return;
    fileInput.click();
  });
  btnPickFolder.addEventListener("click", (e) => {
    e.stopPropagation();
    folderInput.click();
  });
  fileInput.addEventListener("change", () => selectFiles(fileInput.files));
  folderInput.addEventListener("change", () => {
    const valid = filterSupportedFiles(folderInput.files);
    if (!valid.length) {
      setStatus(redactStatus, "所选文件夹内未找到支持的文件格式。", "err");
      return;
    }
    selectFiles(valid);
  });
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    if (e.dataTransfer.files.length) selectFiles(filterSupportedFiles(e.dataTransfer.files));
  });

  // Save prefs on any option change
  document.querySelectorAll('input[name="cat"], input[name="strategy"], #optAliases, #optWhitelist, #optStripMeta, #optReversible, #optReport, #optOcr, #optRedStamps').forEach((el) => {
    el.addEventListener("change", savePrefs);
  });
  document.getElementById("customTerms").addEventListener("input", savePrefs);
  document.querySelectorAll(".preset-pill").forEach((pill) => {
    pill.addEventListener("click", () => setTimeout(savePrefs, 0));
  });
  document.getElementById("btnResetPrefs").addEventListener("click", () => {
    try { localStorage.removeItem(PREFS_KEY); } catch (_) {}
    location.reload();
  });
  loadPrefs();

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
      document.querySelectorAll(".entity-check").forEach((cb) => {
        if (!cb.checked) excludedValues.push(cb.dataset.value);
      });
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

  function triggerDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // Analyze (single or batch)
  btnAnalyze.addEventListener("click", async () => {
    if (!state.files.length) return;
    const isBatch = state.files.length > 1;
    btnAnalyze.disabled = true;
    btnRedact.disabled = true;
    setStatus(redactStatus, isBatch ? `正在本地批量扫描 ${state.files.length} 份文件…` : "正在本地扫描识别敏感信息…");

    try {
      const fd = new FormData();
      if (isBatch) {
        state.files.forEach((f) => fd.append("files", f));
      } else {
        fd.append("file", state.files[0]);
      }
      fd.append("options", JSON.stringify(collectOptions(false)));

      const resp = await fetch(isBatch ? "/api/analyze/batch" : "/api/analyze", { method: "POST", body: fd });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(err.detail || "扫描失败");
      }
      const data = await resp.json();
      state.entities = data.entities || [];

      const prefix = isBatch ? `已统一编号 ${data.file_count} 份文件，` : "";
      const summary = `${prefix}共命中 ${data.total_hits} 处敏感信息（去重 ${data.unique_count} 项）` +
        (data.ocr_pages ? `，其中 OCR 识别 ${data.ocr_pages} 页` : "") +
        "。可取消勾选误判项后点击“一键脱敏并导出 ZIP”。";
      document.getElementById("previewSummary").textContent = summary;

      const tbody = document.getElementById("entityTableBody");
      tbody.innerHTML = "";
      if (!state.entities.length) {
        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:#94a3b8;">未识别到敏感信息</td></tr>';
      } else {
        for (const ent of state.entities) {
          const tr = document.createElement("tr");
          tr.innerHTML = `
            <td><input type="checkbox" class="entity-check" data-value="" checked></td>
            <td></td>
            <td></td>
            <td><span class="ph-chip"></span></td>
            <td></td>
          `;
          tr.querySelector(".entity-check").dataset.value = ent.value;
          tr.children[1].textContent = ent.category_label;
          tr.children[2].textContent = ent.value;
          tr.querySelector(".ph-chip").textContent = ent.placeholder;
          tr.children[4].textContent = `${ent.count} 次`;
          tbody.appendChild(tr);
        }
      }

      const snippetWrap = document.getElementById("snippetWrap");
      if (data.preview_snippet) {
        document.getElementById("previewSnippet").textContent = data.preview_snippet;
        snippetWrap.classList.remove("hidden");
      } else {
        snippetWrap.classList.add("hidden");
      }

      document.getElementById("previewCard").classList.remove("hidden");
      setStatus(redactStatus, `扫描完成：${data.total_hits} 处命中`, "ok");
    } catch (err) {
      setStatus(redactStatus, `扫描出错：${err.message}`, "err");
    } finally {
      btnAnalyze.disabled = false;
      btnRedact.disabled = false;
    }
  });

  document.getElementById("btnCheckAll").addEventListener("click", () => {
    document.querySelectorAll(".entity-check").forEach((cb) => { cb.checked = true; });
  });
  document.getElementById("btnUncheckAll").addEventListener("click", () => {
    document.querySelectorAll(".entity-check").forEach((cb) => { cb.checked = false; });
  });

  // Redact & Export ZIP via background progress job
  btnRedact.addEventListener("click", async () => {
    if (!state.files.length) return;
    btnAnalyze.disabled = true;
    btnRedact.disabled = true;
    progressWrap.classList.remove("hidden");
    progressBar.style.width = "4%";
    progressText.textContent = "4% · 正在上传到本地引擎…";
    setStatus(redactStatus, `正在处理 ${state.files.length} 份文件…`);

    try {
      const fd = new FormData();
      state.files.forEach((f) => fd.append("files", f));
      fd.append("options", JSON.stringify(collectOptions(true)));

      const createResp = await fetch("/api/jobs/redact", { method: "POST", body: fd });
      if (!createResp.ok) {
        const err = await createResp.json().catch(() => ({ detail: createResp.statusText }));
        throw new Error(err.detail || "创建任务失败");
      }
      const { job_id } = await createResp.json();

      let job = null;
      while (true) {
        await new Promise((r) => setTimeout(r, 250));
        const stResp = await fetch(`/api/jobs/${job_id}`);
        if (!stResp.ok) throw new Error("无法获取任务进度");
        job = await stResp.json();
        progressBar.style.width = `${job.progress}%`;
        progressText.textContent = `${job.progress}% · ${job.stage || ""}`;
        if (job.status === "done") break;
        if (job.status === "error") throw new Error(job.error || "脱敏处理失败");
      }

      const dlResp = await fetch(`/api/jobs/${job_id}/download`);
      if (!dlResp.ok) throw new Error("下载交付包失败");
      const blob = await dlResp.blob();
      const cd = dlResp.headers.get("Content-Disposition");
      const hits = dlResp.headers.get("X-Total-Hits") || String(job.total_hits || 0);
      const scanOk = dlResp.headers.get("X-Leak-Scan-Passed") !== "false";
      const outName = parseFilenameFromHeader(cd, "脱敏交付包.zip");
      triggerDownload(blob, outName);
      setStatus(redactStatus, `导出成功：${outName}（共脱敏 ${hits} 处 · 二次复扫${scanOk ? "通过" : "提示需复核"}）`, "ok");
    } catch (err) {
      setStatus(redactStatus, `脱敏出错：${err.message}`, "err");
      progressText.textContent = "处理失败";
    } finally {
      btnAnalyze.disabled = false;
      btnRedact.disabled = false;
      setTimeout(() => progressWrap.classList.add("hidden"), 2500);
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
    });
  });

  // Restore Tab
  const mappingInput = document.getElementById("mappingInput");
  const mappingStatus = document.getElementById("mappingStatus");
  mappingInput.addEventListener("change", async () => {
    const f = mappingInput.files[0];
    if (!f) return;
    try {
      const text = await f.text();
      const parsed = JSON.parse(text);
      if (!Array.isArray(parsed.entries)) throw new Error("缺少 entries 字段");
      state.mappingData = parsed;
      state.mappingFile = f;
      mappingStatus.textContent = `已载入 ${parsed.entries.length} 条映射（来源：${parsed.source_filename || f.name}）`;
      mappingStatus.style.color = "#047857";
    } catch (err) {
      state.mappingData = null;
      state.mappingFile = null;
      mappingStatus.textContent = `映射表无效：${err.message}`;
      mappingStatus.style.color = "#b91c1c";
    }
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
    const file = document.getElementById("restoreFileInput").files[0];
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
      setStatus(status, `导出成功：${outName}（替换 ${count} 处）`, "ok");
    } catch (err) {
      setStatus(status, `还原出错：${err.message}`, "err");
    }
  });
})();
