const $ = (id) => document.getElementById(id);
const CLOSED = new Set(["处理完成", "处理关闭"]);
const CLOSE_UNAVAILABLE = "当前工单的状态或办理权限不支持关单";
const PAGE_NAMES = {tickets: "工单列表", "my-feedback": "我的反馈", create: "新建工单", transfer: "模块变更", close: "关闭工单", options: "选项查询", authorizations: "授权列表"};
const VIEW_NAMES = {pending: "待处理", available: "可处理", handled: "已处理", watched: "我关注的", customers: "客户反馈", query: "反馈查询"};
const CREATE_CONTEXT_KEYS = ["customer", "serial", "flow_type", "handling_result", "subtype", "close_reason"];
const CLOSE_CONTEXT_KEYS = ["subtype", "method", "reason", "problem_type", "problem_detail", "service_item"];
const SESSION_LABELS = {ready: "授权有效", "signed-out": "授权已失效", unknown: "尚未检查", error: "连接异常"};
const LEGACY_OPERATOR = "legacy";
const state = {
  meta: null, page: "tickets", session: {phase: "unknown", accounts: []}, authTimer: null, cliQueue: Promise.resolve(),
  authorizationBusy: false, authorizationBatch: null, sessionRevision: 0, scanTarget: null,
  lists: {
    tickets: {view: "pending", page: 1, number: "", operatorId: null, revision: 0},
    "my-feedback": {view: "submitted", page: 1, number: "", operatorId: null, revision: 0},
  },
  detail: null,
  picker: null, optionQuery: null, preview: null, receipt: null, receiptScope: 0, applying: false,
};
const forms = {};

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(label, className = "button button-outline") {
  const element = node("button", label, className);
  element.type = "button";
  return element;
}

class ApiError extends Error {
  constructor(message, status, trace) {
    super(message);
    this.status = status;
    this.trace = trace;
  }
}

async function request(path, body) {
  const headers = {Accept: "application/json"};
  const response = await fetch(`.${path}`, body === undefined ? {headers} : {
    method: "POST", headers: {...headers, "Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && data.web_login_required) location.reload();
  if (!response.ok) throw new ApiError(data.error || "工作台请求失败，请重试。", response.status, data.trace);
  return data;
}

function notice(message = "", error = false) {
  $("notice").hidden = !message;
  $("notice").textContent = message;
  $("notice").dataset.tone = error ? "error" : "success";
}

function renderInvocation(trace) {
  const command = trace?.invocation || "";
  const operator = trace?.operator;
  $("trace-execution").hidden = !command;
  $("trace-command").textContent = command;
  $("trace-operator").textContent = operator ? "操作账号 · " + operatorLabel(operator, state.session.accounts) : "";
  $("trace-operator").hidden = !operator;
  $("trace-stdin").hidden = !trace?.uses_stdin;
  $("trace-context").hidden = !operator && !trace?.uses_stdin;
  $("copy-command").hidden = !command;
}

function resetReceipt(running = false) {
  $("trace-state").textContent = running ? "运行中…" : "等待运行";
  $("trace-time").textContent = "";
  renderInvocation(null);
  state.receipt = null;
  $("copy-receipt").hidden = true;
  $("trace-output").dataset.state = "idle";
  $("trace-output").textContent = running ? "正在等待 CLI 返回。" : "执行查询、预览或提交后，在这里查看 CLI 的完整命令和返回结果。";
}

function receipt(response, error = false) {
  const trace = response.trace;
  const outcome = trace?.invocation === null ? "CLI 未启动"
    : error ? "请求失败" : trace?.exit_code === null ? "结果待核对" : "已取得结果";
  $("trace-state").textContent = Number.isInteger(trace?.exit_code) ? `${outcome} · 退出码 ${trace.exit_code}` : outcome;
  $("trace-time").textContent = trace?.duration_ms == null ? "" : `${(trace.duration_ms / 1000).toFixed(2)} 秒`;
  renderInvocation(trace);
  state.receipt = response.result ?? (error ? {error: response.message} : null);
  $("trace-output").dataset.state = "result";
  $("trace-output").textContent = state.receipt ? JSON.stringify(state.receipt, null, 2) : "会话状态已更新。";
  $("copy-receipt").hidden = !state.receipt;
}

$("trace-output").dataset.state = "idle";

function cli(path, payload, show = true) {
  if (path === "/api/cli") payload = {operator_id: defaultOperator(), ...payload};
  const scope = state.receiptScope;
  const showReceipt = () => show && scope === state.receiptScope;
  const job = state.cliQueue.then(async () => {
    if (showReceipt()) resetReceipt(true);
    try {
      const response = await request(path, payload);
      if (showReceipt()) receipt(response);
      return response;
    } catch (error) {
      if (showReceipt()) receipt(error, true);
      if (error.status === 401) {
        try { await refreshSession(); } catch { /* 保留 CLI 错误 */ }
      }
      throw error;
    }
  });
  state.cliQueue = job.catch(() => {});
  return job;
}

function openDialog(id) {
  const dialog = $(id);
  if (!dialog.open) dialog.showModal();
  return dialog;
}

function defaultOperator(session = state.session) {
  return session.default_operator_id || (session.legacy && session.phase === "ready" ? LEGACY_OPERATOR : "");
}

function operatorPhase(id, session = state.session) {
  if (id === LEGACY_OPERATOR) return session.legacy ? session.phase : undefined;
  return session.accounts.find((account) => account.id === id)?.phase;
}

function canUseOperator(id) {
  const phase = operatorPhase(id);
  return id === LEGACY_OPERATOR ? phase === "ready" : Boolean(phase && phase !== "signed-out");
}

function listOperator(list, session = state.session) {
  return list.operatorId ?? defaultOperator(session);
}

function renderListOperator(list) {
  fillOperators($("ticket-operator"), state.session, listOperator(list), "选择操作账号");
}

function operatorLabel(account, accounts) {
  const duplicate = accounts.some((peer) => peer.name === account.name && peer.id !== account.id);
  return duplicate ? account.name + "（" + account.id.slice(-6) + "）" : account.name;
}

function fillOperators(select, session, preferred, placeholder) {
  const entries = session.accounts.map((account) => {
    const name = operatorLabel(account, session.accounts);
    const suffix = [account.id === session.default_operator_id ? "默认" : "",
      account.phase === "signed-out" ? "需重新扫码" : ""].filter(Boolean).join(" · ");
    return [account.id, suffix ? `${name} · ${suffix}` : name];
  });
  if (defaultOperator(session) === LEGACY_OPERATOR) entries.unshift([LEGACY_OPERATOR, "原有授权"]);
  const key = JSON.stringify(entries);
  if (select.dataset.accounts !== key) {
    const options = selectList(select.name, Object.fromEntries(entries), placeholder);
    select.replaceChildren(...options.childNodes);
    select.dataset.accounts = key;
  }
  select.value = entries.some(([id]) => id === preferred) ? preferred : "";
  select.disabled = entries.length === 0;
}

function renderSessionStatus() {
  const session = state.session;
  const scanning = session.scan?.phase === "scanning";
  const available = Boolean(session.version);
  $("version").textContent = available ? `CLI ${session.version}` : "CLI 不可用";
  $("version").hidden = !state.meta;
  $("session-status").dataset.phase = scanning && session.phase !== "ready" ? "scanning" : session.phase;
  const defaultAccount = session.accounts.find((row) => row.id === session.default_operator_id);
  $("session-status").textContent = defaultAccount
    ? "默认 · " + (session.phase === "ready" ? defaultAccount.name : SESSION_LABELS[session.phase])
    : session.phase === "ready" ? "云客服已连接"
    : scanning ? "等待扫码" : session.legacy ? "待授权" : "未设默认账号";
}

function listedAuthorizations(session) {
  if (defaultOperator(session) === LEGACY_OPERATOR) {
    return [{id: LEGACY_OPERATOR, name: "原有授权", phase: session.phase, message: session.message}];
  }
  return session.accounts;
}

function renderAuthorizations() {
  const session = state.session;
  const scan = session.scan;
  const scanning = scan?.phase === "scanning";
  const batch = state.authorizationBatch;
  const busy = state.authorizationBusy || Boolean(batch);
  const canManage = Boolean(session.version) && !busy;
  const target = scanning ? scan.target_operator : state.scanTarget;
  const targetName = target ? operatorLabel(target, session.accounts) : "";
  $("scan-title").textContent = targetName ? "重新授权 · " + targetName : "新增授权";
  $("qr-instruction").textContent = targetName
    ? "请由 " + targetName + " 使用云之家扫码，并在手机上确认。"
    : "请用要授权的云之家账号扫码，并在手机上确认。";
  const create = $("authorization-add");
  create.textContent = scanning ? "查看扫码" : "新增授权";
  create.disabled = !canManage && !scanning;
  $("cancel-session").hidden = !scanning;
  $("cancel-session").disabled = busy;
  $("retry-scan").hidden = scanning || busy;
  $("retry-scan").disabled = !session.version;
  $("scan-message").textContent = scan?.message || "正在获取云之家二维码。";
  const showQr = Boolean(scanning && scan.qr_ready);
  $("qr-frame").hidden = !showQr;
  $("qr-instruction").hidden = !showQr;
  const qrImage = $("qr-image");
  if (showQr) {
    const source = scan.id ? "./api/session/qr?scan_id=" + encodeURIComponent(scan.id) : "./api/session/qr";
    if (qrImage.getAttribute("src") !== source) qrImage.src = source;
  } else {
    qrImage.removeAttribute("src");
  }

  const accounts = listedAuthorizations(session);
  const batchButton = $("authorization-check-all");
  batchButton.disabled = !canManage || scanning || accounts.length === 0;
  batchButton.textContent = batch ? "检查中 " + batch.completed + "/" + batch.total : "批量检查授权";
  const list = $("authorization-list");
  const empty = $("authorization-empty");
  list.hidden = accounts.length === 0;
  empty.hidden = !list.hidden;
  empty.textContent = session.version === undefined ? "正在读取授权…"
    : session.version ? "暂无已授权用户。" : "云客服 CLI 暂不可用。";

  const activeTargetId = scanning ? scan.target_operator?.id : null;
  const snapshot = JSON.stringify([accounts, session.default_operator_id, canManage, scanning, activeTargetId]);
  if (list.dataset.snapshot === snapshot) return;
  list.dataset.snapshot = snapshot;
  list.replaceChildren(...accounts.map((account) => {
    const name = operatorLabel(account, accounts);
    const row = node("li", null, "authorization-row");
    const person = node("div", null, "authorization-person");
    const identity = node("div", null, "authorization-name");
    identity.append(node("strong", name));
    const isDefault = account.id === session.default_operator_id;
    if (isDefault) identity.append(node("span", "默认处理人", "authorization-default"));
    const phase = account.id === LEGACY_OPERATOR ? account.message : SESSION_LABELS[account.phase];
    person.append(identity, node("span", phase || account.message, "authorization-phase subtle"));

    const actions = node("div", null, "button-row authorization-actions");
    const addAction = (label, action, disabled = false) => {
      const style = action === "renew" && account.phase === "signed-out" ? "button-primary" : "button-outline";
      const control = button(label, "button " + style + " mini");
      control.setAttribute("aria-label", label + " " + name);
      control.disabled = !canManage || disabled;
      control.addEventListener("click", () => manageAuthorization(action, account, name));
      actions.append(control);
    };
    const ownScan = account.id === activeTargetId;
    if (account.id !== LEGACY_OPERATOR && (account.phase !== "ready" || ownScan)) {
      addAction(ownScan ? "查看扫码" : "重新授权", "renew", scanning && !ownScan);
    }
    if (!isDefault && account.id !== LEGACY_OPERATOR) addAction("设为默认处理人", "default", account.phase === "signed-out");
    addAction("检查授权", "check");
    addAction("移除授权", "logout");
    row.append(person, actions);
    return row;
  }));
}

function renderSession(session) {
  const previous = state.session;
  state.session = session;
  if (session.scan?.phase === "scanning") state.scanTarget = session.scan.target_operator || null;
  renderSessionStatus();
  renderAuthorizations();
  if (previous.scan?.phase === "scanning" && ["ready", "cancelled"].includes(session.scan?.phase)) {
    $("authorization-scan").close();
    if (state.page === "authorizations") notice(session.scan.message);
  }
  for (const form of Object.values(forms)) {
    const oldOperator = form.operator.value;
    const preferred = form.operatorPinned ? oldOperator : defaultOperator(session);
    fillOperators(form.operator, session, preferred, "选择操作账号");
    if (oldOperator !== form.operator.value) form.changed("operator");
  }
  const list = state.lists[state.page];
  if (list) {
    const oldOperator = listOperator(list, previous);
    const currentOperator = listOperator(list, session);
    renderListOperator(list);
    if (oldOperator !== currentOperator || !canUseOperator(currentOperator) || previous.version !== session.version
        || operatorPhase(oldOperator, previous) !== operatorPhase(currentOperator, session)) {
      loadTickets(1);
    }
  }
  if (state.page === "create" && session.phase === "ready"
      && (previous.phase !== "ready" || defaultOperator(previous) !== defaultOperator(session))) {
    loadCreateContext(forms.create).catch((error) => notice(error.message, true));
  }
}

async function refreshSession() {
  const revision = ++state.sessionRevision;
  const session = await request("/api/session");
  if (revision === state.sessionRevision && !state.authorizationBusy) renderSession(session);
}

function pollLogin() {
  clearTimeout(state.authTimer);
  if (state.authorizationBusy || state.session.scan?.phase !== "scanning") return;
  state.authTimer = setTimeout(async () => {
    try {
      await refreshSession();
    } catch (error) {
      $("scan-message").textContent = error.message;
    }
    pollLogin();
  }, 1050);
}

async function updateSession(action, values = {}) {
  if (state.authorizationBusy) return null;
  state.authorizationBusy = true;
  state.sessionRevision += 1;
  clearTimeout(state.authTimer);
  renderAuthorizations();
  let session;
  try {
    session = await request("/api/session/" + action, values);
    return session;
  } finally {
    state.authorizationBusy = false;
    state.sessionRevision += 1;
    if (session) renderSession(session);
    else renderAuthorizations();
    pollLogin();
  }
}

async function checkAuthorizations() {
  const session = state.session;
  if (state.authorizationBusy || state.authorizationBatch || session.scan?.phase === "scanning" || !session.version) return;
  const accounts = listedAuthorizations(session);
  if (!accounts.length) return;
  const batch = {completed: 0, total: accounts.length};
  const counts = {ready: 0, "signed-out": 0, error: 0};
  const incomplete = [];
  state.authorizationBatch = batch;
  notice();
  renderAuthorizations();
  try {
    for (const account of accounts) {
      const name = operatorLabel(account, accounts);
      try {
        const updated = await updateSession("check", {operator_id: account.id});
        const checked = account.id === LEGACY_OPERATOR ? updated : updated?.accounts.find((row) => row.id === account.id);
        if (checked && Object.hasOwn(counts, checked.phase)) counts[checked.phase] += 1;
        else incomplete.push(name);
      } catch (error) {
        incomplete.push(name + "（" + error.message + "）");
      } finally {
        batch.completed += 1;
        renderAuthorizations();
      }
    }
    const results = ["授权有效 " + counts.ready + " 人", "已失效 " + counts["signed-out"] + " 人"];
    if (counts.error) results.push("连接异常 " + counts.error + " 人");
    if (incomplete.length) results.push("未完成 " + incomplete.length + " 人（" + incomplete.join("、") + "）");
    notice("批量检查完成。" + results.join("，") + "。", Boolean(counts.error || incomplete.length));
  } finally {
    state.authorizationBatch = null;
    renderAuthorizations();
  }
}

async function manageAuthorization(action, account, name) {
  if (state.authorizationBatch) return;
  if (action === "renew") return startLogin(account);
  if (action === "logout" && !window.confirm("移除 " + name + " 的云客服授权？")) return;
  try {
    const session = await updateSession(action, {operator_id: account.id});
    if (!session) return;
    if (action === "check") {
      const checked = session.accounts.find((row) => row.id === account.id) || session;
      notice(checked.message, checked.phase !== "ready");
    } else if (action === "default") {
      notice("已将 " + name + " 设为默认处理人。");
    } else {
      notice("已移除 " + name + " 的授权。");
    }
  } catch (error) {
    notice(error.message, true);
    if (error.status === 409) {
      try { await refreshSession(); } catch { /* 保留授权错误 */ }
    }
  }
}

async function startLogin(target = null) {
  if (state.authorizationBatch) return;
  const active = state.session.scan?.phase === "scanning";
  state.scanTarget = active ? state.session.scan.target_operator || null : target;
  openDialog("authorization-scan");
  renderAuthorizations();
  if (active) {
    pollLogin();
    return;
  }
  try {
    const pending = updateSession("login", target ? {operator_id: target.id} : {});
    $("scan-message").textContent = "正在获取云之家二维码。";
    const session = await pending;
    if (session?.scan?.phase === "ready" && $("authorization-scan").open) {
      $("authorization-scan").close();
      notice(session.scan.message);
    }
  } catch (error) {
    if (error.status === 409) {
      try { await refreshSession(); } catch { /* 保留扫码错误 */ }
      pollLogin();
    }
    $("scan-message").textContent = error.message;
  }
}

function openAuthorizations() {
  location.hash = "authorizations";
}

function emptyState(title, detail, signIn = false) {
  $("ticket-table").hidden = true;
  $("ticket-rows").replaceChildren();
  $("ticket-page-control").hidden = true;
  $("list-empty").hidden = false;
  $("empty-title").textContent = title;
  $("empty-text").textContent = detail || "";
  $("empty-login").hidden = !signIn;
  $("list-summary").textContent = "";
}

function labeledCell(title, detail, monospace = false) {
  const cell = node("td");
  cell.append(node("span", title || "—", monospace ? "primary-cell row-number" : "primary-cell"));
  if (detail) cell.append(node("span", detail, "secondary-cell"));
  return cell;
}

function renderTickets(value, operatorId) {
  const items = value.items || [];
  const total = value.total;
  if (!items.length) {
    emptyState(value.needs_search ? "输入编号开始查询" : "当前没有匹配的工单",
      value.needs_search ? "该视图需要按工单编号检索。" : "可切换工单范围或修改查询条件。");
  } else {
    $("list-empty").hidden = true;
    $("ticket-table").hidden = false;
    $("ticket-rows").replaceChildren(...items.map((ticket) => {
      const tr = node("tr");
      const unsubmitted = value.view === "unsubmitted";
      const status = node("td");
      status.append(node("span", ticket.status || (unsubmitted ? "未提交" : "—"), `ticket-status${CLOSED.has(ticket.status) ? " complete" : ""}`));
      const operation = node("td", ticket.number ? null : "—");
      if (ticket.number) {
        const open = button("查看", "row-link");
        open.setAttribute("aria-label", `查看 ${ticket.number}`);
        open.addEventListener("click", () => showDetail(ticket.number, value.view, operatorId));
        operation.append(open);
      }
      tr.append(labeledCell(ticket.number || "未编号", ticket.subject, true),
        labeledCell(ticket.product || ticket.customer_product, ticket.module || ticket.customer_module),
        status, node("td", ticket.assignee || "—"), operation);
      return tr;
    }));
    $("list-summary").textContent = total == null ? `本页 ${items.length} 条` : `共 ${total} 条`;
  }
  $("ticket-page-control").hidden = !items.length && value.page < 2;
  $("ticket-page-label").textContent = value.total_pages ? `第 ${value.page} / ${value.total_pages} 页` : `第 ${value.page} 页`;
  $("ticket-prev").disabled = value.page <= 1;
  $("ticket-next").disabled = value.total_pages ? value.page >= value.total_pages : items.length < 20;
}

async function loadTickets(page) {
  const scope = state.page;
  const list = state.lists[scope];
  if (!list) return;
  const revision = ++list.revision;
  const operatorId = listOperator(list);
  list.page = page;
  if (!canUseOperator(operatorId)) {
    const session = state.session;
    if (session.version === undefined) emptyState("正在检查会话", "");
    else if (operatorPhase(operatorId) === "signed-out") {
      emptyState("所选账号授权已失效", "请选择其他账号，或重新扫码授权。", true);
    } else if (session.accounts.length) {
      emptyState("请选择操作账号", operatorId ? "所选账号已被移除。" : "");
    } else {
      emptyState("授权后查看工单", session.message, true);
    }
    return;
  }
  const payload = {command: "list", page, view: list.view, number: list.number, operator_id: operatorId};
  emptyState("正在查询工单", "");
  try {
    const response = await cli("/api/cli", payload);
    if (scope === state.page && revision === list.revision) renderTickets(response.result, operatorId);
  } catch (error) {
    if (scope === state.page && revision === list.revision) emptyState("读取工单失败", error.message, error.status === 401);
  }
}

function facts(element, fields) {
  element.replaceChildren(...fields.filter(([, value]) => value !== "" && value != null).map(([label, value]) => {
    const row = node("div");
    row.append(node("dt", label), node("dd", value));
    return row;
  }));
}

async function showDetail(number, view, operatorId) {
  const detail = {view, operatorId, result: null};
  state.detail = detail;
  const accounts = state.session.accounts;
  const account = accounts.find((row) => row.id === operatorId);
  const name = account ? operatorLabel(account, accounts) : "原有授权";
  $("detail-number").textContent = number;
  $("detail-title").textContent = "工单详情";
  $("detail-actions").hidden = true;
  $("detail-body").replaceChildren(node("p", "正在读取工单…", "subtle"));
  const dialog = openDialog("detail-dialog");
  try {
    const {result} = await cli("/api/cli", {command: "show", number, view, operator_id: operatorId});
    if (!dialog.open || state.detail !== detail) return;
    detail.result = result;
    $("detail-title").textContent = result.subject || "工单详情";
    const details = node("dl", null, "detail-facts");
    facts(details, [["操作账号", name], ["状态", result.status], ["处理环节", result.stage], ["处理人", result.assignee], ["客户", result.customer],
      ["产品", result.product || result.customer_product], ["版本", result.version || result.customer_version],
      ["模块", result.module || result.customer_module], ["反馈时间", result.created_at], ["流转类型", result.type]]);
    const description = node("section", null, "detail-description");
    description.append(node("h3", "问题描述"), node("p", result.description || "未填写"));
    $("detail-body").replaceChildren(details, description);
    $("detail-actions").hidden = CLOSED.has(result.status) || !Object.hasOwn(state.meta.work_views, view);
  } catch (error) {
    if (dialog.open && state.detail === detail) $("detail-body").replaceChildren(node("p", error.message, "subtle"));
  }
}

function pickerNext(value, pageSize) {
  return value.total == null ? value.items.length >= pageSize : value.page * pageSize < value.total;
}

function ensureFormOperator(form) {
  const operatorId = form.operator.value;
  if (canUseOperator(operatorId)) return true;
  if (!operatorId && state.session.accounts.length) {
    notice("请先选择操作账号。", true);
    form.operator.focus();
  } else {
    openAuthorizations();
  }
  return false;
}

function openPicker(choice, form) {
  if (!ensureFormOperator(form)) return;
  form.operatorPinned = true;
  state.picker = {choice, form, pageSize: 10, page: 1, revision: 0, search: ""};
  $("picker-title").textContent = `选择${choice.label}`;
  $("picker-keyword").value = "";
  openDialog("picker-dialog");
  $("picker-keyword").focus();
  loadPicker(1);
}

async function loadPicker(page) {
  const picker = state.picker;
  if (!picker) return;
  const revision = ++picker.revision;
  picker.page = page;
  const field = picker.choice;
  $("picker-count").textContent = "";
  $("picker-prev").disabled = $("picker-next").disabled = true;
  $("picker-rows").replaceChildren(node("p", "正在读取选项…", "dialog-placeholder"));
  try {
    const {result} = await formQuery(picker.form, {command: "options", kind: field.kind, page, search: picker.search, ...field.params()});
    if (state.picker !== picker || picker.revision !== revision || !$("picker-dialog").open) return;
    if (page === 1 && result.items.length) picker.pageSize = result.items.length;
    $("picker-count").textContent = result.total == null ? `第 ${page} 页` : `第 ${page} 页 · 共 ${result.total} 项`;
    $("picker-prev").disabled = page <= 1;
    $("picker-next").disabled = !pickerNext(result, picker.pageSize);
    if (!result.items.length) {
      $("picker-rows").replaceChildren(node("p", "没有可选结果，可换个关键词重试。", "dialog-placeholder"));
      return;
    }
    $("picker-rows").replaceChildren(...result.items.map((item) => {
      const row = button("", "picker-option");
      const details = item.remaining == null ? item.id : `${item.id} · 剩余 ${item.remaining} ${item.unit || ""}`.trim();
      row.append(node("strong", item.name || item.id), node("span", details, "muted-code"));
      row.addEventListener("click", () => {
        field.select(item);
        $("picker-dialog").close();
      });
      return row;
    }));
  } catch (error) {
    if (state.picker === picker && picker.revision === revision) {
      $("picker-rows").replaceChildren(node("p", error.message, "dialog-placeholder"));
    }
  }
}

function formInput(key, type = "text", placeholder = "") {
  const input = node(type === "textarea" ? "textarea" : "input");
  input.name = key;
  if (type === "textarea") input.rows = 4;
  else input.type = type;
  input.placeholder = placeholder;
  input.autocomplete = "off";
  return input;
}

function selectList(key, options, placeholder) {
  const select = node("select");
  select.name = key;
  if (placeholder) {
    const option = node("option", placeholder);
    option.value = "";
    select.append(option);
  }
  for (const [value, label] of Object.entries(options)) {
    const option = node("option", label);
    option.value = value;
    select.append(option);
  }
  return select;
}

function setupForm(action) {
  const root = $(`${action}-form`);
  const grid = node("div", null, "field-grid");
  const footer = node("footer", null, "panel-foot form-actions");
  const submit = button("预览操作", "button button-primary");
  submit.type = "submit";
  footer.append(submit);
  root.replaceChildren(grid, footer);
  const operator = selectList("operator_id", {}, "选择操作账号");
  grid.append(labeledField("操作账号", operator, true));
  const form = {action, root, grid, submit, operator, controls: {}, choices: {}, revision: 0, context: null};
  operator.addEventListener("change", () => {
    form.operatorPinned = true;
    form.changed("operator");
  });
  root.addEventListener("input", () => {
    if (operator.value) form.operatorPinned = true;
  });
  form.chosen = (key) => form.choices[key]?.value;
  form.selection = (key) => form.chosen(key) || implicitChoice(form, key);
  form.id = (key) => form.selection(key)?.id || "";
  form.value = (key) => form.controls[key]?.value.trim() || "";
  form.refresh = () => {
    form.update?.();
    const required = formRequirements(form);
    for (const [key, field] of Object.entries(form.choices)) field.render(required.has(key));
    for (const [key, input] of Object.entries(form.controls)) {
      const caption = input.closest(".field")?.querySelector(".field-caption");
      const useDefault = hasFieldDefault(form, key);
      input.required = required.has(key) && !useDefault && !input.closest(".field")?.hidden;
      if (caption) markRequired(caption, required.has(key));
      if (["contact", "mobile", "email", "delay_reason"].includes(key)) input.placeholder = useDefault ? "已带出 KSM 默认值" : "";
    }
  };
  form.changed = (key) => {
    form.revision += 1;
    if (key === "operator") {
      if (state.picker?.form === form) $("picker-dialog").close();
      for (const field of Object.values(form.choices)) field.value = null;
      form.defaultKey = form.defaultRequest = form.createInfo = null;
      form.assigneeKey = form.assigneeRequest = null;
      form.assigneeLoading = false;
      if (form.action === "create") {
        for (const name of ["contact", "mobile", "email", "phone", "work_days"]) form.controls[name].value = "";
      } else {
        form.controls.claim.checked = false;
      }
    }
    for (const [name, field] of Object.entries(form.choices)) {
      if (field.depends.includes(key) && field.value) field.select(null);
    }
    if (["number", "view", "operator"].includes(key)) {
      form.context = null;
      form.closeInfo = null;
      if (form.note) form.note.hidden = true;
      if (form.action === "close") {
        form.closeKey = null;
        form.closeRequest = null;
        form.opinionTemplate = "";
        form.controls.lookup_flow.value = "";
        for (const name of ["delay_reason", "deduct_amount", "work_days", "opinion"]) form.controls[name].value = "";
        for (const name of ["subtype", "function_point", "problem_type", "reason", "service_item"]) {
          if (form.chosen(name)) form.choices[name].select(null);
        }
      }
    }
    form.refresh();
    form.onChange?.(key);
    if (key === "operator" && state.page === form.action && canUseOperator(form.operator.value)) {
      if (form.action === "create") loadCreateContext(form).catch((error) => notice(error.message, true));
      else if (form.value("number")) lookupWorkTarget(form);
    }
  };
  root.addEventListener("submit", (event) => {
    event.preventDefault();
    openPreview(form);
  });
  return form;
}

function labeledField(label, control, full, required) {
  const field = node("label", null, full ? "field full" : "field");
  const name = node("span", label, "field-caption");
  markRequired(name, required);
  field.append(name, control);
  return field;
}

function markRequired(caption, required) {
  const marker = caption.querySelector(".required");
  if (required && !marker) caption.append(node("span", " *", "required"));
  else if (!required && marker) marker.remove();
}

function implicitChoice(form, key) {
  if (form.action === "create") {
    return form.createInfo?.prefilled?.[key] || (key === "customer" || key === "serial" ? form.createInfo?.[key] : null);
  }
  if (form.action === "close" && ["product", "version", "module"].includes(key)) return form.closeInfo?.[key];
  return null;
}

function hasFieldDefault(form, key) {
  return Boolean(form.createInfo?.contacts?.[key] || (key === "delay_reason" && form.closeInfo?.delay_prefilled));
}

function formRequirements(form) {
  const rules = state.meta.form_rules?.[form.action] || {};
  if (form.action === "create") return new Set(form.createInfo?.required_fields || rules.required);
  if (form.action === "close") return new Set(form.closeInfo?.required_fields || ["number"]);
  return new Set(rules.required);
}

function showFormFields(form, keys, visible = []) {
  const shown = new Set(visible);
  for (const key of keys) {
    const field = form.choices[key]?.wrapper || form.controls[key]?.closest(".field");
    field.hidden = !shown.has(key);
  }
}

function applyChoiceDefaults(form, keys, defaults = {}) {
  for (const key of keys) {
    if (!form.chosen(key) && defaults[key]) form.choices[key].select(defaults[key]);
  }
}

function addControl(form, key, label, config = {}) {
  const input = config.input || formInput(key, config.type, config.placeholder);
  if (config.maxLength) input.maxLength = config.maxLength;
  const field = labeledField(label, input, config.full);
  (config.group || form.grid).append(field);
  form.controls[key] = input;
  input.addEventListener(input.tagName === "SELECT" ? "change" : "input", () => form.changed(key));
  return field;
}

function addChoice(form, key, label, kind, config = {}) {
  const wrapper = node("div", null, config.full ? "field full" : "field");
  const caption = node("span", label, "field-caption");
  const select = button("", "choice-select");
  const summary = node("span", config.placeholder || `选择${label}`);
  select.append(summary);
  select.dataset.selected = "false";
  select.setAttribute("aria-label", `选择${label}`);
  select.setAttribute("aria-haspopup", "dialog");
  const clear = button("×", "choice-clear");
  clear.setAttribute("aria-label", `清空${label}`);
  clear.hidden = true;
  const box = node("div", null, "choice-box");
  box.append(select, clear);
  wrapper.append(caption, box);
  (config.group || form.grid).append(wrapper);
  const field = {
    label, kind, wrapper, button: select, value: null, depends: config.depends || [],
    params: config.params || (() => ({})), enabled: config.enabled || (() => true),
    render(required) {
      const item = form.selection(key);
      summary.textContent = item ? `${item.name || item.id}` : config.placeholder || `选择${label}`;
      select.dataset.selected = Boolean(item).toString();
      select.setAttribute("aria-label", item ? `${label}：${item.name || item.id}` : `选择${label}`);
      const fixed = form.action === "create" ? form.createInfo?.prefilled?.[key]
        : form.action === "close" && implicitChoice(form, key);
      select.disabled = !field.enabled() || Boolean(fixed);
      clear.hidden = !field.value;
      markRequired(caption, required);
    },
    select(item) {
      field.value = item;
      form.changed(key);
    },
  };
  select.addEventListener("click", () => openPicker(field, form));
  clear.addEventListener("click", () => field.select(null));
  form.choices[key] = field;
  return field;
}

function addHeading(form, title) {
  form.grid.append(node("h2", title, "full"));
}

function addExtraFields(form) {
  const disclosure = node("details", null, "extra-fields");
  const grid = node("div", null, "field-grid");
  disclosure.append(node("summary", "联系方式与补充项"), grid);
  form.root.insertBefore(disclosure, form.submit.parentElement);
  return grid;
}

function serialId(form) {
  return form.id("serial");
}

function addProductCascade(form, mode) {
  const hasCustomer = mode === "create";
  const currentOnly = mode === "close";
  const transfer = mode === "transfer";
  addChoice(form, "product", transfer ? "目标产品" : "产品", transfer ? "transfer-product" : "product", {
    depends: hasCustomer ? ["customer", "serial"] : ["number", "view"],
    enabled: () => !currentOnly && (!transfer || Boolean(form.value("number"))),
    params: () => transfer ? {number: form.value("number"), view: form.value("view")} : {customer_id: form.id("customer")},
  });
  addChoice(form, "version", transfer ? "目标版本" : "版本", "version", {
    depends: ["product"], enabled: () => !currentOnly && Boolean(form.id("product")),
    params: () => ({product_id: form.id("product")}),
  });
  addChoice(form, "module", mode === "transfer" ? "目标模块" : mode === "close" ? "当前模块" : "模块",
    mode === "transfer" ? "transfer-module" : "module", {
      depends: ["version"], enabled: () => !currentOnly && Boolean(form.id("version")),
      params: () => ({version_id: form.id("version")}),
    });
}

function formQuery(form, values, show = true) {
  return cli("/api/cli", {...values, operator_id: form.operator.value}, show);
}

function loadCreateContext(form, show = false) {
  if (!canUseOperator(form.operator.value)) return Promise.resolve();
  const values = Object.fromEntries(CREATE_CONTEXT_KEYS.map((key) => [key, form.chosen(key)?.id || ""]));
  if (requiresService(form.chosen("close_reason"))) {
    values.product_id = form.id("product");
    values.module_id = form.id("serial_module");
  }
  const key = JSON.stringify([form.operator.value, values]);
  if (form.defaultKey === key && form.defaultRequest) return form.defaultRequest;
  form.defaultKey = key;
  form.defaultRequest = formQuery(form, {command: "create-defaults", ...values}, show).then(({result}) => {
    if (form.defaultKey !== key) return;
    form.createInfo = result;
    applyChoiceDefaults(form, ["subtype", "method", "service_type"], result.defaults);
    form.refresh();
  }).catch((error) => {
    if (form.defaultKey !== key) return;
    form.defaultRequest = null;
    if (values.close_reason && error.message.includes("未配置专业服务类型")) form.choices.close_reason.select(null);
    throw error;
  });
  return form.defaultRequest;
}

function buildCreate() {
  const form = setupForm("create");
  addHeading(form, "客户与产品");
  addChoice(form, "customer", "公司", "customer", {placeholder: "沿用新建表单的默认客户"});
  addChoice(form, "serial", "产品序列号", "serial", {
    depends: ["customer"], placeholder: "沿用默认序列号或选择", params: () => ({customer_id: form.id("customer")}),
  });
  addProductCascade(form, "create");
  addChoice(form, "serial_module", "序列号模块", "serial-module", {
    depends: ["serial", "customer"], enabled: () => Boolean(serialId(form)), params: () => ({serial: serialId(form)}),
  });
  addChoice(form, "project", "项目号", "project", {
    depends: ["customer"], params: () => ({customer_id: form.id("customer")}),
  });
  addHeading(form, "反馈内容");
  addChoice(form, "flow_type", "流转类型", "flow-type");
  addChoice(form, "priority", "紧急程度", "priority", {placeholder: "默认一般"});
  addChoice(form, "handling_result", "处理意见", "handling-result", {depends: ["flow_type"], placeholder: "选择处理意见（选填）"});
  addChoice(form, "subtype", "细分类型", "subtype", {
    placeholder: "选择细分类型（选填）", depends: ["handling_result"], enabled: () => Boolean(form.id("handling_result")),
    params: () => ({flow_type: form.id("flow_type"), handling_result: form.id("handling_result")}),
  });
  addChoice(form, "method", "处理方式", "method", {
    placeholder: "选择处理方式（选填）", depends: ["subtype"], enabled: () => Boolean(form.id("subtype")),
    params: () => ({subtype_id: form.id("subtype"), handling_result: form.id("handling_result")}),
  });
  addChoice(form, "close_reason", "关单原因", "close-reason", {depends: ["handling_result"]});
  addChoice(form, "service_type", "专业服务类型", "close-service", {
    depends: ["close_reason", "product", "serial", "module", "serial_module"],
    enabled: () => Boolean(form.id("product") || form.id("serial_module")),
    params: () => ({product_id: form.id("product"), module_id: form.id("serial_module"),
      customer_product_id: form.selection("serial")?.productId || ""}),
  });
  addControl(form, "work_days", "工作量（人天）", {type: "number"});
  form.controls.work_days.step = "any";
  form.controls.work_days.min = "0";
  addControl(form, "opinion", "处理说明", {full: true, type: "textarea"});
  addControl(form, "title", "主题", {full: true, placeholder: "工单主题"});
  addControl(form, "description", "问题描述", {full: true, type: "textarea", placeholder: "说明问题及复现信息"});
  addHeading(form, "联系信息");
  for (const [key, label, type] of [["contact", "联系人", "text"], ["mobile", "联系手机", "tel"], ["email", "联系邮件", "text"], ["phone", "联系电话", "tel"]]) {
    addControl(form, key, label, {type});
  }
  form.controls.email.inputMode = "email";
  const overseas = formInput("overseas_mobile", "checkbox");
  const overseasField = node("label", null, "checkbox full");
  overseasField.append(overseas, document.createTextNode("使用境外手机号"));
  form.grid.append(overseasField);
  form.controls.overseas_mobile = overseas;
  overseas.addEventListener("change", () => form.changed("overseas_mobile"));
  const extra = addExtraFields(form);
  addChoice(form, "database", "数据库", "database", {group: extra, depends: ["serial", "customer"], enabled: () => Boolean(serialId(form)), params: () => ({serial: serialId(form)})});
  addChoice(form, "system", "操作系统", "system", {group: extra});
  form.update = () => {
    showFormFields(form, ["product", "version", "module", "serial_module", "database", "handling_result",
      "subtype", "method", "close_reason", "opinion", "service_type", "work_days"], form.createInfo?.visible_fields);
  };
  form.onChange = (key) => {
    if (key === "customer") {
      for (const contact of ["contact", "mobile", "email", "phone"]) form.controls[contact].value = "";
    }
    if (key === "close_reason") form.controls.work_days.value = "";
    if (CREATE_CONTEXT_KEYS.includes(key) || (requiresService(form.chosen("close_reason")) && ["product", "serial_module"].includes(key))) {
      queueMicrotask(() => loadCreateContext(form).catch((error) => notice(error.message, true)));
    }
  };
  form.refresh();
  return form;
}

function addWorkTarget(form, defaultView) {
  addHeading(form, "原工单");
  addControl(form, "number", "工单编号", {placeholder: "输入完整编号"});
  const select = selectList("view", state.meta.work_views);
  select.value = defaultView;
  addControl(form, "view", "工单视图", {input: select});
  const line = node("div", null, "context-line full");
  const lookup = button("读取原单");
  form.lookup = lookup;
  form.note = node("p", "", "context-note full");
  form.note.hidden = true;
  line.append(lookup);
  form.grid.append(line, form.note);
  lookup.addEventListener("click", () => lookupWorkTarget(form));
  const check = formInput("claim", "checkbox");
  const claim = node("label", null, "checkbox full");
  claim.append(check, document.createTextNode("提交时领取这张可处理工单"));
  form.grid.append(claim);
  form.controls.claim = check;
  form.claim = claim;
  check.addEventListener("change", () => form.changed("claim"));
}

async function lookupWorkTarget(form) {
  const number = form.value("number");
  if (!number) { form.controls.number.reportValidity(); return; }
  if (!ensureFormOperator(form)) return;
  notice();
  const revision = form.revision;
  const requestId = Symbol();
  form.lookupRequest = requestId;
  form.lookup.disabled = true;
  try {
    const {result} = await formQuery(form, {command: "show", view: form.value("view"), number});
    if (revision === form.revision) await lookupOptions(form, result);
  } catch (error) {
    if (form.lookupRequest === requestId) notice(error.message, true);
  } finally {
    if (form.lookupRequest === requestId) form.lookup.disabled = false;
  }
}

function updateWorkTarget(form) {
  form.claim.hidden = form.value("view") !== "available";
  if (form.claim.hidden) form.controls.claim.checked = false;
}

function buildTransfer() {
  const form = setupForm("transfer");
  addWorkTarget(form, "available");
  addHeading(form, "变更与指派");
  addProductCascade(form, "transfer");
  addChoice(form, "assignee", "目标处理人", "transfer-assignee", {
    depends: ["number", "view", "module"],
    enabled: () => !form.assigneeLoading && Boolean(form.value("number") && form.chosen("module")?.mid),
    params: () => ({number: form.value("number"), view: form.value("view"), product_id: form.id("product"),
      version_id: form.id("version"), module_id: form.chosen("module")?.mid || ""}),
  });
  addControl(form, "reason", "变更说明", {type: "textarea", full: true});
  form.update = () => updateWorkTarget(form);
  form.onChange = (key) => {
    if (key !== "module") return;
    form.assigneeKey = null;
    form.assigneeLoading = false;
    loadTransferAssignee(form).catch((error) => notice(error.message, true));
  };
  form.refresh();
  return form;
}

function loadTransferAssignee(form) {
  const field = form.choices.assignee;
  const params = field.params();
  if (!params.number || !params.module_id || field.value) return Promise.resolve();
  const key = JSON.stringify([form.operator.value, params]);
  if (form.assigneeKey === key && form.assigneeRequest) return form.assigneeRequest;
  const previous = form.assigneeRequest;
  form.assigneeKey = key;
  form.assigneeLoading = true;
  form.refresh();
  const request = async () => {
    await previous?.catch(() => {});
    if (form.assigneeKey !== key) return;
    try {
      const {number, view, product_id, version_id} = params;
      const {result} = await formQuery(form, {command: "transfer-defaults", number, view, product_id, version_id,
        module: form.id("module")}, false);
      if (form.assigneeKey !== key || field.value) return;
      if (!result.default_assignee) throw new Error("目标模块没有可指派的处理人。");
      field.select(result.default_assignee);
    } catch (error) {
      if (form.assigneeKey !== key) return;
      form.assigneeRequest = null;
      throw error;
    } finally {
      if (form.assigneeKey === key) {
        form.assigneeLoading = false;
        form.refresh();
      }
    }
  };
  form.assigneeRequest = request();
  return form.assigneeRequest;
}

function requiresService(reason) {
  return [true, "true", 1, "1"].includes(reason?.needs_service_type);
}

function buildClose() {
  const form = setupForm("close");
  addWorkTarget(form, "pending");
  addHeading(form, "关单选项");
  addProductCascade(form, "close");
  const flow = selectList("lookup_flow", state.meta.form_rules?.close?.flow_types || {}, "读取原单后显示");
  flow.disabled = true;
  addControl(form, "lookup_flow", "流转类型", {input: flow});
  addChoice(form, "subtype", "细分类型", "subtype", {
    depends: ["lookup_flow"], enabled: () => Boolean(form.closeInfo?.can_close && form.value("lookup_flow")),
    params: () => ({flow_type: form.value("lookup_flow"), handling_result: "2"}),
  });
  addChoice(form, "method", "处理方式", "method", {
    depends: ["subtype"], enabled: () => Boolean(form.id("subtype")),
    params: () => ({subtype_id: form.id("subtype"), handling_result: "2", node_code: form.closeInfo?.node_code || ""}),
  });
  addChoice(form, "function_point", "功能点", "function-point", {
    depends: ["module", "method"], enabled: () => Boolean(form.selection("module")?.moduleId),
    params: () => ({module_id: form.selection("module")?.moduleId || ""}),
  });
  addChoice(form, "problem_type", "问题分类", "problem-type", {
    depends: ["product", "method"], enabled: () => Boolean(form.id("product")), params: () => ({product_id: form.id("product")}),
  });
  addChoice(form, "problem_detail", "问题分类明细", "problem-detail", {
    depends: ["problem_type"], enabled: () => Boolean(form.id("problem_type")), params: () => ({problem_type_id: form.id("problem_type")}),
  });
  addChoice(form, "reason", "关单原因", "close-reason", {depends: ["method"]});
  addChoice(form, "service_type", "专业服务类型", "close-service", {
    depends: ["product", "reason"], enabled: () => Boolean(form.id("product")), params: () => ({product_id: form.id("product")}),
  });
  addControl(form, "work_days", "工作量（人天）", {type: "number"});
  form.controls.work_days.step = "any";
  form.controls.work_days.min = "0";
  addChoice(form, "service_item", "服务项目", "close-service-item", {
    depends: ["number", "view", "method"],
    params: () => ({number: form.value("number"), view: form.value("view")}),
  });
  addControl(form, "deduct_amount", "本次使用次数", {type: "number"});
  form.controls.deduct_amount.step = "any";
  form.controls.deduct_amount.min = "0";
  addControl(form, "opinion", "处理说明", {full: true, type: "textarea", maxLength: 2000});
  addControl(form, "delay_reason", "延时说明", {full: true, type: "textarea", maxLength: 2000});
  form.update = () => {
    updateWorkTarget(form);
    showFormFields(form, ["reason", "function_point", "problem_type", "problem_detail", "opinion", "service_type",
      "work_days", "service_item", "deduct_amount", "delay_reason"], form.closeInfo?.visible_fields);
  };
  form.onChange = (key) => {
    if (key === "service_item") form.controls.deduct_amount.value = "";
    if (key === "reason") form.controls.work_days.value = "";
    if (form.closeInfo?.can_close && CLOSE_CONTEXT_KEYS.includes(key)) {
      queueMicrotask(() => readCloseContext(form).catch((error) => notice(error.message, true)));
    }
  };
  form.refresh();
  return form;
}

function readCloseContext(form, refresh = false) {
  const number = form.value("number");
  const view = form.value("view");
  if (!number) return Promise.resolve();
  const selection = Object.fromEntries(CLOSE_CONTEXT_KEYS.map((key) => [key, form.id(key)]));
  const values = {number, view, ...selection, options: true};
  const key = JSON.stringify([form.operator.value, values]);
  if (!refresh && form.closeKey === key && form.closeRequest) return form.closeRequest;
  form.closeKey = key;
  form.closeRequest = formQuery(form, {command: "close-defaults", ...values}, false).then(({result}) => {
    if (form.closeKey !== key || form.value("number") !== number || form.value("view") !== view) return;
    form.closeInfo = result;
    if (result.flow_type && form.controls.lookup_flow.value !== result.flow_type) {
      form.controls.lookup_flow.value = result.flow_type;
      form.changed("lookup_flow");
    }
    applyChoiceDefaults(form, ["subtype", "method", "service_type"], result.defaults);
    const opinion = form.controls.opinion;
    const template = result.defaults?.opinion || "";
    if (!opinion.value.trim() || opinion.value === form.opinionTemplate) opinion.value = template;
    form.opinionTemplate = template;
    form.refresh();
  }).catch((error) => {
    if (form.closeKey !== key) return;
    form.closeRequest = null;
    if (selection.reason && error.message.includes("未配置专业服务类型")) form.choices.reason.select(null);
    throw error;
  });
  return form.closeRequest;
}

async function lookupOptions(form, detail) {
  form.context = detail;
  const product = detail.product || detail.customer_product;
  const version = detail.version || detail.customer_version;
  const module = detail.module || detail.customer_module;
  const summary = [detail.number, product, version, module, detail.status].filter(Boolean).join(" · ");
  form.note.textContent = summary;
  form.note.hidden = false;
  if (form.controls.lookup_flow) {
    await readCloseContext(form, true);
    if (form.context !== detail) return;
    if (form.closeInfo && !form.closeInfo.can_close) {
      form.note.textContent = `${summary}。${form.closeInfo.unavailable_reason || CLOSE_UNAVAILABLE}。`;
    }
    return;
  }
  if (form.chosen("product")) return;
  const initialRevision = form.revision;
  const {result: original} = await formQuery(form, {command: "transfer-defaults", number: detail.number, view: form.value("view")}, false);
  if (initialRevision !== form.revision) return;
  if (original.product) {
    form.choices.product.select(original.product);
    if (original.version) form.choices.version.select(original.version);
    return;
  }
  const levels = [["product", product], ["version", version]];
  for (const [key, label] of levels) {
    const choice = form.choices[key];
    if (!label || !choice.enabled()) return;
    const revision = form.revision;
    const {result} = await formQuery(form, {command: "options", kind: choice.kind, search: label, all: true, ...choice.params()}, false);
    if (revision !== form.revision) return;
    const exact = result.items.filter((item) => item.name === label);
    if (exact.length !== 1) {
      return;
    }
    choice.select(exact[0]);
  }
}

function fromDetail(action) {
  if (!state.detail?.result) return;
  const {view, result, operatorId} = state.detail;
  const form = forms[action];
  $("detail-dialog").close();
  form.operatorPinned = true;
  if (form.operator.value !== operatorId) {
    fillOperators(form.operator, state.session, operatorId, "选择操作账号");
    form.changed("operator");
  }
  form.controls.number.value = result.number;
  form.controls.view.value = view;
  form.changed("number");
  location.hash = action;
  route();
  lookupWorkTarget(form);
}

function requireChoice(form, key) {
  const choice = form.choices[key];
  const selected = form.selection(key);
  if (!selected) {
    choice?.button.focus();
    throw new Error(`请选择${choice?.label || key}。`);
  }
  return selected.id;
}

function validateForm(form) {
  const required = formRequirements(form);
  for (const key of required) {
    if (form.choices[key]) {
      requireChoice(form, key);
    } else if (!form.value(key) && !hasFieldDefault(form, key)) {
      const input = form.controls[key];
      input?.focus();
      const caption = input?.closest(".field")?.querySelector(".field-caption")?.textContent.replace(" *", "");
      throw new Error(`请填写${caption || key}。`);
    }
  }
  for (const [key, label] of [["work_days", "工作量"], ["deduct_amount", "本次使用次数"]]) {
    if (required.has(key) && !(Number(form.value(key)) > 0)) throw new Error(`${label}须为正数。`);
  }
}

function operationValues(form) {
  validateForm(form);
  if (form.action === "create") {
    const values = {};
    for (const [key, choice] of Object.entries(form.choices)) {
      if (!choice.wrapper.hidden && choice.value) values[key] = key === "project" ? choice.value.name : choice.value.id;
    }
    for (const [key, input] of Object.entries(form.controls)) {
      if (input.type === "checkbox") {
        if (input.checked) values[key] = "1";
      } else if (!input.closest(".field")?.hidden && form.value(key)) {
        values[key] = form.value(key);
      }
    }
    return values;
  }

  const values = {number: form.value("number"), view: form.value("view"), claim: form.controls.claim.checked};
  if (form.action === "transfer") {
    return {...values, product_id: requireChoice(form, "product"), version_id: requireChoice(form, "version"),
      module: requireChoice(form, "module"), assignee: requireChoice(form, "assignee"), reason: form.value("reason")};
  }
  for (const key of ["subtype", "method", "reason", "function_point", "problem_type", "problem_detail", "service_type", "service_item"]) {
    if (!form.choices[key].wrapper.hidden && form.id(key)) values[key] = form.id(key);
  }
  for (const key of ["work_days", "deduct_amount", "delay_reason"]) {
    if (!form.controls[key].closest(".field").hidden && form.value(key)) values[key] = form.value(key);
  }
  return {...values, opinion: form.value("opinion")};
}

async function openPreview(form) {
  const operatorId = form.operator.value;
  if (!ensureFormOperator(form)) return;
  if (form.submit.disabled) return;
  form.operatorPinned = true;
  notice();
  form.submit.disabled = true;
  form.submit.textContent = "正在预览…";
  try {
    if (!state.meta.form_rules?.[form.action]) throw new Error("当前 CLI 未提供工单表单规则，请使用最新版发布包。");
    if (form.action === "create") await loadCreateContext(form);
    if (form.action === "transfer") await loadTransferAssignee(form);
    if (form.action === "close" && form.value("number")) {
      await readCloseContext(form);
      if (!form.closeInfo?.can_close) throw new Error(`${form.closeInfo?.unavailable_reason || CLOSE_UNAVAILABLE}。`);
    }
    if (form.operator.value !== operatorId) throw new Error("操作账号已变化，请重新预览。");
    if (state.page !== form.action) return;
    const values = operationValues(form);
    if (form.action === "close" && form.closeInfo?.final_step !== true) {
      throw new Error("当前选择尚未匹配到 KSM 的最终关单环节。");
    }
    const revision = form.revision;
    const {result, preview_id, operator} = await cli("/api/preview", {action: form.action, values, operator_id: operatorId});
    if (revision !== form.revision || state.page !== form.action) {
      notice("表单已更新，请重新预览当前内容。");
      return;
    }
    state.preview = {id: preview_id, form, revision};
    $("confirm-title").textContent = `确认${PAGE_NAMES[form.action]}`;
    const target = form.action === "transfer" ? "目标" : "";
    const fields = [
      ["操作账号", operator ? form.operator.selectedOptions[0]?.textContent || operator.name : "原有授权"],
      ["工单编号", result.number], ["主题", result.subject], ["客户", result.customer],
      [`${target}产品`, result.product || form.chosen("product")?.name], [`${target}版本`, result.version || form.chosen("version")?.name],
      [`${target}模块`, result.module || form.chosen("module")?.name], ["目标处理人", result.assignee || form.chosen("assignee")?.name],
      ["流转类型", result.flow_type], ["处理意见", form.chosen("handling_result")?.name],
      ["关单原因", result.close_reason], ["细分类型", result.subtype || form.chosen("subtype")?.name],
      ["处理方式", result.method || form.chosen("method")?.name], ["问题分类", result.problem_type], ["工单状态", result.status],
      ["问题分类明细", result.problem_detail], ["功能点", form.choices.function_point?.value?.name],
      ["专业服务类型", values.service_type ? form.chosen("service_type")?.name : ""], ["工作量（人天）", values.work_days],
      ["服务项目", result.service_item], ["本次使用次数", result.deduct_amount], ["延时说明", values.delay_reason],
      ["说明", values.reason && form.action === "transfer" ? values.reason : values.opinion || values.description],
    ];
    facts($("confirm-fields"), fields);
    $("confirm-message").textContent = preview_id ? "请核对工单和选项。确认后将向云客服提交一次。" : "工单已处理完成。";
    $("apply-preview").hidden = !preview_id;
    $("apply-preview").disabled = false;
    openDialog("confirm-dialog");
  } catch (error) {
    notice(error.message, true);
  } finally {
    form.submit.disabled = false;
    form.submit.textContent = "预览操作";
  }
}

async function applyPreview() {
  if (state.applying || !state.preview?.id) return;
  const preview = state.preview;
  if (preview.form.revision !== preview.revision) {
    $("confirm-message").textContent = "表单内容已变化，请重新预览。";
    $("apply-preview").disabled = true;
    return;
  }
  state.preview = null;
  state.applying = true;
  $("apply-preview").disabled = true;
  $("confirm-message").textContent = "正在提交并核对回执…";
  try {
    const {result} = await cli("/api/apply", {preview_id: preview.id});
    $("confirm-dialog").close();
    const number = result.number ? ` ${result.number}` : "";
    notice(result.submitted ? `${PAGE_NAMES[preview.form.action]}成功${number}。` : `云客服已返回工单${number}的当前状态。`);
    if (result.submitted && preview.form.action === "create") {
      const operatorId = preview.form.operator.value;
      preview.form.root.reset();
      preview.form.operator.value = operatorId;
      for (const field of Object.values(preview.form.choices)) if (field.value) field.select(null);
      preview.form.refresh();
    }
  } catch (error) {
    $("confirm-message").textContent = error.message;
    notice(error.message, true);
  } finally {
    state.applying = false;
  }
}

function optionParameters() {
  const kind = $("option-kind").value;
  const config = state.meta.options[kind];
  const grid = $("option-parameters");
  grid.replaceChildren();
  for (const key of config.fields) {
    let input;
    if (key === "view") input = selectList(key, state.meta.views);
    else if (key === "flow_type") input = selectList(key, {"0": "0", ...state.meta.form_rules?.close?.flow_types});
    else if (key === "handling_result") input = selectList(key, {"0": "不予处理", "1": "处理", "2": "处理完成"});
    else input = formInput(key, "text", state.meta.fields[key]);
    if (key === "view") input.value = "available";
    if (key === "flow_type") input.value = "4";
    if (key === "handling_result") input.value = "1";
    grid.append(labeledField(state.meta.fields[key] || key, input));
  }
  $("option-results").hidden = true;
  state.optionQuery = null;
}

function renderOptionTable(result, query) {
  const items = result.items || [];
  $("option-results").hidden = false;
  $("option-count").textContent = result.total == null ? `本页 ${items.length} 项` : `共 ${result.total} 项`;
  if (!items.length) {
    $("option-table").replaceChildren(node("p", "没有匹配的选项。", "dialog-placeholder"));
  } else {
    const table = node("table");
    const head = node("thead");
    const headers = node("tr");
    for (const text of ["名称", "标识", "关联标识"]) headers.append(node("th", text));
    head.append(headers);
    const body = node("tbody");
    for (const item of items) {
      const row = node("tr");
      const label = node("td", item.name || "—");
      const id = node("td");
      id.append(node("code", item.id, "muted-code"));
      row.append(label, id, node("td", item.mid || item.moduleId || item.productId || "—", "muted-code"));
      body.append(row);
    }
    table.append(head, body);
    $("option-table").replaceChildren(table);
  }
  $("option-pages").hidden = query.payload.all || (!items.length && result.page === 1);
  $("option-page").textContent = `第 ${result.page} 页`;
  $("option-prev").disabled = result.page <= 1;
  $("option-next").disabled = !pickerNext(result, query.pageSize);
}

async function explorerPage(page) {
  const query = state.optionQuery;
  if (!query) return;
  query.page = page;
  const revision = ++query.revision;
  $("option-results").hidden = false;
  $("option-count").textContent = "读取中…";
  $("option-pages").hidden = true;
  $("option-table").replaceChildren(node("p", "正在读取选项…", "dialog-placeholder"));
  try {
    const {result} = await cli("/api/cli", {...query.payload, page});
    if (query !== state.optionQuery || revision !== query.revision) return;
    if (page === 1 && result.items.length) query.pageSize = result.items.length;
    renderOptionTable(result, query);
  } catch (error) {
    if (query !== state.optionQuery || revision !== query.revision) return;
    $("option-count").textContent = "";
    $("option-table").replaceChildren(node("p", error.message, "dialog-placeholder"));
  }
}

function route() {
  const candidate = location.hash.slice(1);
  const next = Object.hasOwn(PAGE_NAMES, candidate) ? candidate : "tickets";
  const previous = state.page;
  state.page = next;
  const list = state.lists[next];
  for (const [key, label] of Object.entries(PAGE_NAMES)) {
    if (key !== "my-feedback") $(`page-${key}`).hidden = key === "tickets" ? !list : key !== next;
    const link = $("navigation").querySelector(`[data-page="${key}"]`);
    if (key === next) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    if (key === next) $("breadcrumb").textContent = label;
  }
  $("cli-inspector").hidden = next === "authorizations";
  if (list && state.meta) renderViewTabs(list);
  if (previous !== next) {
    state.receiptScope += 1;
    resetReceipt();
    notice();
    if (list) loadTickets(1);
    if (next === "create") loadCreateContext(forms.create, true).catch((error) => notice(error.message, true));
    if (next === "authorizations" && state.session.version !== undefined) {
      refreshSession().then(pollLogin).catch((error) => notice(error.message, true));
    }
  }
}

function renderViewTabs(list) {
  const myFeedback = state.page === "my-feedback";
  const feedbackViews = state.meta.feedback_views;
  const views = Object.entries(state.meta.views).filter(([key]) => Object.hasOwn(feedbackViews, key) === myFeedback);
  $("tickets-title").textContent = myFeedback ? "我的反馈" : "客户工单";
  $("ticket-number").value = list.number;
  renderListOperator(list);
  $("views").replaceChildren(...views.map(([key, label]) => {
    const tab = button(feedbackViews[key] || VIEW_NAMES[key] || label, "view-tab");
    tab.setAttribute("aria-label", label);
    tab.setAttribute("aria-pressed", (key === list.view).toString());
    tab.addEventListener("click", () => {
      list.view = key;
      list.number = $("ticket-number").value.trim();
      for (const item of $("views").children) item.setAttribute("aria-pressed", (item === tab).toString());
      loadTickets(1);
    });
    return tab;
  }));
}

function setupNavigation() {
  const kinds = $("option-kind");
  for (const [value, config] of Object.entries(state.meta.options)) {
    const option = node("option", config.label);
    option.value = value;
    kinds.append(option);
  }
  kinds.value = "product";
  optionParameters();
  route();
}

$("web-logout").addEventListener("click", async () => {
  try { await request("/api/web/logout", {}); location.reload(); }
  catch (error) { notice(error.message, true); }
});
$("authorization-check-all").addEventListener("click", checkAuthorizations);
$("authorization-add").addEventListener("click", () => startLogin());
$("retry-scan").addEventListener("click", () => startLogin(state.scanTarget));
$("cancel-session").addEventListener("click", async () => {
  try { await updateSession("cancel"); }
  catch (error) { $("scan-message").textContent = error.message; }
});
$("ticket-operator").addEventListener("change", (event) => {
  const list = state.lists[state.page];
  list.operatorId = event.currentTarget.value || null;
  list.number = $("ticket-number").value.trim();
  renderListOperator(list);
  loadTickets(1);
});
$("ticket-search").addEventListener("submit", (event) => {
  event.preventDefault();
  state.lists[state.page].number = $("ticket-number").value.trim();
  loadTickets(1);
});
$("ticket-prev").addEventListener("click", () => loadTickets(Math.max(1, state.lists[state.page].page - 1)));
$("ticket-next").addEventListener("click", () => loadTickets(state.lists[state.page].page + 1));
$("detail-transfer").addEventListener("click", () => fromDetail("transfer"));
$("detail-close").addEventListener("click", () => fromDetail("close"));
$("picker-search").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!state.picker) return;
  state.picker.search = $("picker-keyword").value.trim();
  loadPicker(1);
});
$("picker-prev").addEventListener("click", () => { if (state.picker) loadPicker(Math.max(1, state.picker.page - 1)); });
$("picker-next").addEventListener("click", () => { if (state.picker) loadPicker(state.picker.page + 1); });
$("picker-dialog").addEventListener("close", () => { state.picker = null; });
$("apply-preview").addEventListener("click", applyPreview);
$("confirm-dialog").addEventListener("cancel", (event) => { if (state.applying) event.preventDefault(); });
$("confirm-dialog").addEventListener("close", () => { state.preview = null; });
$("option-kind").addEventListener("change", optionParameters);
$("options-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (state.session.phase !== "ready") { openAuthorizations(); return; }
  const values = Object.fromEntries(new FormData(event.currentTarget));
  const payload = {command: "options", ...values, all: Boolean(values.all)};
  state.optionQuery = {payload, page: 1, pageSize: 10, revision: 0};
  explorerPage(1);
});
$("option-prev").addEventListener("click", () => { if (state.optionQuery) explorerPage(Math.max(1, state.optionQuery.page - 1)); });
$("option-next").addEventListener("click", () => { if (state.optionQuery) explorerPage(state.optionQuery.page + 1); });
async function copyCliText(text, message) {
  try {
    await navigator.clipboard.writeText(text);
    notice(message);
  } catch {
    notice("无法使用剪贴板，可在回执栏选取文本复制。", true);
  }
}
$("copy-command").addEventListener("click", () => copyCliText($("trace-command").textContent, "已复制完整执行命令。"));
$("copy-receipt").addEventListener("click", () => copyCliText(JSON.stringify(state.receipt, null, 2), "已复制 CLI JSON 回执。"));
for (const close of document.querySelectorAll("[data-dismiss]")) {
  close.addEventListener("click", () => {
    const dialog = close.closest("dialog");
    if (dialog.id !== "confirm-dialog" || !state.applying) dialog.close();
  });
}
window.addEventListener("hashchange", route);

async function start() {
  try {
    state.meta = await request("/api/meta");
    if (state.meta.web_login) {
      $("web-logout").hidden = false;
      $("workbench-mode").textContent = "服务器工作台";
    }
    forms.create = buildCreate();
    forms.transfer = buildTransfer();
    forms.close = buildClose();
    setupNavigation();
    if (state.meta.session.phase === "unknown") {
      try { await updateSession("check"); }
      catch (error) {
        renderSession(state.meta.session);
        notice(error.message, true);
      }
    } else {
      renderSession(state.meta.session);
    }
    pollLogin();
  } catch (error) {
    emptyState("工作台启动失败", error.message);
    notice(error.message, true);
  }
}

start();
