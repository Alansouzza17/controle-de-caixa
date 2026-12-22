let uploadedName = null;
let documentId = null;
let documentType = null;
let rawOcr = "";
let documentReview = null;
let editingReportId = null;
const $ = s => document.querySelector(s);
const API_BASE_URL = String(window.API_BASE_URL || "").replace(/\/+$/, "");
const apiUrl = path => `${API_BASE_URL}${path}`;
const uploadHint = $(".upload small");
if (uploadHint) uploadHint.textContent = `JPG, PNG ou WEBP · até ${(window.MAX_UPLOAD_BYTES || 15 * 1024 * 1024) / 1024 / 1024} MB`;
const apiFetch = (path, options = {}) => {
  const headers = {...(options.headers || {})};
  const token = sessionStorage.getItem("app_access_token");
  if (token) headers.Authorization = `Bearer ${token}`;
  return fetch(apiUrl(path), {...options, headers});
};
$("#connectionStatus").textContent = (API_BASE_URL || window.AUTH_REQUIRED) ? "● Servidor online" : "● Servidor local";

if (API_BASE_URL || window.AUTH_REQUIRED) {
  const dialog = $("#authDialog");
  dialog.showModal();
  $("#authForm").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const credentials = Object.fromEntries(new FormData(form).entries());
    $("#authStatus").textContent = "Validando acesso…";
    try {
      const response = await fetch(apiUrl("/api/auth/session"), {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(credentials)});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Não foi possível autenticar");
      sessionStorage.setItem("app_access_token", result.access_token);
      form.reset();
      dialog.close();
      $("#connectionStatus").textContent = "● Conectado ao servidor online";
      loadDashboard(); loadReports(); loadDeposits();
    } catch (error) { $("#authStatus").textContent = error.message; }
  });
  const cached = sessionStorage.getItem("app_access_token");
  if (cached) {
    fetch(apiUrl("/api/auth/session"), {method:"POST",headers:{Authorization:`Bearer ${cached}`}}).then(response => {
      if (response.ok) { dialog.close(); loadDashboard(); }
      else sessionStorage.removeItem("app_access_token");
    }).catch(() => sessionStorage.removeItem("app_access_token"));
  }
}
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const parseNumber = value => value.includes(",") ? Number(value.replace(/\./g, "").replace(",", ".")) : Number(value);

document.querySelectorAll(".tab").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach(item => item.classList.toggle("active", item === button));
  document.querySelectorAll("main > section.panel").forEach(panel => panel.classList.toggle("hidden", panel.id !== button.dataset.tab));
  if (button.dataset.tab === "dashboard") loadDashboard();
  if (button.dataset.tab === "historico") loadReports();
  if (button.dataset.tab === "depositos") { loadDeposits(); loadReportOptions(); }
  if (button.dataset.tab === "relatorios") loadMonthly();
}));

$("#photo").addEventListener("change", async event => {
  const file = event.target.files[0];
  if (!file) return;
  const typeChoice = $("#documentType").value;
  resetDocument();
  const maxBytes = window.MAX_UPLOAD_BYTES || 15 * 1024 * 1024;
  if (file.size > maxBytes) {
    $("#uploadStatus").textContent = `Imagem maior que ${maxBytes / 1024 / 1024} MB.`;
    return;
  }
  $("#uploadStatus").textContent = "Enviando imagem para análise…";
  const form = new FormData();
  form.append("file", file);
  if (typeChoice !== "unknown") form.append("document_type", typeChoice);
  try {
    const response = await apiFetch("/api/documents/process", {method:"POST", body:form});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Falha no processamento");
    uploadedName = result.filename;
    documentId = null;
    documentReview = result.review;
    documentType = result.document_type;
    rawOcr = result.raw_ocr || "";
    $("#rawOcr").textContent = rawOcr || "Não foi possível reconhecer texto automaticamente.";
    $("#uploadStatus").textContent = `${result.status}\nTipo identificado: ${documentType}. Confira os campos antes de salvar.`;
    $("#documentType").value = documentType;
    $("#cancelDocument").disabled = false;
    prefillFields(result.extracted || {}, result.confidence || {});
    renderFieldReview(result.confidence || {}, result.field_meta || {});
    if (Array.isArray(result.extracted.ticket_candidates) && result.extracted.ticket_candidates.length) {
      $("#tickets").value = result.extracted.ticket_candidates.map(ticket => `${ticket.ticket_number};${ticket.movement_type}`).join("\n");
    }
    if (documentType === "deposit_receipt") {
      const depositForm = $("#depositForm");
      for (const key of ["bank", "deposit_date", "deposit_time", "amount", "authentication_number", "operation_id", "agency_account", "cash_note_count"]) {
        if (result.extracted[key] !== undefined && depositForm.elements[key]) depositForm.elements[key].value = key === "deposit_date" ? normalizeDateInput(result.extracted[key]) : result.extracted[key];
      }
      $("#depositDocumentHint").textContent = "Comprovante analisado. Revise e confirme ao salvar.";
      switchTab("depositos");
    } else if (["returned_tickets","exchanged_tickets","rescheduled_tickets","courtesies"].includes(documentType)) {
      const movementTypes = {returned_tickets:"Devolvido",exchanged_tickets:"Trocado",rescheduled_tickets:"Remarcado",courtesies:"Cortesia emitida"};
      $("#ticketDocType").value = movementTypes[documentType];
      $("#ticketDocDate").value = result.extracted.movement_date || "";
      if (Array.isArray(result.extracted.ticket_candidates)) {
        $("#ticketDocEntries").value = result.extracted.ticket_candidates.map(ticket => `${ticket.ticket_number};${ticket.movement_type}`).join("\n");
      }
      switchTab("bilhetes");
    }
  } catch (error) {
    $("#uploadStatus").textContent = "Erro: " + error.message;
  }
});

function prefillFields(values, confidence) {
  const form = $("#reportForm");
  for (const [key, value] of Object.entries(values)) {
    const input = form.elements[key];
    if (!input || value === null || value === undefined) continue;
    if (input.type === "date") input.value = normalizeDateInput(value);
    else input.value = value;
    const conf = confidence[key];
    if (conf !== null && conf !== undefined && conf < 0.75) input.classList.add("low-confidence");
    else input.classList.remove("low-confidence");
  }
}

function normalizeDateInput(value) {
  const text = String(value ?? "").trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  const match = text.match(/^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$/);
  return match ? `${match[3]}-${match[2].padStart(2,"0")}-${match[1].padStart(2,"0")}` : "";
}

function renderFieldReview(confidence, meta) {
  const rows = Object.entries(meta).map(([key, info]) => {
    const score = confidence[key];
    const label = key.replaceAll("_", " ");
    if (info.origin === "not_found") return `<li><b>${escapeHtml(label)}</b>: não identificado</li>`;
    if (score !== undefined && score < 0.75) return `<li><b>${escapeHtml(label)}</b>: baixa confiança (${Math.round(score * 100)}%)${info.evidence ? ` · “${escapeHtml(info.evidence)}”` : ""}</li>`;
    return info.evidence ? `<li><b>${escapeHtml(label)}</b>: ${escapeHtml(info.origin === "calculated" ? "calculado" : "evidência")}: “${escapeHtml(info.evidence)}”</li>` : "";
  }).filter(Boolean);
  $("#fieldReview").innerHTML = rows.length ? `<b>Conferência dos campos:</b><ul>${rows.join("")}</ul>` : "A extração não trouxe evidências por campo. Confira os valores manualmente.";
}

function switchTab(id) {
  const button = document.querySelector(`.tab[data-tab="${id}"]`);
  if (button) button.click();
}

$("#cancelDocument").addEventListener("click", async () => {
  if (documentId) {
    try {
      const response = await apiFetch(`/api/documents/${documentId}/cancel`, {method:"POST"});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Não foi possível cancelar");
    } catch (error) { $("#uploadStatus").textContent = error.message; return; }
  }
  resetDocument();
  $("#uploadStatus").textContent = "Análise descartada. A imagem temporária foi removida da tela.";
});

async function confirmDocumentReview() {
  if (!documentReview) return null;
  if (documentId) return documentId;
  const response = await apiFetch("/api/documents/confirm", {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(documentReview)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "Não foi possível confirmar os dados extraídos");
  documentId = result.document_id;
  return documentId;
}

$("#reportForm").addEventListener("submit", async event => {
  event.preventDefault();
  if (documentReview && documentType === "deposit_receipt") {
    $("#saveStatus").textContent = "Este é um comprovante. Registre-o na aba Depósitos para vinculá-lo a um fechamento.";
    return;
  }
  const form = event.target;
  const data = Object.fromEntries(new FormData(form).entries());
  const numericFields = ["cash","credit","debit","pix","card_total","total_sales","amount_to_deposit","deposit_amount",
    "tickets_sold_count","tickets_returned_count","tickets_exchanged_count","tickets_rescheduled_count","courtesies_count"];
  for (const key of numericFields) data[key] = data[key] === "" ? null : Number(data[key]);
  if (documentReview) {
    try { await confirmDocumentReview(); }
    catch (error) { $("#saveStatus").textContent = "Não foi possível confirmar a leitura: " + error.message; return; }
  }
  if (documentReview) {
    data.source_image = uploadedName;
    data.raw_ocr = null;
  } else if (!editingReportId) {
    data.source_image = null;
    data.raw_ocr = null;
  }
  data.other_totals = Object.fromEntries($("#otherTotals").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line => {
    const [label, value] = line.split(";").map(part => part.trim());
    return [label, value ? parseNumber(value) : null];
  }).filter(([label, value]) => label && Number.isFinite(value)));
  data.tickets = $("#tickets").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line => {
    const [ticket_number, movement_type, amount, related_ticket_number] = line.split(";").map(value => value.trim());
    let parsedAmount = null;
    if (amount) parsedAmount = parseNumber(amount);
    return {ticket_number, movement_type:movement_type || "Não classificado", amount:parsedAmount,
      related_ticket_number:related_ticket_number || null};
  });
  $("#saveStatus").textContent = "Salvando fechamento confirmado…";
  try {
    const response = await apiFetch(editingReportId ? `/api/reports/${editingReportId}` : "/api/reports", {
      method:editingReportId ? "PUT" : "POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Erro ao salvar");
    const savedId = result.id;
    const duplicates = result.possible_duplicate_tickets || [];
    $("#saveStatus").textContent = `Fechamento #${savedId} ${editingReportId ? "atualizado" : "salvo"}.` + (duplicates.length ? ` Atenção: ${duplicates.length} bilhete(s) também aparecem em documentos anteriores; confira a consulta.` : "");
    form.reset(); $("#tickets").value = ""; $("#otherTotals").value = ""; editingReportId = null;
    $("#saveReportButton").textContent = "Conferi — salvar fechamento"; $("#cancelEdit").classList.add("hidden"); resetDocument();
  } catch (error) { $("#saveStatus").textContent = "Não foi possível salvar: " + error.message; }
});

function resetDocument() {
  uploadedName = null; documentId = null; documentType = null; rawOcr = ""; documentReview = null;
  $("#photo").value = ""; $("#cancelDocument").disabled = true;
  $("#imagePreview").removeAttribute("src"); $("#imagePreview").classList.add("hidden");
  $("#rawOcr").textContent = "Ainda não há texto reconhecido.";
  $("#fieldReview").textContent = "";
  $("#documentType").value = "unknown";
  $("#depositDocumentHint").textContent = "Nenhum comprovante processado selecionado.";
}

function parseTicketLines(text, defaultType) {
  return text.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line => {
    const [ticket_number, movement_type, amount, related_ticket_number] = line.split(";").map(value => value.trim());
    return {ticket_number, movement_type:movement_type || defaultType,
      amount:amount ? parseNumber(amount) : null,
      related_ticket_number:related_ticket_number || null};
  });
}

$("#ticketDocumentForm").addEventListener("submit", async event => {
  event.preventDefault();
  if (!documentReview) { $("#ticketDocStatus").textContent = "Processe primeiro uma imagem de relatório de bilhetes."; return; }
  const tickets = parseTicketLines($("#ticketDocEntries").value, $("#ticketDocType").value);
  try {
    await confirmDocumentReview();
    const response = await apiFetch("/api/ticket-documents", {method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({document_id:documentId,operation_date:$("#ticketDocDate").value,movement_type:$("#ticketDocType").value,tickets})});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Não foi possível confirmar os bilhetes");
    $("#ticketDocStatus").textContent = `${result.ticket_count} bilhete(s) confirmados.` + (result.possible_duplicates.length ? ` Atenção: ${result.possible_duplicates.length} número(s) também aparecem em registros anteriores.` : "");
    resetDocument();
  } catch (error) { $("#ticketDocStatus").textContent = error.message; }
});

$("#clear").addEventListener("click", () => {
  $("#reportForm").reset(); $("#tickets").value = ""; $("#otherTotals").value = ""; editingReportId = null;
  $("#saveReportButton").textContent = "Conferi — salvar fechamento"; $("#cancelEdit").classList.add("hidden"); resetDocument();
  $("#saveStatus").textContent = "Formulário limpo. Campos reconhecidos devem ser revisados antes do salvamento.";
});

$("#cancelEdit").addEventListener("click", () => $("#clear").click());

$("#refreshDash").addEventListener("click", loadDashboard);
async function loadDashboard() {
  const query = new URLSearchParams();
  if ($("#dashStart").value) query.set("start_date", $("#dashStart").value);
  if ($("#dashEnd").value) query.set("end_date", $("#dashEnd").value);
  if ($("#dashDepositStatus").value) query.set("deposit_status", $("#dashDepositStatus").value);
  if ($("#dashMovementType").value) query.set("movement_type", $("#dashMovementType").value);
  try {
    const response = await apiFetch("/api/dashboard?" + query);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Erro ao carregar painel");
    const cards = [["Dinheiro",data.cash],["Crédito",data.credit],["Débito",data.debit],["PIX",data.pix],
      ["Total cartão",data.card_total],["Vendas",data.total_sales],
      ["Depósitos",data.deposited_total],["A depositar",data.expected_deposits],
      ["Bilhetes devolvidos",data.tickets_returned],["Bilhetes trocados",data.tickets_exchanged],
      ["Bilhetes remarcados",data.tickets_rescheduled],["Cortesias",data.courtesies]];
    $("#dashboardCards").innerHTML = cards.map(([label,value]) => `<article class="metric"><span>${escapeHtml(label)}</span><b>${typeof value === "number" && !label.startsWith("Bilhetes") && label !== "Cortesias" ? fmt(value) : escapeHtml(value ?? 0)}</b></article>`).join("");
    $("#pendingCount").textContent = data.pending_deposits;
    $("#divergenceCount").textContent = data.divergent_deposits;
    $("#ticketMovementCount").textContent = data.ticket_movements;
  } catch (error) { $("#dashboardCards").textContent = error.message; }
}

$("#loadReports").addEventListener("click", loadReports);
async function loadReports() {
  const query = new URLSearchParams();
  if ($("#historyStart").value) query.set("start_date", $("#historyStart").value);
  if ($("#historyEnd").value) query.set("end_date", $("#historyEnd").value);
  try {
    const response = await apiFetch("/api/reports?" + query);
    const rows = await response.json();
    if (!response.ok) throw new Error(rows.detail || "Falha ao carregar histórico");
    if (!rows.length) { $("#reports").textContent = "Nenhum fechamento encontrado nesse período."; return; }
    $("#reports").innerHTML = `<table><thead><tr><th>#</th><th>Data</th><th>Agência</th><th>Dinheiro</th><th>Crédito</th><th>Débito</th><th>PIX</th><th>A depositar</th><th>Depositado</th><th>Ações</th></tr></thead><tbody>${rows.map(row => `<tr><td>${row.id}</td><td>${escapeHtml(row.movement_date)}</td><td>${escapeHtml(row.agency_name || "—")}</td><td>${fmt(row.cash)}</td><td>${fmt(row.credit)}</td><td>${fmt(row.debit)}</td><td>${fmt(row.pix)}</td><td>${fmt(row.amount_to_deposit)}</td><td>${fmt(row.deposit_amount)}</td><td><button type="button" class="secondary" data-report-action="edit" data-report-id="${row.id}">Editar</button> <button type="button" class="secondary" data-report-action="delete" data-report-id="${row.id}">Excluir</button></td></tr>`).join("")}</tbody></table>`;
  } catch (error) { $("#reports").textContent = error.message; }
}

$("#reports").addEventListener("click", async event => {
  const button = event.target.closest("button[data-report-action]");
  if (!button) return;
  const id = Number(button.dataset.reportId);
  if (button.dataset.reportAction === "delete") {
    if (!confirm(`Excluir o fechamento #${id}? Os depósitos vinculados ficarão sem vínculo; bilhetes do fechamento serão removidos.`)) return;
    try {
      const response = await apiFetch(`/api/reports/${id}`, {method:"DELETE"});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Não foi possível excluir o fechamento");
      await loadReports(); await loadDashboard();
    } catch (error) { alert(error.message); }
    return;
  }
  try {
    const response = await apiFetch(`/api/reports/${id}`);
    const report = await response.json();
    if (!response.ok) throw new Error(report.detail || "Não foi possível carregar o fechamento");
    resetDocument();
    const form = $("#reportForm");
    for (const [key, value] of Object.entries(report)) {
      const field = form.elements[key];
      if (!field || value === null || value === undefined || ["tickets", "other_totals"].includes(key)) continue;
      field.value = field.type === "date" ? normalizeDateInput(value) : value;
    }
    $("#otherTotals").value = Object.entries(report.other_totals || {}).map(([key, value]) => `${key};${value}`).join("\n");
    $("#tickets").value = (report.tickets || []).map(ticket => [ticket.ticket_number,ticket.movement_type,ticket.amount ?? "",ticket.related_ticket_number ?? ""].join(";")).join("\n");
    editingReportId = id;
    $("#saveReportButton").textContent = `Salvar alterações do fechamento #${id}`;
    $("#cancelEdit").classList.remove("hidden");
    $("#saveStatus").textContent = `Editando fechamento #${id}.`;
    switchTab("novo");
  } catch (error) { alert(error.message); }
});

$("#loadMonthly").addEventListener("click", loadMonthly);
async function loadMonthly() {
  const query = new URLSearchParams();
  if ($("#monthlyYear").value) query.set("year", $("#monthlyYear").value);
  try {
    const response = await apiFetch("/api/reports/monthly?" + query); const rows = await response.json();
    if (!response.ok) throw new Error(rows.detail || "Falha ao carregar relatório mensal");
    $("#monthlyReports").innerHTML = rows.length ? `<table><thead><tr><th>Mês</th><th>Fechamentos</th><th>Dinheiro</th><th>Crédito</th><th>Débito</th><th>PIX</th><th>Vendas</th><th>A depositar</th></tr></thead><tbody>${rows.map(row => `<tr><td>${escapeHtml(row.month)}</td><td>${row.report_count}</td><td>${fmt(row.cash)}</td><td>${fmt(row.credit)}</td><td>${fmt(row.debit)}</td><td>${fmt(row.pix)}</td><td>${fmt(row.total_sales)}</td><td>${fmt(row.amount_to_deposit)}</td></tr>`).join("")}</tbody></table>` : "Nenhum fechamento encontrado.";
  } catch (error) { $("#monthlyReports").textContent = error.message; }
}

async function loadReportOptions() {
  try {
    const response = await apiFetch("/api/reports"); const rows = await response.json();
    $("#depositReport").innerHTML = `<option value="">Sem vínculo</option>` + rows.map(row => `<option value="${row.id}">#${row.id} · ${escapeHtml(row.movement_date)} · previsto ${fmt(row.amount_to_deposit)}</option>`).join("");
  } catch (_) { /* Mantém a opção sem vínculo disponível. */ }
}

$("#depositForm").addEventListener("submit", async event => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target).entries());
  data.report_id = data.report_id ? Number(data.report_id) : null;
  try {
    data.document_id = documentType === "deposit_receipt" ? await confirmDocumentReview() : null;
  } catch (error) { $("#depositStatus").textContent = "Não foi possível confirmar a leitura: " + error.message; return; }
  data.amount = Number(data.amount);
  data.cash_note_count = data.cash_note_count ? Number(data.cash_note_count) : null;
  try {
    const response = await apiFetch("/api/deposits", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Não foi possível salvar o depósito");
    $("#depositStatus").textContent = `Depósito #${result.id} registrado.`;
    event.target.reset(); resetDocument(); await loadDeposits(); await loadDashboard();
  } catch (error) { $("#depositStatus").textContent = error.message; }
});

$("#loadDeposits").addEventListener("click", loadDeposits);
$("#depositFilter").addEventListener("change", loadDeposits);
async function loadDeposits() {
  try {
    const response = await apiFetch("/api/deposits"); const rows = await response.json();
    const status = $("#depositFilter").value;
    const filtered = status ? rows.filter(row => row.reconciliation_status === status) : rows;
    if (!filtered.length) { $("#depositsList").textContent = "Nenhum depósito registrado."; return; }
    $("#depositsList").innerHTML = `<table><thead><tr><th>Data</th><th>Banco</th><th>Fechamento</th><th>Previsto</th><th>Depositado</th><th>Diferença</th><th>Situação</th></tr></thead><tbody>${filtered.map(row => `<tr><td>${escapeHtml(row.deposit_date || "—")}</td><td>${escapeHtml(row.bank || "—")}</td><td>${row.report_id ? `#${row.report_id}` : "—"}</td><td>${fmt(row.amount_to_deposit)}</td><td>${fmt(row.amount)}</td><td>${fmt(row.difference)}</td><td>${escapeHtml(row.reconciliation_status)}</td></tr>`).join("")}</tbody></table>`;
  } catch (error) { $("#depositsList").textContent = error.message; }
}

$("#searchTicket").addEventListener("click", searchTicket);
$("#ticketSearch").addEventListener("keydown", event => { if (event.key === "Enter") searchTicket(); });
async function searchTicket() {
  const number = $("#ticketSearch").value.trim(); if (!number) return;
  try {
    const response = await apiFetch("/api/tickets/" + encodeURIComponent(number)); const rows = await response.json();
    if (!response.ok) throw new Error(rows.detail || "Falha na busca");
    $("#ticketResults").innerHTML = rows.length ? rows.map(row => `<div class="result"><b>${escapeHtml(row.ticket_number)}</b> · ${escapeHtml(row.movement_type)}${row.amount == null ? "" : ` · ${fmt(row.amount)}`}<br><span class="muted">${row.report_id ? `Fechamento #${row.report_id}` : "Documento de bilhetes"} · ${escapeHtml(row.movement_date || "Data não identificada")}${row.document_filename ? ` · ${escapeHtml(row.document_filename)}` : ""}${row.related_ticket_number ? ` · relacionado a ${escapeHtml(row.related_ticket_number)}` : ""}</span>${row.observations ? `<p>${escapeHtml(row.observations)}</p>` : ""}</div>`).join("") : "<p class='muted'>Nenhuma movimentação encontrada para esse número.</p>";
  } catch (error) { $("#ticketResults").textContent = error.message; }
}

function fmt(value) { return value == null ? "—" : Number(value).toLocaleString("pt-BR",{style:"currency",currency:"BRL"}); }
function updateExportLink() {
  const query = new URLSearchParams();
  if ($("#exportStart").value) query.set("start_date", $("#exportStart").value);
  if ($("#exportEnd").value) query.set("end_date", $("#exportEnd").value);
  const suffix = query.size ? `?${query}` : "";
  $("#exportCsv").href = apiUrl("/api/reports/export.csv" + suffix);
  $("#exportHistoryCsv").href = apiUrl("/api/reports/export.csv");
  $("#exportTicketsCsv").href = apiUrl("/api/tickets/export.csv" + suffix);
  $("#exportXlsx").href = apiUrl("/api/reports/export.xlsx" + suffix);
}
$("#exportStart").addEventListener("change", updateExportLink);
$("#exportEnd").addEventListener("change", updateExportLink);
for (const selector of ["#exportHistoryCsv", "#exportCsv", "#exportTicketsCsv", "#exportXlsx"]) {
  $(selector).addEventListener("click", async event => {
    if (!API_BASE_URL && !window.AUTH_REQUIRED) return;
    event.preventDefault();
    const link = event.currentTarget;
    try {
      const target = new URL(link.href);
      const response = await apiFetch(target.pathname + target.search);
      if (!response.ok) throw new Error("Não foi possível baixar o relatório.");
      const download = document.createElement("a"); download.href = URL.createObjectURL(await response.blob());
      download.download = response.headers.get("content-disposition")?.match(/filename=([^;]+)/i)?.[1]?.replaceAll('"', "") || "relatorio";
      download.click(); setTimeout(() => URL.revokeObjectURL(download.href), 1000);
    } catch (error) { $("#backupStatus").textContent = error.message; }
  });
}
$("#printReports").addEventListener("click", () => { switchTab("historico"); setTimeout(() => window.print(), 100); });
$("#createBackup").addEventListener("click", async () => {
  $("#backupStatus").textContent = "Preparando cópia para download…";
  try {
    const response = await apiFetch("/api/backup", {method:"POST"});
    if (!response.ok) { const message = await response.json(); throw new Error(message.detail || "Falha ao criar backup"); }
    const blob = await response.blob();
    const name = response.headers.get("content-disposition")?.match(/filename=([^;]+)/i)?.[1] || "backup_controle_caixa.zip";
    const link = document.createElement("a"); link.href = URL.createObjectURL(blob); link.download = name.replaceAll('"', ""); link.click(); URL.revokeObjectURL(link.href);
    $("#backupStatus").textContent = "Backup enviado para download.";
  } catch (error) { $("#backupStatus").textContent = error.message; }
});

updateExportLink();
if (!API_BASE_URL && !window.AUTH_REQUIRED) loadDashboard();
