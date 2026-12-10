"use strict";
const $ = (id) => document.getElementById(id);
const labels = {processing: "Обрабатывается", done: "Готово", error: "Ошибка"};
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
  const response = await fetch(url, {...options, signal: AbortSignal.timeout(30000)});
  let data;
  try { data = await response.json(); } catch { throw new Error("Сервер вернул непонятный ответ. Попробуйте позже"); }
  if (!response.ok) throw new Error(data.error?.message || "Не удалось выполнить запрос");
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
  if (!job.result) { container.append(node("p", "Обрабатывается. Результат появится здесь автоматически.")); return; }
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
    processing = jobs.some((job) => job.status === "processing");
    $("choose").disabled = busy || processing;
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
      state.textContent = labels[job.status];
      state.className = `status ${job.status}`;
      if (row.open) await fillDetails(job.id, row.querySelector(".result"));
    }
    document.querySelectorAll(".result button").forEach((button) => { button.disabled = busy || processing; });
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
  if (file.size > 500 * 1024 * 1024) { notice("Файл больше 500 МБ. Загрузите запись меньшего размера"); return; }
  busy = true;
  $("choose").disabled = true;
  notice();
  $("upload-status").textContent = "Обрабатывается: получаем файл…";
  // Keep the reservation key after a network error, so a retry discovers the existing task.
  const fingerprint = `${file.name}:${file.size}:${file.lastModified}`;
  const key = retryUpload?.fingerprint === fingerprint ? retryUpload.key : crypto.randomUUID();
  retryUpload = {fingerprint, key};
  try {
    const job = await api("/api/jobs", {
      method: "POST", headers: {"Content-Type": "application/json", "Idempotency-Key": key},
      body: JSON.stringify({filename: file.name}),
    });
    if (job.stage === "awaiting_upload") {
      const response = await fetch(`/api/jobs/${job.id}/file`, {
        method: "PUT", headers: {"Content-Type": "application/octet-stream"}, body: file,
        signal: AbortSignal.timeout(610000),
      });
      const data = await response.json();
      if (!response.ok) {
        retryUpload = null;
        throw new Error(data.error?.message || "Не удалось загрузить файл");
      }
    }
    retryUpload = null;
    $("upload-status").textContent = job.status === "error" ? "Ошибка. Выберите файл заново." : "Файл принят. Статус — в истории встреч.";
    await refresh();
  } catch (error) {
    notice(error.message || "Загрузка прервана. Выберите файл заново");
    $("upload-status").textContent = "Ошибка загрузки";
    await refresh();
  } finally {
    busy = false;
    $("choose").disabled = processing;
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
api("/api/config").then((config) => { if (!config.api_ready) notice("Не задан OPENAI_API_KEY. Заполните .env и перезапустите сервер."); }).catch(() => {});
refresh();
