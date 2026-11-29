"use strict";

const field = (id) => document.getElementById(id);
const statuses = {
  pending: "대기 중", expired: "만료", succeeded: "성공", failed: "실패", interrupted: "중단"
};
const timestamp = (date) => new Date(date).toLocaleString("ko-KR");
const api = new URL(".", window.location.href);
api.pathname = api.pathname.replace(/\/$/, "");
let nextBefore = null;

async function request(options = {}, before = null) {
  const token = field("token").value.trim();
  if (!token) throw new Error("관리자 토큰을 입력하세요.");
  const url = new URL(api);
  if (before !== null) url.searchParams.set("before", before);
  const response = await fetch(url, {
    ...options,
    redirect: "error",
    cache: "no-store",
    headers: { Authorization: "Bearer " + token, ...options.headers }
  });
  if (!response.ok) throw new Error(`요청 실패 (HTTP ${response.status})`);
  return response.json();
}

function addRow({ task, status, result, reported_at }) {
  const row = field("rows").insertRow();
  const work = row.insertCell();
  const name = document.createElement("strong");
  name.textContent = task.operation;
  const id = document.createElement("code");
  id.textContent = task.task_id;
  work.append(name, document.createElement("br"), id);
  if (task.config) {
    const config = document.createElement("pre");
    config.textContent = JSON.stringify(task.config, null, 2);
    work.append(config);
  }
  row.insertCell().textContent = statuses[status] ?? status;
  row.insertCell().textContent = timestamp(task.expires_at);
  row.insertCell().textContent = reported_at === null ? "—" : timestamp(reported_at * 1000);
  const details = document.createElement("pre");
  details.textContent = result ? JSON.stringify(result, null, 2) : "—";
  row.insertCell().append(details);
}

async function load(before = null) {
  const page = await request({}, before);
  if (before === null) field("rows").replaceChildren();
  page.tasks.forEach(addRow);
  nextBefore = page.next_before;
  if (page.tasks.length === 0) field("status").textContent = "조회된 작업이 없습니다.";
}

function bind(id, action) {
  field(id).addEventListener("click", async () => {
    const buttons = ["refresh", "submit", "older"].map(field);
    buttons.forEach((button) => { button.disabled = true; });
    field("status").textContent = "";
    try {
      await action();
    } catch (error) {
      field("status").textContent = error.message;
    } finally {
      buttons.forEach((button) => { button.disabled = false; });
      field("older").disabled = nextBefore === null;
    }
  });
}

bind("refresh", () => load());
bind("older", () => load(nextBefore));
bind("submit", async () => {
  const body = JSON.stringify(JSON.parse(field("envelope").value));
  await request({ method: "POST", body, headers: { "Content-Type": "application/json" } });
  field("envelope").value = "";
  try {
    await load();
    field("status").textContent = "작업을 등록했습니다.";
  } catch (error) {
    field("status").textContent = "작업을 등록했습니다. " + error.message;
  }
});
