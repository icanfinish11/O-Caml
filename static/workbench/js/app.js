(() => {
  "use strict";

  const qs = (selector, root = document) => root.querySelector(selector);
  const qsa = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  // Auto-detect URLs in the command textarea without altering the text.
  const commandInput = qs("#id_input_text");
  const urlCounter = qs("#url-counter");
  const urlPattern = /https?:\/\/[^\s<>"'，。；：！？）】》]+/g;
  const updateUrls = () => {
    if (!commandInput || !urlCounter) return;
    const matches = commandInput.value.match(urlPattern) || [];
    urlCounter.textContent = matches.length
      ? `已检测到 ${matches.length} 个链接，将优先读取公开内容`
      : "未检测到链接，将按证据不足规则处理";
  };
  if (commandInput) {
    commandInput.addEventListener("input", updateUrls);
    updateUrls();
  }

  const calibrationForm = qs("#calibration-form");
  if (calibrationForm) {
    calibrationForm.addEventListener("submit", () => {
      const submit = calibrationForm.querySelector("button[type=submit]");
      if (!submit) return;
      submit.disabled = true;
      submit.textContent = "正在建立取证任务…";
    });
  }

  // Copy share links or other explicit text values.
  qsa("[data-copy-text]").forEach((button) => {
    button.addEventListener("click", async () => {
      const text = button.getAttribute("data-copy-text") || "";
      const original = button.textContent;
      try {
        await navigator.clipboard.writeText(text);
        button.textContent = "已复制";
      } catch (_) {
        button.textContent = "复制失败";
      }
      window.setTimeout(() => { button.textContent = original; }, 1600);
    });
  });

  // Research broadcast polling.
  const researchApp = qs("#research-app");
  if (researchApp) {
    const statusUrl = researchApp.dataset.statusUrl;
    const stream = qs("#event-stream");
    const empty = qs("#empty-stream");
    const stage = qs("#live-stage");
    const status = qs("#live-status");
    const evidence = qs("#live-evidence");
    const progress = qs("#live-progress");
    const progressBar = qs("#live-progress-bar");
    const lastUpdated = qs("#last-updated");
    const stageItems = qsa("#stage-list li");
    let lastSequence = Number(researchApp.dataset.initialSeq || 0);

    const setStages = (current) => {
      const order = ["researching", "verifying", "drafting", "completed"];
      const currentIndex = order.indexOf(current);
      stageItems.forEach((item) => {
        const index = order.indexOf(item.dataset.stage);
        item.classList.toggle("is-done", currentIndex > index || current === "completed");
        item.classList.toggle("is-current", currentIndex === index && current !== "completed");
      });
    };

    const addEvent = (event) => {
      if (!stream || Number(event.sequence) <= lastSequence) return;
      if (empty) empty.remove();
      const article = document.createElement("article");
      article.className = `event-item event-${event.type}`;
      article.dataset.seq = event.sequence;
      const marker = document.createElement("div");
      marker.className = "event-marker";
      marker.innerHTML = "<i></i>";
      const body = document.createElement("div");
      body.className = "event-body";
      const meta = document.createElement("div");
      meta.className = "event-meta";
      const type = document.createElement("span");
      type.textContent = ({ plan: "计划", source: "来源", evidence: "证据", conflict: "冲突", warning: "缺证", verdict: "判决", system: "系统" })[event.type] || event.type;
      const time = document.createElement("time");
      time.textContent = event.time;
      meta.append(type, time);
      const heading = document.createElement("h3");
      heading.textContent = event.title;
      body.append(meta, heading);
      if (event.detail) {
        const detail = document.createElement("p");
        detail.textContent = event.detail;
        body.append(detail);
      }
      article.append(marker, body);
      stream.append(article);
      lastSequence = Number(event.sequence);
      article.scrollIntoView({ block: "nearest" });
    };

    const poll = async () => {
      try {
        const response = await fetch(`${statusUrl}?after=${lastSequence}`, { headers: { "Accept": "application/json" } });
        if (!response.ok) throw new Error("status request failed");
        const data = await response.json();
        if (stage) stage.textContent = data.stage || "";
        if (status) status.textContent = data.status_label || "";
        if (evidence) evidence.textContent = String(data.evidence_count ?? 0);
        if (progress) progress.textContent = String(data.progress ?? 0);
        if (progressBar) progressBar.style.width = `${data.progress ?? 0}%`;
        if (lastUpdated) lastUpdated.textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
        setStages(data.status);
        (data.events || []).forEach(addEvent);
        if (data.next_url) {
          window.location.assign(data.next_url);
          return;
        }
        if (["failed", "cancelled"].includes(data.status)) {
          if (lastUpdated) lastUpdated.textContent = data.status === "failed" ? "研究中断" : "已取消";
          return;
        }
        window.setTimeout(poll, 1800);
      } catch (_) {
        if (lastUpdated) lastUpdated.textContent = "等待重连";
        window.setTimeout(poll, 3500);
      }
    };
    setStages(researchApp.dataset.initialStatus || "queued");
    window.setTimeout(poll, 900);
  }
})();
