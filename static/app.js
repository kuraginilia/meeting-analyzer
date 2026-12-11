"use strict";
const $ = (id) => document.getElementById(id);
const labels = {processing: "Обрабатывается", done: "Готово", error: "Ошибка"};
const stages = {awaiting_upload: "Получение файла", receiving: "Получение файла", queued: "Получение файла", validating: "Получение файла", extract_audio: "Получение файла", extracting_audio: "Получение файла", transcribing: "Распознавание речи", analyzing: "AI-анализ", done: "Готово", error: "Ошибка"};
let config = {hosted: false, max_upload_bytes: 500 * 1024 * 1024};
const running = new Set();
const blocks = [
  ["summary", "Краткое содержание", "Содержательное обсуждение не прозвучало"],
  ["decisions", "Решения", "Решения не прозвучали"],
  ["tasks", "Задачи", "Задачи не прозвучали"],
  ["open_questions", "Открытые вопросы", "Открытые вопросы не прозвучали"],
];
let busy = false;
let processing = false;
let timer;
let fetching = false;
let retryUpload = null;
const records = new Map();
const rendered = new Map();

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function notice(message = "") {
  $("notice").hidden = !message;
  $("notice").textContent = message;
}
async function api(url, options = {}) {
  const response = await fetch(url, {...options, signal: options.signal || AbortSignal.timeout(30000)});
  let data;
  try { data = await response.json(); } catch { throw new Error("Сервер вернул непонятный ответ. Попробуйте позже"); }
  if (!response.ok) {
    if (response.status === 401) showLogin(true);
    throw new Error(data.error?.message || "Не удалось выполнить запрос");
  }
  return data;
}
function displayResult(container, job) {
  container.replaceChildren();
  if (job.status === "error") {
    container.append(node("p", job.error_message || "Не удалось обработать запись"));
    const retry = node("button", "Загрузить файл заново", "secondary");
    retry.type = "button";
    retry.disabled = busy;
    retry.addEventListener("click", () => $("choose").click());
    container.append(retry);
    return;
  }
  if (!job.result) {
    container.append(node("p", stages[job.stage] || labels[job.status]));
    if (job.stage === "awaiting_upload" && !busy) {
      container.append(node("p", "Если загрузка прервалась, отмените её и выберите файл заново."));
      const cancel = node("button", "Отменить загрузку", "secondary");
      cancel.addEventListener("click", async () => {
        try {
          await api(`/api/jobs/${job.id}/cancel-upload`, {method: "POST"});
          await refresh();
        } catch (error) { notice(error.message); }
      });
      container.append(cancel);
    }
    if (job.can_run && !running.has(job.id)) {
      const resume = node("button", "Продолжить", "secondary");
      resume.addEventListener("click", () => runJob(job));
      container.append(resume);
    }
    return;
  }
  for (const [key, title, empty] of blocks) {
    container.append(node("h3", title));
    const items = job.result.notes[key];
    if (!items.length) { container.append(node("p", empty, "muted")); continue; }
    const list = node("ul");
    for (const item of items) {
      const li = node("li");
      li.append(node("p", item.text));
      if (key === "tasks") {
        li.append(node("p", `Исполнитель: ${item.assignee || "Не указан"}. Срок: ${item.deadline || "Не указан"}.`, "task-meta"));
      }
      const quote = node("details", undefined, "evidence");
      quote.append(node("summary", "Фрагмент расшифровки"), node("blockquote", item.evidence));
      li.append(quote);
      list.append(li);
    }
    container.append(list);
  }
  const transcript = node("details", undefined, "transcript-toggle");
  transcript.append(node("summary", "Полная расшифровка"), node("p", job.result.transcript));
  container.append(transcript);
}
async function fillDetails(id, content) {
  const current = records.get(id);
  const version = current.updated_at + current.status;
  if (rendered.get(id) === version) return;
  try {
    const detail = await api(`/api/jobs/${id}`);
    displayResult(content, detail);
    rendered.set(id, version);
  } catch (error) {
    content.replaceChildren(node("p", error.message));
    const retry = node("button", "Повторить запрос", "secondary");
    retry.addEventListener("click", () => fillDetails(id, content));
    content.append(retry);
  }
}
async function refresh() {
  if (fetching) return;
  fetching = true;
  clearTimeout(timer);
  let jobs;
  try {
    jobs = await api("/api/jobs");
    const present = new Set(jobs.map(job => `meeting-${job.id}`));
    [...$("meetings").children].forEach(row => { if (!present.has(row.id)) row.remove(); });
    processing = jobs.some((job) => job.status === "processing");
    $("choose").disabled = busy || processing;
    $("cloud-add").disabled = busy || processing;
    if (processing && !busy) $("upload-status").textContent = "Обрабатывается. Дождитесь завершения встречи.";
    else if (!busy) $("upload-status").textContent = "Можно загрузить следующую встречу.";
    $("history-status").textContent = jobs.length ? "" : "Здесь появятся обработанные встречи. Начните с загрузки видео.";
    $("history-status").hidden = jobs.length > 0;
    for (const job of jobs) {
      records.set(job.id, job);
      let row = document.getElementById(`meeting-${job.id}`);
      if (!row) {
        row = node("details", undefined, "meeting");
        row.id = `meeting-${job.id}`;
        const head = node("summary");
        const title = node("span", undefined, "meeting-title");
        title.append(node("span", job.filename, "filename"));
        title.append(node("span", job.source === "dropbox" ? "Из облака" : "Загружено вручную", "meeting-source"));
        title.append(node("span", job.title, "meeting-name"));
        title.append(node("span", job.resume, "meeting-resume"));
        const time = node("time", new Date(job.created_at).toLocaleString("ru-RU"));
        time.dateTime = job.created_at;
        title.append(time);
        head.append(title, node("span", labels[job.status], "status"));
        const content = node("div", undefined, "result");
        row.append(head, content);
        row.addEventListener("toggle", () => { if (row.open) fillDetails(job.id, content); });
        $("meetings").append(row);
      }
      const state = row.querySelector(".status");
      row.querySelector(".meeting-name").textContent = job.title;
      row.querySelector(".meeting-resume").textContent = job.resume;
      state.textContent = stages[job.stage] || labels[job.status];
      state.className = `status ${job.status}`;
      if (row.open) await fillDetails(job.id, row.querySelector(".result"));
    }
    // Keep chronological order without replacing open disclosures on every poll.
    jobs.forEach((job, index) => {
      const row = document.getElementById(`meeting-${job.id}`);
      if ($("meetings").children[index] !== row) $("meetings").insertBefore(row, $("meetings").children[index] || null);
    });
  } catch (error) {
    $("history-status").hidden = false;
    $("history-status").textContent = "Не удалось загрузить историю. " + error.message;
  } finally {
    fetching = false;
    timer = setTimeout(refresh, jobs?.some((job) => job.status === "processing") ? 2000 : 15000);
  }
}
async function upload(file) {
  if (busy || processing || !file) return;
  if (!file.size) { notice("Файл пуст. Выберите другую запись"); return; }
  if (file.size > config.max_upload_bytes) { notice(`Файл больше ${config.max_upload_bytes / 1024**2} МБ. Загрузите запись меньшего размера`); return; }
  busy = true;
  $("choose").disabled = true;
  notice();
  $("upload-status").textContent = "Обрабатывается: получаем файл…";
  // Keep the reservation key after a network error, so a retry discovers the existing task.
  const fingerprint = `${file.name}:${file.size}:${file.lastModified}`;
  const key = retryUpload?.fingerprint === fingerprint ? retryUpload.key : crypto.randomUUID();
  retryUpload = {fingerprint, key};
  try {
    let job = await api("/api/jobs", {
      method: "POST", headers: {"Content-Type": "application/json", "Idempotency-Key": key},
      body: JSON.stringify({filename: file.name}),
    });
    if (job.stage === "awaiting_upload") {
      if (config.hosted) {
        const {uploadMeeting} = await import("/static/blob-sdk.js");
        await uploadMeeting(job.upload_path, file, job.id);
        job = await api(`/api/jobs/${job.id}/blob`, {method: "POST"});
      } else {
      const response = await fetch(`/api/jobs/${job.id}/file`, {
        method: "PUT", headers: {"Content-Type": "application/octet-stream"}, body: file,
        signal: AbortSignal.timeout(610000),
      });
      const data = await response.json();
      if (!response.ok) {
        retryUpload = null;
        throw new Error(data.error?.message || "Не удалось загрузить файл");
      }
      job = data;
      }
    }
    retryUpload = null;
    $("upload-status").textContent = job.status === "error" ? "Ошибка. Выберите файл заново." : "Файл принят. Статус — в истории встреч.";
    await refresh();
    if (job.reused || job.status === "done") offerExisting(job);
    else if (job.can_run) await runJob(job);
  } catch (error) {
    notice(error.message || "Загрузка прервана. Выберите файл заново");
    $("upload-status").textContent = "Ошибка загрузки";
    await refresh();
  } finally {
    busy = false;
    $("choose").disabled = processing;
    $("cloud-add").disabled = processing;
    $("file").value = "";
  }
}
$("choose").addEventListener("click", () => { if (!busy) $("file").click(); });
$("file").addEventListener("change", () => upload($("file").files[0]));
$("refresh").addEventListener("click", refresh);
$("drop-zone").addEventListener("dragover", (event) => { event.preventDefault(); if (!busy) $("drop-zone").classList.add("dragging"); });
$("drop-zone").addEventListener("dragleave", () => $("drop-zone").classList.remove("dragging"));
$("drop-zone").addEventListener("drop", (event) => {
  event.preventDefault(); $("drop-zone").classList.remove("dragging");
  if (event.dataTransfer.files.length !== 1) { notice("Выберите один видеофайл"); return; }
  upload(event.dataTransfer.files[0]);
});
function showLogin(show) {
  $("login-panel").hidden = !show;
  $("workspace").hidden = show;
  if (show) clearTimeout(timer);
}
function offerExisting(job) {
  notice(job.status === "done" ? "Эта запись уже обработана" : "Эта запись уже добавлена");
  const open = node("button", job.status === "done" ? "Открыть результат" : "Открыть встречу", "secondary");
  open.addEventListener("click", async () => {
    await refresh();
    const row = document.getElementById(`meeting-${job.id}`);
    if (row) { row.open = true; row.scrollIntoView({block: "start"}); }
  });
  $("notice").append(open);
}
async function runJob(job) {
  if (running.has(job.id)) return;
  running.add(job.id);
  try {
    const result = await api(`/api/jobs/${job.id}/run`, {method: "POST", signal: AbortSignal.timeout(290000)});
    if (result.reused || result.id !== job.id) offerExisting(result);
    else if (result.status === "error") notice(result.error_message);
  } catch (error) {
    notice(error.message + ". Проверьте состояние в истории; анализ повторно не запускался.");
  } finally {
    running.delete(job.id);
    rendered.delete(job.id);
    await refresh();
  }
}
$("cloud-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (busy || processing) return;
  busy = true;
  $("cloud-add").disabled = true;
  $("choose").disabled = true;
  notice("Получение файла");
  try {
    const job = await api("/api/cloud", {
      method: "POST", headers: {"Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID()},
      body: JSON.stringify({url: $("cloud-url").value, recheck: $("cloud-recheck").checked}),
    });
    await refresh();
    if (job.reused) offerExisting(job);
    else if (job.can_run) await runJob(job);
  } catch (error) { notice(error.message); }
  finally { busy = false; $("cloud-add").disabled = processing; $("choose").disabled = processing; }
});
$("login-form").addEventListener("submit", async event => {
  event.preventDefault();
  try {
    await api("/api/login", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({code: $("access-code").value})});
    $("access-code").value = "";
    $("login-status").textContent = "";
    showLogin(false);
    await refresh();
  } catch (error) { $("login-status").textContent = error.message; }
});
$("logout").addEventListener("click", async () => { await api("/api/logout", {method: "POST"}); records.clear(); rendered.clear(); $("meetings").replaceChildren(); showLogin(true); });
async function boot() {
  try {
    config = await api("/api/config");
    showLogin(!config.authenticated);
    $("logout").hidden = !config.hosted;
    $("file-limits").textContent = `MP4 или WebM, до ${config.max_upload_bytes / 1024**2} МБ и 10 минут. Рекомендуем от 2 до 5 минут.`;
    if (!config.api_ready) notice("Не задан OPENAI_API_KEY. Заполните .env и перезапустите сервер.");
    if (config.authenticated) await refresh();
  } catch (error) { showLogin(false); notice(error.message); }
}
boot();
