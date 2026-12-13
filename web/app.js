"use strict";

const byId = id => document.getElementById(id);
const statusLabels = {
  sent: "単体 APK を送信しました。本体からの応答を待っています。",
  downloading: "本体に転送中",
  downloaded: "転送完了。インストール結果を待っています。",
  uploaded: "補助アプリを開き、インストールを選択してください。",
  permission: "本体で補助アプリのインストール権限を許可してください。",
  ready: "補助アプリでインストールを選択してください。",
  installing: "補助アプリが APK を準備しています。",
  confirm: "本体の Android 確認画面で承認してください。",
  succeeded: "インストールが完了しました。",
  failed: "インストールに失敗しました。",
  cancelled: "分割転送を取り消しました。",
  unconfirmed: "本体からインストール結果を確認できませんでした。",
  expired: "分割転送の有効期限が切れました。",
};
const finished = new Set(["succeeded", "failed", "cancelled", "unconfirmed", "expired"]);
const installButtons = [...document.querySelectorAll("form button")];
let screenshotUrl;
let job;
let busy = false;
let pollTimer;

function message(target, text, error = false) {
  const node = byId(target);
  node.textContent = text;
  node.dataset.error = error;
}

async function request(path, {post = false, body, type} = {}) {
  const headers = post ? {"X-Aladdin-Control": "1"} : {};
  if (type) headers["Content-Type"] = type;
  const response = await fetch(path, {method: post ? "POST" : "GET", headers, body});
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `通信エラー (HTTP ${response.status})`);
  }
  return response;
}

async function run(button, area, progress, action) {
  button.disabled = true;
  message(area, progress);
  try {
    await action();
  } catch (error) {
    message(area, error.message, true);
  } finally {
    button.disabled = false;
  }
}

byId("capture-button").addEventListener("click", event => {
  run(event.currentTarget, "capture-status", "本体から画像を取得中…", async () => {
    const response = await request("/api/screenshot", {post: true});
    const image = await response.blob();
    const next = URL.createObjectURL(image);
    const preview = byId("image");
    const photo = new Image();
    photo.src = next;
    try {
      await photo.decode();
    } catch (_) {
      URL.revokeObjectURL(next);
      throw new Error("本体から受信した画像を表示できませんでした。");
    }
    preview.src = next;
    preview.hidden = false;
    byId("placeholder").hidden = true;
    const save = byId("save-image");
    save.href = next;
    save.download = image.type === "image/jpeg" ? "aladdin-screenshot.jpg" : "aladdin-screenshot.png";
    save.hidden = false;
    if (screenshotUrl) URL.revokeObjectURL(screenshotUrl);
    screenshotUrl = next;
    message("capture-status", "画像を取得しました。");
  });
});

byId("info-button").addEventListener("click", event => {
  run(event.currentTarget, "info-status", "本体情報を取得中…", async () => {
    const response = await request("/api/info", {post: true});
    const values = await response.json();
    const list = byId("device-info");
    list.replaceChildren();
    const labels = {deviceModel: "モデル", productName: "製品名", androidVersion: "本体の Android", systemVersion: "システムバージョン"};
    for (const [key, label] of Object.entries(labels)) {
      if (values[key] === undefined || values[key] === "") continue;
      const row = document.createElement("div");
      const title = document.createElement("dt");
      const value = document.createElement("dd");
      title.textContent = label;
      value.textContent = values[key];
      row.append(title, value);
      list.append(row);
    }
    list.hidden = !list.childElementCount;
    message("info-status", list.hidden ? "本体から表示できる仕様情報がありませんでした。" : "");
  });
});

function setInstallControls() {
  for (const button of installButtons) {
    button.disabled = busy || Boolean(job && !finished.has(job.status));
  }
  byId("cancel-job").hidden = busy || !job || job.kind !== "split" ||
    !["uploaded", "ready", "permission"].includes(job.status);
}

function showJob(next) {
  job = next;
  setInstallControls();
  if (!job) return;
  const suffix = job.status === "downloading" ? ` ${job.progress}%` : "";
  const detail = job.message || statusLabels[job.status] || job.status;
  message("install-status", `${job.package} · ${detail}${suffix}`,
    ["failed", "expired", "unconfirmed"].includes(job.status));
}

async function refreshJob() {
  try {
    const response = await request("/api/job");
    const data = await response.json();
    byId("relay-url").textContent = data.relay;
    if (!busy && JSON.stringify(job ?? null) !== JSON.stringify(data.job)) showJob(data.job);
  } catch (error) {
    if (!busy) message("install-status", error.message, true);
  } finally {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(refreshJob, 1500);
  }
}

function splitBody(files) {
  if (files.length === 1 && /\.(apkm|apks)$/i.test(files[0].name)) {
    return {body: files[0], type: "application/vnd.aladdin.split-apks"};
  }
  if (files.length < 2 || files.length > 64 || !files.every(file => /\.apk$/i.test(file.name))) {
    throw new Error("ベースと分割 APK（計 2〜64 個）、または APKS / APKM 1 個を選んでください。");
  }
  const metadata = new TextEncoder().encode(JSON.stringify(files.map(file => file.size)));
  const length = new DataView(new ArrayBuffer(4));
  length.setUint32(0, metadata.length);
  return {body: new Blob([length, metadata, ...files]), type: "application/octet-stream"};
}

async function upload(event, kind) {
  event.preventDefault();
  if (busy) return;
  const form = event.currentTarget;
  const files = [...form.querySelector("input").files];
  busy = true;
  setInstallControls();
  message("install-status", "APK を確認して送信中…");
  try {
    if (kind === "apk" && (files.length !== 1 || !/\.apk$/i.test(files[0].name))) {
      throw new Error("単体 APK を 1 個選択してください。");
    }
    const upload = kind === "apk" ? {body: files[0], type: "application/octet-stream"} : splitBody(files);
    const response = await request(`/api/${kind}`, {post: true, ...upload});
    showJob(await response.json());
    form.reset();
  } catch (error) {
    message("install-status", error.message, true);
  } finally {
    busy = false;
    setInstallControls();
  }
}

byId("single-form").addEventListener("submit", event => upload(event, "apk"));
byId("split-form").addEventListener("submit", event => upload(event, "split"));
byId("cancel-job").addEventListener("click", async () => {
  if (busy || !job) return;
  busy = true;
  setInstallControls();
  try {
    const response = await request(`/api/cancel/${job.id}`, {post: true});
    showJob(await response.json());
  } catch (error) {
    message("install-status", error.message, true);
  } finally {
    busy = false;
    setInstallControls();
  }
});
refreshJob();
