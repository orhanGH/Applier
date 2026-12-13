"use strict";

const $ = id => document.getElementById(id);
let jobs = [], selected, csrf, activeMetric = "active", toastTimer, detailRequest = 0, openEditorJob, editorSection;
const labels = {
  DISCOVERED:"Discovered", TAILORED:"Tailored", REVIEW_REQUIRED:"Review required",
  AUTOFILL_APPROVED:"Autofill approved", AUTOFILL_IN_PROGRESS:"Autofill in progress",
  AWAITING_MANUAL_SUBMISSION:"Ready for manual submission", SUBMISSION_PENDING:"Confirmation pending",
  APPLIED:"Applied", ALREADY_APPLIED:"Previously submitted", INTERVIEW:"Interview", REJECTED:"Rejected",
  OFFER:"Offer received", WITHDRAWN:"Withdrawn", ARCHIVED:"Archived"
};
const editable = new Set(["TAILORED", "AWAITING_APPROVAL", "APPROVED"]);
const answerSources = {candidate_default:"Candidate default", employer_specific:"Employer-specific answer",
  manually_edited:"Manually edited", unresolved:"Unresolved"};
const groups = {
  active:"Job Opportunities", applied:"Applied",
  interviews:"Interviews", rejected:"Rejected", archived:"Archived"
};
const outcomes = ["Awaiting response", "Interview invitation", "Interview completed", "Rejected",
  "Offer received", "Withdrawn"];

function node(tag, value = "", className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function button(name, handler, className = "secondary") {
  const control = node("button", name, className);
  control.type = "button";
  control.addEventListener("click", handler);
  return control;
}

function link(name, url) {
  const control = node("a", name);
  control.href = url;
  control.target = "_blank";
  control.rel = "noopener noreferrer";
  return control;
}

function status(stage) {
  const tag = node("span", labels[stage] || (stage || "Unknown").replaceAll("_", " "), "tag");
  if (["APPLIED", "INTERVIEW", "AUTOFILL_APPROVED"].includes(stage)) tag.dataset.tone = "green";
  if (["REVIEW_REQUIRED", "SUBMISSION_PENDING", "AWAITING_MANUAL_SUBMISSION"].includes(stage)) tag.dataset.tone = "amber";
  return tag;
}

function message(value, undo) {
  clearTimeout(toastTimer);
  $("toast").replaceChildren(node("span", value));
  if (undo) $("toast").append(button("Undo", undo));
  $("toast").hidden = false;
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, undo ? 20000 : 6500);
}

async function request(path, payload) {
  const options = payload ? {method:"POST", headers:{"Content-Type":"application/json","X-Applier-CSRF":csrf}, body:JSON.stringify(payload)} : {};
  let response, result;
  try {
    response = await fetch(path, {...options, signal:AbortSignal.timeout(20000)});
    result = await response.json();
  } catch {
    throw new Error("The dashboard did not return a response. Refresh the application before retrying.");
  }
  if (!response.ok) {
    const error = new Error(response.status === 403 && payload
      ? "The dashboard session expired or blocked this request. Reload this tab and review again."
      : (result.error || "Dashboard request failed."));
    error.fields = result.fields || [];
    throw error;
  }
  return result;
}

function sortedJobs(rows) {
  const sort = $("sort").value;
  return [...rows].sort((a,b) => sort === "company" ? (a.company || "").localeCompare(b.company || "") :
    sort === "recent" ? Number(b.id.slice(4)) - Number(a.id.slice(4)) : (b.fit_score ?? 0) - (a.fit_score ?? 0));
}

function viewCategory(category) {
  return ["opportunities", "ready"].includes(category) ? "active" : category;
}

function activeRows(rows, showAll = $("show-other-roles").checked) {
  if (showAll) return rows;
  const identity = job => job.employer_key || job.company?.trim().toLowerCase() || job.id;
  const contacted = new Set(jobs.filter(job => ["applied", "interviews", "rejected"].includes(job.category)).map(identity));
  const priority = job => job.has_attempt ? 2 : job.category === "ready" ? 1 : 0;
  const ranked = [...rows].sort((a, b) => priority(b) - priority(a)
    || (b.fit_score ?? 0) - (a.fit_score ?? 0) || Number(b.id.slice(4)) - Number(a.id.slice(4)));
  return ranked.filter(job => {
    const key = identity(job);
    if (contacted.has(key) && !job.has_attempt) return false;
    contacted.add(key);
    return true;
  });
}

function renderList() {
  const search = $("search").value.toLocaleLowerCase().trim();
  const categoryJobs = jobs.filter(job => viewCategory(job.category) === activeMetric);
  const matches = categoryJobs.filter(j => [j.company, j.title, j.location].join(" ").toLocaleLowerCase().includes(search));
  const active = activeMetric === "active";
  const visible = sortedJobs(active ? activeRows(matches) : matches);
  $("other-employers-control").hidden = !active || activeRows(categoryJobs, false).length === categoryJobs.length;
  $("results").textContent = String(visible.length);
  $("jobs").replaceChildren(...visible.map(j => {
    const row = button("", () => select(j.id), "job");
    row.setAttribute("aria-current", j.id === selected ? "true" : "false");
    const meta = node("span", "", "job-meta");
    meta.append(status(j.stage === "TAILORED" ? "Ready to apply" : j.stage), node("span", j.location || "Location unspecified"),
      node("span", j.completion?.total ? `${j.completion.answered}/${j.completion.total} answers` : ""),
      node("span", j.completion?.needs_verification ? `${j.completion.needs_verification} to verify` : ""),
      node("span", j.fit_score == null ? "" : `${j.fit_score}/5`, "score"));
    row.append(node("strong", j.company), node("span", j.title, "job-title"), meta);
    return row;
  }));
  if (!visible.length) $("jobs").append(node("p", "No jobs match these filters.", "placeholder"));
  $("metrics").replaceChildren(...Object.entries(groups).map(([key,label]) => {
    const card = button("", () => {
      activeMetric = key;
      $("search").value = "";
      showCategory();
      $("metrics").querySelector('[aria-pressed="true"]')?.focus();
    }, "metric");
    card.setAttribute("aria-pressed", activeMetric === key ? "true" : "false");
    const rows = jobs.filter(job => viewCategory(job.category) === key);
    card.append(node("strong", key === "active" ? activeRows(rows).length : rows.length), node("span", label));
    return card;
  }));
}

function section(title) {
  const block = node("section", "", "section");
  block.append(node("h3", title));
  return block;
}

function renderDetail(job) {
  const detail = $("detail");
  detail.replaceChildren(node("strong", job.company), node("h2", job.title));
  const meta = node("div", "", "detail-meta");
  meta.append(status(job.outcome || job.stage), node("span", job.location || "Location unspecified"),
    node("span", job.employment_type || "Employment type unspecified"),
    node("span", job.fit_score == null ? "" : `Fit ${job.fit_score}/5`));
  detail.append(meta);
  const links = node("div", "", "actions");
  const canEdit = editable.has(job.status);
  const isActive = ["opportunities", "ready"].includes(job.category);
  const direct = job.dashboard_authorization && job.direct_supported && !job.direct_unavailable;
  const tracking = payload => mutate({...payload, tracking_revision:job.tracking_revision});
  if (job.can_mark_applied) links.append(button("Mark as Applied", markApplied, "primary"));
  if (job.listing) links.append(chromeLink("Original Job Advertisement", "listing", job.listing));
  if (job.portal) links.append(chromeLink("Open Application Form", "portal", job.portal));
  else if (isActive) {
    const form = button("Open Application Form", () => {});
    form.disabled = true;
    form.title = job.email ? "This employer accepts applications by email." : "No verified direct application form is saved.";
    links.append(form);
  }
  if (job.email && !job.submitted) links.append(chromeLink("Open Gmail", "gmail", "https://mail.google.com/mail/u/0/#drafts"));
  if (isActive && !job.static_cv?.ready && !job.document_editor?.language_pending) {
    links.append(button("Prepare Application", prepareApplication));
  }
  if (job.can_archive) links.append(button("Archive / Not Interested", () => tracking({action:"archive_job"})));
  if (job.can_undo) links.append(button("Undo status change", () => tracking({action:"undo_tracking"})));
  const directButton = button(job.autofill_progress?.running ? "Autofill in progress" : "Apply & Autofill", async event => {
    const control = event.currentTarget;
    const review = await mutate({action:"preview_autofill"}, control, "Preparing review…");
    if (review) confirmReview(null, review, control);
  }, "primary");
  if (direct && canEdit) {
    directButton.disabled = Boolean(job.autofill_progress?.running);
  }
  detail.append(links);
  const feedback = node("div", "", "review-feedback");
  feedback.tabIndex = -1;
  feedback.setAttribute("role", "alert");
  feedback.hidden = true;
  detail.append(feedback);
  if (!job.portal && isActive) detail.append(node("p", job.email ?
    "This employer accepts applications by email." : "No verified direct application form is saved.", "notice"));

  const information = node("details", "", "section");
  information.append(node("summary", "Job information"));
  const facts = node("dl", "", "job-facts");
  const values = job.job_information;
  for (const [label, value] of [
    ["Location", job.location], ["Remote or hybrid", values.workplace], ["Employment type", values.employment_type],
    ["Weekly hours", values.working_hours], ["Contract", values.contract_type], ["Start date", values.start],
    ["Advertised salary", values.salary_range], ["Deadline", values.deadline], ["Contact person", values.contact_person],
    ["Contact email", values.contact_email || job.email?.match(/^To:\s*(.+)$/mi)?.[1]], ["Contact phone", values.contact_phone],
    ["Required documents", values.required_documents], ["Application instructions", values.application_instructions],
    ["Last verified", values.last_verified]
  ]) if (value) facts.append(node("dt", label), node("dd", Array.isArray(value) ? value.join(", ") : value));
  information.append(facts);
  const original = node("div", "", "employer-details");
  for (const [label, value] of [["Responsibilities", values.responsibilities], ["Requirements", values.requirements],
    ["Desirable qualifications", values.desirable_qualifications], ["Benefits", values.benefits]]) {
    if (!value && !["Responsibilities", "Requirements"].includes(label)) continue;
    const group = section(label);
    if (value) {
      const list = node("ul");
      for (const item of (Array.isArray(value) ? value : value.split("\n"))) list.append(node("li", item));
      group.append(list);
    } else group.append(node("p", "Details are available in the employer advertisement when still listed."));
    original.append(group);
  }
  if (job.saved_ad || job.saved_ad_text) {
    const archive = node("details");
    archive.append(node("summary", "Original saved advertisement"));
    if (job.saved_ad) archive.append(link("Download saved advertisement", job.saved_ad));
    if (job.saved_ad_text) archive.append(node("pre", job.saved_ad_text, "saved"));
    information.append(archive);
  }
  detail.append(information);

  const assessment = section("Suitability");
  const pairs = node("div", "", "assessment");
  for (const [label, value] of [["Strengths",job.strengths],["Qualification gaps",job.gaps]]) {
    const card = node("div");
    card.append(node("strong",label),node("p",value || "No assessment saved."));
    pairs.append(card);
  }
  const description = node("details");
  description.append(node("summary", "Saved job description"), node("pre", job.description || "No description saved.", "saved"));
  information.append(description);
  assessment.append(pairs);
  detail.append(assessment);

  const documents = section(job.submitted && job.submitted_copies_confirmed !== false ? "Submitted documents" : "Documents");
  if (job.submitted_copies_confirmed === false) documents.append(node("p",
    "These are the local prepared copies. The exact files uploaded for this earlier submission were not recorded.", "notice"));
  if (isActive && job.static_cv) {
    const cv = job.static_cv;
    const label = cv.language === "DE_B1" ? "DE" : "EN";
    documents.append(node("p", cv.ready ? `Standard CV (${label}) — Ready` :
      `Standard CV (${label}) — ${cv.problem}`, cv.ready ? "" : "notice"));
    if (cv.can_change_language) {
      const field = node("label", "Application language ");
      const select = node("select");
      for (const [value, text] of [["DE_B1", "German"], ["EN", "English"]]) {
        const option = node("option", text);
        option.value = value;
        select.append(option);
      }
      select.value = cv.language;
      field.append(select);
      documents.append(field, button("Save Language", event => mutate(
        {action:"set_application_language", language:select.value}, event.currentTarget, "Saving…")));
    }
  }
  const named = [["cv", "Lebenslauf"], ["cover_letter", "Anschreiben"]];
  const mainDocs = node("div", "", isActive ? "document-grid letter-only" : "document-grid");
  for (const [category, label] of named) {
    if (isActive && category === "cv") continue;
    const doc = job.documents.find(item => item.category === category);
    if (!doc && !isActive) continue;
    const card = node("section", "", "document-card");
    card.append(node("h4", label));
    const actions = node("div", "", "actions");
    if (doc?.url) {
      actions.append(link("Open " + label, doc.url), link("Download " + label, doc.url + "?download=1"));
    } else {
      card.append(node("p", category === "cover_letter" && job.cover_letter_not_required ?
        "Cover letter not required" : doc?.problem || "No PDF prepared"));
    }
    if (isActive) actions.append(button("Edit " + label, () => editDocument(label)));
    if (actions.children.length) card.append(actions);
    if (doc?.url) card.append(documentPreview(doc, isActive));
    mainDocs.append(card);
  }
  documents.append(mainDocs);
  for (const doc of job.documents.filter(doc => !named.some(([category]) => category === doc.category))) {
    const item = node("details", "", "document");
    item.append(node("summary", `${doc.role} · ${doc.name}`));
    if (doc.url) {
      const actions = node("div", "", "actions");
      actions.append(link("Open PDF", doc.url), link("Download", doc.url + "?download=1"));
      item.append(actions);
      if (doc.reason) item.append(node("small", doc.reason));
      item.addEventListener("toggle", () => {
        if (item.open && !item.querySelector("iframe")) {
          const frame = node("iframe");
          frame.title = `Preview ${doc.name}`;
          frame.src = doc.url;
          item.append(frame);
        }
      });
    } else item.append(node("small", doc.problem));
    documents.append(item);
  }
  if (job.notes) documents.append(node("p", job.notes));
  detail.insertBefore(documents, information);
  const editor = job.document_editor ? renderEditor(job.document_editor, job.id, mutate) : null;
  if (editor) detail.insertBefore(editor, information);
  detail.insertBefore(original, information);

  const screening = node("details", "", "section");
  screening.append(node("summary", "Screening & Review"));
  if (job.email) screening.append(node("h3", "Email draft"));
  if (direct && canEdit) screening.append(directButton);
  if (job.dashboard_authorization && canEdit && !direct && job.direct_unavailable && !job.email) {
    screening.append(node("p", job.direct_unavailable, "notice"));
  }
  let autofillTimer;
  const progress = node("div", "", "notice");
  progress.setAttribute("role", "status");
  progress.hidden = true;
  screening.append(progress);
  showProgress(job.autofill_progress);
  if (job.autofill_progress?.running) watchAutofill();
  if (job.email) {
    screening.append(node("pre", job.email, "saved"));
    const parts = job.email.match(/^To: ([^\r\n]+)\r?\nSubject: ([^\r\n]+)\r?\n\r?\n([\s\S]+)$/);
    if (parts) {
      const emailActions = node("div", "", "actions");
      for (const [label, value] of [["Copy recipient", parts[1]], ["Copy subject", parts[2]], ["Copy email body", parts[3]]]) {
        emailActions.append(button(label, () => navigator.clipboard.writeText(value)
          .then(() => message("Copied.")).catch(() => message("Select and copy the text from the draft above."))));
      }
      screening.append(emailActions);
    }
  }
  if (job.completion.total) screening.append(node("p", `${job.completion.answered}/${job.completion.total} fields completed`));
  if (job.completion.needs_verification) {
    screening.append(node("p", `${job.completion.needs_verification} questions still need verification on the employer form.`, "notice warn"));
  }
  const requirementLabels = {required:"Verified required", optional:"Verified optional", unverified:"Not verified on the form"};
  const fields = node("div", "", "fields");
  const inputs = new Map();
  for (const [label, value] of Object.entries(job.fields)) {
    const info = job.field_info[label];
    const row = node("div", "", "field");
    const id = "answer-" + inputs.size;
    const caption = node("label", label, info.source === "unresolved" ? "pending" : "");
    const source = node("span", info.unverified ? "Verify the employer’s exact question" : answerSources[info.source], "field-source");
    caption.append(source);
    caption.htmlFor = id;
    const omit = node("label", "", "omit");
    const check = node("input");
    check.type = "checkbox"; check.checked = job.omitted.includes(label);
    omit.append(check, node("span", "Omit"));
    const input = node("input");
    input.id = id; input.type = "text"; input.maxLength = 4000; input.value = value ?? "";
    const enabled = editable.has(job.status) && !info.unverified;
    const requirement = node("select");
    requirement.setAttribute("aria-label", `Employer form status for ${label}`);
    for (const [value, name] of Object.entries(requirementLabels)) {
      const option = node("option", name);
      option.value = value;
      requirement.append(option);
    }
    requirement.value = info.requirement;
    requirement.disabled = !enabled;
    function syncField() {
      if (requirement.value === "required") check.checked = false;
      check.disabled = !enabled || requirement.value === "required";
      input.disabled = !enabled || check.checked;
      input.setAttribute("aria-required", String(requirement.value === "required"));
    }
    syncField();
    check.addEventListener("change", syncField);
    requirement.addEventListener("change", syncField);
    input.addEventListener("input", () => {
      source.textContent = input.value ? answerSources.manually_edited : answerSources.unresolved;
    });
    inputs.set(label, {input, check, requirement, row});
    const classification = node("label", "Employer form status", "field-requirement");
    classification.append(requirement);
    row.append(caption, omit, input, classification);
    if (enabled) {
      const actions = node("div", "", "actions field-actions");
      actions.append(button("Save for this job", () => mutate({action:"answer_job", label, ...answers()})));
      if (info.key && info.key !== "email") actions.append(button("Use as candidate default",
        () => mutate({action:"reuse_default", label, ...answers()})));
      row.append(actions);
    }
    fields.append(row);
  }
  if (!job.email && !inputs.size) fields.append(node("p", "No reviewed screening fields saved."));
  if (inputs.size && editable.has(job.status)) {
    screening.append(node("p", "Mark a field required or optional only after checking the employer’s form. Unverified fields stay out of the approval request."));
  }
  if (job.approval_changed) screening.append(node("p", "The packet changed. Queue a fresh review.", "notice warn"));
  if (!direct && job.request_id && job.status === "AWAITING_APPROVAL" && !job.autofill_progress?.running) {
    const notice = node("details", "", "notice");
    const command = `.venv/bin/python claim_job.py approve ${job.id} ${job.request_id}`;
    const phrase = `APPROVE ${job.id} ${job.request_id}`;
    const fallback = node("details");
    fallback.append(node("summary", "Open the terminal manually"), node("pre", command),
      button("Copy approval command", () => navigator.clipboard.writeText(command)
        .then(() => message("Command copied.")).catch(() => message("Copy the command above."))));
    notice.append(node("summary", "Manual fallback approval"),
      node("p", "Open Windows Terminal and verify the packet before typing the displayed phrase."), node("pre", phrase),
      button("Open approval terminal", event => openApproval(event.currentTarget, notice), "primary"), fallback);
    screening.append(notice);
  }
  if (!direct && job.status === "APPROVED" && !job.autofill_progress?.running) {
    const prompt = `Process the approved Applier autofill handoff for ${job.id}. Leave the form or Gmail draft open for my manual submission.`;
    const notice = node("details", "", "notice");
    notice.append(node("summary", "Manual fallback handoff"),
      node("p","Autofill is approved. Send this handoff to an active Codex chat."), node("pre",prompt),
      button("Copy Codex handoff", () => navigator.clipboard.writeText(prompt).then(() => message("Handoff copied.")).catch(() => message("Copy the handoff text above."))));
    screening.append(notice);
  }
  screening.append(fields);
  if (editable.has(job.status)) {
    const tools = node("div", "", "actions");
    if (!job.email) tools.append(button("Save answers", () => mutate({action:"save", ...answers()})));
    const reviewButton = button(job.autofill_progress?.running ? "Autofill in progress" : "Review manual fallback", async event => {
      const control = event.currentTarget;
      const draft = answers();
      const review = await mutate({action:"preview", ...draft}, control, "Checking review…");
      if (review) confirmReview(draft, review, control);
    }, "primary");
    reviewButton.disabled = Boolean(job.autofill_progress?.running);
    if (!job.dashboard_authorization || (!job.direct_supported && !job.request_id)) tools.append(reviewButton);
    screening.append(tools);
  }
  if ((!job.submitted && job.status !== "ARCHIVED") || job.email) detail.append(screening);

  const history = section("Application history");
  if (job.submitted) {
    const recorded = job.applied_at ? new Date(job.applied_at).toLocaleString() : "Submission date unavailable";
    const source = job.submission_source === "user_confirmed" ? "User-confirmed submission" :
      job.submission_source === "verified_receipt" ? "Verified submission" : "Previously recorded submission";
    const control = node("select");
    control.setAttribute("aria-label", "Application status");
    for (const outcome of outcomes) {
      const option = node("option", outcome);
      control.append(option);
    }
    control.value = job.outcome || ({INTERVIEW:"Interview invitation", REJECTED:"Rejected", OFFER:"Offer received",
      WITHDRAWN:"Withdrawn"}[job.stage]) || outcomes[0];
    const controls = node("div", "", "actions");
    controls.append(control, button("Update status", () => tracking({action:"set_outcome", outcome:control.value})));
    const notes = node("textarea", "", "notes-input");
    notes.setAttribute("aria-label", "Personal notes");
    notes.value = job.personal_notes;
    notes.placeholder = "Personal notes";
    notes.maxLength = 8000;
    history.append(node("p", `${source} · ${recorded}`), controls, notes,
      button("Save personal notes", () => tracking({action:"save_personal_notes", notes:notes.value})));
    if (!job.applied_at && job.submission_recorded_at) history.append(node("small",
      "Recorded " + new Date(job.submission_recorded_at).toLocaleString()));
  }
  const events = node("ul", "", "history");
  for (const event of job.history) events.append(node("li", `${event.timestamp?.replace("T"," ").split(".")[0] || ""} · ${event.event.replaceAll("_"," ")}${event.new_status ? " · " + (labels[event.new_status] || event.new_status) : ""}${event.notes ? " · " + event.notes : ""}`));
  history.append(job.history.length ? events : node("p","No history recorded."));
  detail.append(history);

  function documentPreview(doc, expanded = false) {
    const preview = node("details", "", "document");
    preview.append(node("summary", "PDF preview"));
    preview.addEventListener("toggle", () => {
      if (!preview.open || preview.querySelector("iframe")) return;
      const frame = node("iframe");
      frame.title = "Preview " + doc.name;
      frame.src = doc.url;
      preview.append(frame);
    });
    if (expanded) preview.open = true;
    return preview;
  }

  function editDocument(label) {
    if (!editor) return prepareApplication();
    openEditorJob = job.id;
    editor.open = true;
    editor.querySelectorAll("button").forEach(control => {
      if (control.textContent === label) control.click();
    });
    editor.scrollIntoView({block:"start"});
    editor.querySelector("summary").focus();
  }

  function prepareApplication() {
    const dialog = node("dialog");
    const prompt = "Review and prepare " + job.id + " for " + job.company + ". Check the live requirements, and tailor local documents only if the role is suitable.";
    dialog.append(node("h3", "Prepare Application"),
      node("p", "Tailoring requires an active Codex session. Copy this request into Codex to prepare the application locally."));
    if (job.fit_action === "HOLD" && job.gaps) dialog.append(node("p", job.gaps, "notice warn"));
    dialog.append(node("pre", prompt, "saved"));
    const actions = node("div", "", "actions");
    actions.append(button("Copy request for Codex", () => navigator.clipboard.writeText(prompt)
      .then(() => message("Preparation request copied.")).catch(() => message("Select and copy the request above."))),
      button("Close", () => dialog.close()));
    dialog.append(actions);
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    document.body.append(dialog);
    dialog.showModal();
  }

  function chromeLink(label, target, url) {
    const anchor = link(label, url);
    anchor.addEventListener("click", async event => {
      if (event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return;
      event.preventDefault();
      try {
        const result = await request("/api/jobs/" + job.id, {action:"open_chrome", target});
        message(result.message);
      } catch (error) {
        showFeedback(error.message);
        feedback.append(link("Open link in this browser", url));
      }
    });
    return anchor;
  }

  function markApplied() {
    const dialog = node("dialog");
    dialog.append(node("h3", "Mark as Applied"),
      node("p", `Confirm that you personally submitted ${job.title} to ${job.company}.`));
    dialog.append(node("p", job.documents.some(doc => doc.url) ? "Select the local documents you actually sent." :
      "No local PDFs are available. You can still record your submission."));
    const files = [];
    for (const doc of job.documents.filter(doc => doc.url)) {
      const label = node("label", "", "check-label");
      const check = node("input");
      check.type = "checkbox"; check.checked = true;
      label.append(check, node("span", `${doc.role} · ${doc.name}`));
      files.push([check, doc.url.split("/").at(-1)]);
      dialog.append(label);
    }
    const when = node("input");
    when.type = "datetime-local";
    const label = node("label", "Submitted at (optional, defaults to now)");
    label.append(when);
    dialog.append(label);
    const actions = node("div", "", "actions");
    actions.append(button("Cancel", () => dialog.close()), button("Mark as Applied", () => {
      const selectedFiles = files.filter(([check]) => check.checked).map(([, key]) => key);
      const submittedAt = when.value ? new Date(when.value).toISOString() : null;
      dialog.close();
      void tracking({action:"mark_applied", documents:selectedFiles, revision:job.revision, submitted_at:submittedAt});
    }, "primary"));
    dialog.append(actions);
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    document.body.append(dialog);
    dialog.showModal();
  }

  function answers() {
    return {revision:job.revision, answers:Object.fromEntries([...inputs].map(([key,{input}]) => [key,input.value || null])),
      omitted:[...inputs].filter(([, {check}]) => check.checked).map(([key]) => key),
      requirements:Object.fromEntries([...inputs].map(([key,{requirement}]) => [key,requirement.value]))};
  }

  function showFeedback(text, missing = [], failed = true) {
    feedback.replaceChildren(node("p", text));
    feedback.dataset.kind = failed ? "error" : "success";
    feedback.hidden = false;
    if (missing.length) {
      const list = node("ul");
      for (const label of missing) {
        const item = node("li");
        item.append(button(label, () => inputs.get(label)?.input.focus()));
        list.append(item);
      }
      feedback.append(list);
    }
    for (const [name, {input, row}] of inputs) {
      input.setAttribute("aria-invalid", String(missing.includes(name)));
      row.classList.toggle("field-invalid", missing.includes(name));
    }
    if (failed) feedback.focus();
  }

  async function mutate(payload, control, label) {
    const buttons = [...detail.querySelectorAll("button:not(:disabled)")];
    buttons.forEach(item => { item.disabled = true; });
    const original = control?.textContent;
    if (control) {
      control.textContent = label;
      control.dataset.busy = "";
      control.setAttribute("aria-busy", "true");
    }
    feedback.hidden = true;
    try {
      const result = await request("/api/jobs/" + job.id, payload);
      if (["preview", "preview_autofill"].includes(payload.action)) return result;
      if (["approve_autofill", "start_autofill"].includes(payload.action)) {
        showProgress(result.autofill_progress);
        watchAutofill();
        return result;
      }
      if (payload.action === "open_approval") {
        showFeedback(result.message, [], false);
        return result;
      }
      if (payload.action === "mark_applied") {
        const available = sortedJobs(activeRows(jobs.filter(item => viewCategory(item.category) === "active")));
        const index = available.findIndex(item => item.id === job.id);
        selected = available[index + 1]?.id || available[index - 1]?.id;
        activeMetric = "active";
        $("search").value = "";
        await refresh();
        message(result.message, async () => {
          try {
            const undo = await request("/api/jobs/" + job.id, {action:"undo_tracking", tracking_revision:result.tracking_revision});
            activeMetric = viewCategory(undo.category);
            selected = job.id;
            await refresh();
            message(undo.message);
          } catch (error) { message(error.message); }
        });
      } else {
        if (result.category) activeMetric = viewCategory(result.category);
        await refresh();
        message(result.message);
      }
    } catch (error) {
      showFeedback(error.message, error.fields);
    } finally {
      buttons.forEach(item => { item.disabled = false; });
      if (control) {
        control.textContent = original;
        delete control.dataset.busy;
        control.removeAttribute("aria-busy");
      }
    }
  }

  function confirmReview(draft, review, control) {
    if (selected !== job.id) return;
    const dialog = node("dialog", "", "review-dialog");
    const localClick = Boolean(review.transfer_review);
    const heading = node("h2", localClick ? "Review autofill transfer" : "Confirm the approval request");
    heading.id = "confirm-review-heading";
    dialog.setAttribute("aria-labelledby", heading.id);
    dialog.append(heading, node("p", `${review.company} · ${review.title}`),
      node("strong", "Exact destination"), node("p", review.destination, "review-destination"));
    const documents = node("ul");
    for (const doc of review.documents) {
      const item = node("li", `${doc.role} · ${doc.name}${localClick ? " · " + doc.upload_note : ""}`);
      if (doc.url) item.append(" ", link("Review PDF", doc.url));
      documents.append(item);
    }
    dialog.append(node("strong", "Documents"), documents);
    if (review.email) dialog.append(node("pre", review.email, "saved"));
    else {
      dialog.append(node("strong", "Answers included"));
      const values = node("dl");
      for (const [question, answer] of Object.entries(review.screening_answers)) {
        values.append(node("dt", question), node("dd", answer));
      }
      dialog.append(values.children.length ? values : node("p", "No verified answers are included."));
    }
    const outstanding = review.remaining ?? review.deferred ?? [];
    if (outstanding.length) {
      const deferred = node("details");
      const list = node("ul");
      for (const name of outstanding) list.append(node("li", name));
      deferred.append(node("summary", `${outstanding.length} fields or choices for you to complete`), list);
      dialog.append(deferred);
    }
    if (localClick) {
      dialog.append(node("p", "Clicking Apply & Autofill authorizes only the information and automatic attachments shown here for this destination. Some portals can receive data before you submit. Review and submit in Chrome yourself."));
      const actions = node("div", "", "actions");
      actions.append(button("Back to review", () => dialog.close()), button("Apply & Autofill", () => {
        dialog.close();
        mutate({action:"start_autofill", transfer_review:review.transfer_review}, control, "Opening Chrome…");
      }, "primary"));
      dialog.append(actions);
      dialog.addEventListener("close", () => dialog.remove(), {once:true});
      detail.append(dialog);
      dialog.showModal();
      return;
    }
    const direct = review.direct_supported && !review.direct_unavailable;
    const unavailable = review.direct_supported && !direct;
    const approvalLabel = review.direct_method === "applier_passphrase" ? "your Applier passphrase" : "Windows Hello";
    dialog.append(node("p", direct
      ? `Confirm with ${approvalLabel} in the native Windows dialog. This authorizes autofill and the reviewed attachments only. You will submit the application yourself.`
      : review.direct_unavailable + (unavailable ? " Open Diagnostics for details." : " This job uses the manual approval workflow.")));
    const confirmation = node("label", "", "confirm");
    const reviewed = node("input"); reviewed.type = "checkbox";
    confirmation.append(reviewed, node("span", "I reviewed the exact destination, answers and documents above."));
    if (!unavailable) dialog.append(confirmation);
    const actions = node("div", "", "actions");
    const approve = button(direct ? "Approve & Autofill" : "Create approval request", () => {
      dialog.close();
      mutate({action:direct ? "approve_autofill" : "queue", reviewed:reviewed.checked, ...draft}, control,
        direct ? "Opening native confirmation…" : "Preparing approval…");
    }, "primary");
    approve.disabled = true;
    reviewed.addEventListener("change", () => { approve.disabled = !reviewed.checked; });
    actions.append(button("Back to review", () => dialog.close()));
    if (!unavailable) actions.append(approve);
    dialog.append(actions);
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    detail.append(dialog);
    dialog.showModal();
  }

  function showProgress(state) {
    progress.hidden = !state?.phase || job.submitted;
    if (progress.hidden) return;
    progress.replaceChildren(node("strong", state.phase));
    if (state.error) {
      progress.append(node("p", state.error, "error"));
      const manual = node("div", "", "actions");
      if (job.portal) manual.append(chromeLink("Open Application Form", "portal", job.portal));
      if (job.documents.length) manual.append(button("Review Documents", () => documents.scrollIntoView({block:"start"})));
      progress.append(manual);
    }
    if (state.attached?.length) progress.append(node("p", "Selected in Chrome · " + state.attached.join(", ")));
    if (state.remaining?.length) {
      const list = node("ul");
      for (const remaining of state.remaining) list.append(node("li", remaining));
      progress.append(node("p", "Complete these items in Chrome."), list);
    }
  }

  function watchAutofill() {
    if (autofillTimer) return;
    const poll = async () => {
      if (!progress.isConnected || selected !== job.id) return;
      try {
        const state = await request("/api/jobs/" + job.id + "/autofill");
        showProgress(state);
        if (state.running) autofillTimer = setTimeout(poll, 750);
        else await refresh();
      } catch (error) {
        showProgress({phase:"Unable to check autofill status", error:error.message});
        autofillTimer = setTimeout(poll, 3000);
      }
    };
    autofillTimer = setTimeout(poll, 350);
  }

  async function openApproval(control, notice) {
    const result = await mutate({action:"open_approval", request_id:job.request_id}, control, "Opening terminal…");
    if (!result) {
      notice.querySelector("details").open = true;
      return;
    }
    notice.querySelector("p").textContent = result.message;
    const deadline = Date.now() + 180000;
    const timer = setInterval(async () => {
      if (!notice.isConnected || Date.now() > deadline) { clearInterval(timer); return; }
      try {
        const state = await request("/api/jobs/" + job.id);
        if (state.status !== job.status || state.request_id !== job.request_id) {
          clearInterval(timer);
          if (selected === job.id) await refresh();
        }
      } catch {
        clearInterval(timer);
      }
    }, 2000);
  }
}

function renderEditor(data, jobId, mutate) {
  const box = node("details", "", "section");
  box.append(node("summary", "Edit Documents"));
  box.open = openEditorJob === jobId;
  box.addEventListener("toggle", () => { if (box.open) openEditorJob = jobId; });
  if (data.pending) box.append(node("p", "Saved edits are pending. Regenerate the cover letter to use them.", "notice warn"));
  const tabs = node("div", "", "actions");
  tabs.setAttribute("aria-label", "Document editors");
  const panel = node("div");
  box.append(tabs, panel);
  let active;
  const tabsToShow = [["Anschreiben", letter]];
  if (data.email) tabsToShow.push(["Application email", email]);
  for (const [label, render] of tabsToShow) {
    const control = button(label, () => {
      editorSection = label;
      active?.setAttribute("aria-pressed", "false");
      active = control;
      control.setAttribute("aria-pressed", "true");
      panel.replaceChildren();
      render();
    });
    control.setAttribute("aria-pressed", "false");
    tabs.append(control);
  }
  ([...tabs.children].find(tab => tab.textContent === editorSection) || tabs.firstElementChild).click();
  const tools = node("div", "", "actions");
  if (data.language_pending) {
    box.append(node("p", "Review the text in the selected language and save it before preparing the documents.", "notice"));
    tools.append(button("Prepare Selected Language", event => act("prepare_document_language", {}, event.currentTarget, "Preparing…")));
  } else {
    tools.append(button("Regenerate PDF", event => act("regenerate_documents", {}, event.currentTarget, "Compiling…")));
  }
  if (data.can_restore) tools.append(button("Restore Previous Version", () => act("restore_documents")));
  box.append(tools);
  const revision = node("details");
  revision.append(node("summary", "Request a revision from Codex"));
  const instruction = field(revision, "Revision instructions", data.instruction, true);
  revision.append(button("Save instruction locally", () => act("save_revision_request", {instruction:instruction.value})));
  box.append(revision);
  return box;

  function act(action, extra = {}, control, label) {
    return mutate({action, editor_revision:data.revision, ...extra}, control, label);
  }
  function field(parent, label, value, multiline = false) {
    const item = node("label", label);
    const input = node(multiline ? "textarea" : "input", "", "editor-input");
    input.value = value || "";
    item.append(input);
    parent.append(item);
    return input;
  }
  function save(values) {
    panel.append(button("Save Changes", () => act("save_document_edits", {values:values()}), "primary"));
  }
  function letter() {
    const include = node("label", "", "check-label");
    const check = node("input");
    check.type = "checkbox"; check.checked = data.include_cover_letter;
    include.append(check, node("span", "Include cover letter"));
    panel.append(include);
    const recipient = field(panel, "Contact person or recruiting team", data.cl_recipient_team);
    const subject = field(panel, "Subject", data.cl_subject);
    const greeting = field(panel, "Greeting", data.cl_greeting);
    const body = field(panel, "Paragraphs (separate paragraphs with an empty line)",
      Array.isArray(data.cl_body) ? data.cl_body.join("\n\n") : data.cl_body, true);
    panel.append(node("p", "Edit or remove the paragraph about salary, availability and location here."));
    save(() => ({include_cover_letter:check.checked, cl_recipient_team:recipient.value,
      cl_subject:subject.value, cl_greeting:greeting.value, cl_body:body.value}));
  }
  function email() {
    const [head, ...parts] = data.email.split("\n\n");
    const recipient = field(panel, "Recipient", head.match(/^To: (.+)$/mi)?.[1]);
    const subject = field(panel, "Subject", head.match(/^Subject: (.+)$/mi)?.[1]);
    const body = field(panel, "Message", parts.join("\n\n"), true);
    save(() => ({email:`To: ${recipient.value}\nSubject: ${subject.value}\n\n${body.value}`}));
  }
}

async function select(id) {
  selected = id;
  const requestId = ++detailRequest;
  renderList();
  const detail = $("detail");
  detail.setAttribute("aria-busy", "true");
  detail.replaceChildren(node("p", "Loading application…", "placeholder"));
  try {
    const job = await request("/api/jobs/" + id);
    if (requestId === detailRequest) renderDetail(job);
  } catch (error) {
    if (requestId === detailRequest) detail.replaceChildren(node("p", error.message, "error"));
  } finally {
    if (requestId === detailRequest) detail.removeAttribute("aria-busy");
  }
}

async function refresh() {
  try {
    const data = await request("/api/jobs");
    jobs = data.jobs; csrf = data.csrf;
    await showCategory();
  } catch (error) { message(error.message); }
}

async function showCategory() {
  const categoryJobs = jobs.filter(job => viewCategory(job.category) === activeMetric);
  const rows = activeMetric === "active" ? activeRows(categoryJobs) : categoryJobs;
  const initial = rows.find(job => job.id === selected) || sortedJobs(rows)[0];
  if (initial) return select(initial.id);
  selected = undefined;
  detailRequest++;
  renderList();
  const detail = $("detail");
  detail.removeAttribute("aria-busy");
  detail.replaceChildren(node("p", `No jobs in ${groups[activeMetric]}.`, "placeholder"));
}

function showView(view) {
  for (const id of ["applications", "settings", "diagnostics"]) {
    $(id).hidden = view !== id;
    $("show-" + id).setAttribute("aria-pressed", String(view === id));
  }
}

async function showSettings() {
  showView("settings");
  const page = $("settings");
  page.replaceChildren(node("p", "Loading candidate settings…"));
  let state;
  try { state = await request("/api/settings"); }
  catch (error) { page.replaceChildren(node("p", error.message, "error")); return; }
  const top = node("div", "", "pagehead");
  const heading = node("div");
  heading.append(node("h1", "Candidate Settings"),
    node("p", "Save confirmed answers once and apply them to matching fields in your local applications."));
  top.append(heading);
  const layout = node("div", "", "settings-layout");
  const editor = node("section", "", "detail");
  editor.append(node("h2", "Reusable answers"));
  const editorFields = new Map();
  for (const group of state.groups) {
    const block = node("details", "", "settings-group");
    block.open = group.title === "Salary and availability";
    block.append(node("summary", group.title));
    const grid = node("div", "", "settings-fields");
    for (const field of group.fields) {
      const label = node("label", field.label, "settings-field");
      const control = node(field.kind === "boolean" ? "select" : "input");
      if (field.kind === "boolean") {
        for (const [value, title] of [["", "Unresolved"], ["true", "Yes"], ["false", "No"]]) {
          const option = node("option", title); option.value = value; control.append(option);
        }
      } else {
        control.type = field.kind === "date" ? "date" : field.kind === "salary" ? "number" : "text";
        control.placeholder = "Unresolved";
        if (field.kind === "salary") { control.min = 1; control.step = 1; }
      }
      control.value = field.value ?? "";
      label.append(control);
      editorFields.set(field.key, {control, field, block});
      grid.append(label);
    }
    block.append(grid);
    editor.append(block);
  }
  const customGroup = node("details", "", "settings-group");
  customGroup.append(node("summary", "Custom answers"));
  const customRows = node("div");
  customGroup.append(customRows, button("Add custom answer", () => addCustom("", "")));
  editor.append(customGroup);
  for (const item of state.custom) addCustom(item.label, item.answer);

  const apply = node("label", "", "confirm");
  const propagate = node("input"); propagate.type = "checkbox";
  apply.append(propagate, node("span", "Apply matching defaults to existing unsubmitted applications"));
  const preview = node("div", "", "settings-preview"); preview.setAttribute("aria-live", "polite");
  const actions = node("div", "", "actions settings-actions");
  const previewButton = button("Preview affected applications", async () => {
    try { await previewChanges(payload()); }
    catch (error) { message(error.message); }
  });
  const saveButton = button("Save Settings", async () => {
    saveButton.disabled = true;
    try {
      const current = payload();
      const fingerprint = JSON.stringify(current);
      if (fingerprint !== previewed?.fingerprint) {
        const affected = await previewChanges(current);
        if (affected.applications.length) { message("Review the affected applications, then select Save Settings again."); return; }
      }
      const result = await request("/api/settings", {...current, action:"save", preview_revision:previewed.revision});
      await refresh();
      await showSettings();
      message(result.applications.length ? `Settings saved. ${result.applications.length} applications affected.` : result.message);
    } catch (error) { message(error.message); }
    finally { saveButton.disabled = false; }
  }, "primary");
  actions.append(previewButton, saveButton);
  editor.append(apply, actions, preview);

  const unanswered = node("section", "", "detail");
  unanswered.append(node("h2", "Unanswered screening questions"));
  unanswered.append(node("p", "Equivalent questions are grouped. Application-specific questions link to their individual reviews."));
  if (!state.unanswered.length) unanswered.append(node("p", "No unanswered questions in saved application reviews."));
  for (const question of state.unanswered) {
    const group = node("details", "", "settings-group");
    group.append(node("summary", `${question.label} · ${question.applications.length}`));
    const list = node("ul", "", "settings-list");
    for (const job of question.applications) {
      const item = node("li");
      item.append(button(`${job.company} · ${job.title}`, () => { showView(false); select(job.id); }));
      item.append(node("div", job.unverified ? `${job.field} · verify on employer form` : job.field));
      list.append(item);
    }
    group.append(list);
    const setting = editorFields.get(question.key);
    if (setting) group.append(button("Answer once in settings", () => {
      setting.block.open = true;
      setting.control.focus();
    }));
    unanswered.append(group);
  }
  layout.append(editor, unanswered);
  page.replaceChildren(top, layout);
  let previewed;

  function addCustom(name, answer) {
    const row = node("div", "", "settings-fields");
    const label = node("label", "Exact question label", "settings-field");
    const value = node("label", "Reusable answer", "settings-field");
    const nameInput = node("input"); nameInput.maxLength = 200; nameInput.value = name;
    const answerInput = node("input"); answerInput.maxLength = 4000; answerInput.value = answer;
    label.append(nameInput); value.append(answerInput);
    row.append(label, value, button("Remove custom answer", () => row.remove()));
    customRows.append(row);
  }

  function payload() {
    const changes = {};
    for (const [key, {control, field}] of editorFields) {
      const raw = control.value;
      const value = !raw ? null : field.kind === "boolean" ? raw === "true" : field.kind === "salary" ? Number(raw) : raw;
      if (value !== (field.value ?? null)) changes[key] = value;
    }
    const custom = [...customRows.children].map(row => {
      const [label, answer] = row.querySelectorAll("input");
      return {label:label.value, answer:answer.value};
    }).filter(row => row.label.trim() || row.answer.trim());
    return {revision:state.revision, changes, custom, propagate:propagate.checked};
  }

  async function previewChanges(current) {
    const result = await request("/api/settings", {...current, action:"preview"});
    previewed = {fingerprint:JSON.stringify(current), revision:result.preview_revision};
    preview.replaceChildren(node("h3", "Affected applications"));
    if (!result.applications.length) preview.append(node("p", "No saved application fields will change."));
    for (const job of result.applications) {
      const block = node("div", "", "notice");
      block.append(node("strong", `${job.company} · ${job.title}`));
      const list = node("ul", "", "settings-list");
      for (const field of job.fields) list.append(node("li", `${field.label} · ${field.before ?? "Unresolved"} → ${field.after ?? "Unresolved"}`));
      if (job.invalidate) list.append(node("li", "Requires a fresh per-job approval."));
      block.append(list);
      preview.append(block);
    }
    return result;
  }
}

$("search").addEventListener("input", renderList);
$("sort").addEventListener("change", renderList);
$("show-other-roles").addEventListener("change", showCategory);
$("refresh").addEventListener("click", refresh);
$("show-applications").addEventListener("click", () => showView("applications"));
$("show-settings").addEventListener("click", showSettings);
async function showDiagnostics() {
  showView("diagnostics");
  const panel = $("diagnostic-values");
  try {
    const info = await request("/api/diagnostics");
    const display = text => (text || "Unavailable").replaceAll("_", " ");
    const rows = [
      ["Dashboard server", info.server],
      ["Running version", info.version + (info.restart_needed ? " · Source changed. Restart Applier." : "")],
      ["Passphrase", display(info.passphrase)],
      ["Windows helper", info.native_helper],
      ["Playwright", info.playwright],
      ["Browser session", info.browser_session],
      ["Portal adapter", info.adapter + " · " + info.adapter_status],
      ["Last operation", info.last?.operation || "None this session"],
      ["Last error", info.last?.error || "None"],
    ];
    panel.replaceChildren(...rows.flatMap(([label, value]) => [node("dt", label), node("dd", value || "Unavailable")]));
  } catch (error) {
    panel.replaceChildren(node("p", error.message, "error"));
  }
}
$("show-diagnostics").addEventListener("click", showDiagnostics);
$("refresh-diagnostics").addEventListener("click", showDiagnostics);
const setupPassphrase = $("setup-passphrase");
let passphrasePoll;
function nativeFeedback(text, error = false) {
  const status = $("native-feedback");
  status.hidden = !text;
  status.textContent = text || "";
  status.classList.toggle("error", error);
}
async function showPassphraseSetup(wasSettingUp = false) {
  clearTimeout(passphrasePoll);
  try {
    const result = await request("/api/passphrase");
    setupPassphrase.hidden = !["setup_required", "setting_up"].includes(result.state);
    setupPassphrase.disabled = result.state === "setting_up";
    setupPassphrase.textContent = result.state === "setting_up" ? "Passphrase setup open" : "Set Applier passphrase";
    if (result.notice || result.state === "unavailable") {
      nativeFeedback(result.notice || "The Windows confirmation helper is unavailable. Open Diagnostics for details.",
        result.error || result.state === "unavailable");
    }
    if (["checking", "setting_up"].includes(result.state)) {
      passphrasePoll = setTimeout(() => showPassphraseSetup(true), 900);
    } else if (wasSettingUp) {
      await refresh();
    }
  } catch (error) {
    nativeFeedback(error.message, true);
    if (wasSettingUp) passphrasePoll = setTimeout(() => showPassphraseSetup(true), 3000);
  }
}
setupPassphrase.addEventListener("click", async () => {
  setupPassphrase.disabled = true;
  try {
    const result = await request("/api/passphrase/setup", {});
    nativeFeedback(result.message);
  } catch (error) {
    nativeFeedback(error.message, true);
  }
  await showPassphraseSetup(true);
});
refresh().then(() => showPassphraseSetup());
