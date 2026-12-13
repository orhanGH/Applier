"use strict";

const assert = require("node:assert/strict");
const {once} = require("node:events");
const {createServer} = require("node:http");
const test = require("node:test");
const {chromium} = require("playwright");
const {hash} = require("./autofill.cjs");
const {preparePortal} = require("./portals.cjs");

const pdf = Buffer.from("%PDF-1.4\n% synthetic attachment\n%%EOF\n");
const file = (category, name) => ({category, name, sha256:hash(pdf), data:pdf.toString("base64")});
const cv = file("cv", "Synthetic CV.pdf");
const letter = file("cover_letter", "Synthetic Cover Letter.pdf");
const certificate = file("supporting", "Synthetic Certificate.pdf");
const name = {Vorname:"Synthetic", Nachname:"Candidate"};
const field = (id, label, type = "text", name = id) =>
  '<label for="' + id + '">' + label + '</label><input id="' + id + '" name="' + name + '" type="' + type + '">';

const cases = {
  deloitte:{
    markup:field("Kontaktinformationen_firstname", "Vorname") +
      field("Kontaktinformationen_lastname", "Nachname") +
      field("Kontaktinformationen_email", "Private E-Mail") +
      '<div class="upload-resume-focus-target"><input type="file" accept=".doc,.pdf" hidden></div>' +
      '<span class="file-upload-Your_Profile_q_furtherattachments"><input type="file" accept=".pdf, .doc" hidden></span>',
    answers:{...name, "Private E-Mail":"synthetic@example.invalid", "Postleitzahl":"53111"},
    documents:[cv, certificate], remaining:["Postleitzahl"],
    fields:[["#Kontaktinformationen_firstname", "Synthetic"], ["#Kontaktinformationen_email", "synthetic@example.invalid"]],
    slots:[[".upload-resume-focus-target input", [cv.name]],
      ["span.file-upload-Your_Profile_q_furtherattachments input", [certificate.name]]],
  },
  factorial:{
    markup:field("first_name", "Vorname *") + field("last_name", "Nachname *") +
      field("phone", "Telefon *") + '<select id="phone_prefix"><option>–</option><option value="+49">Deutschland (+49)</option></select>' +
      field("email", "E-Mail *", "email") + field("cv", "Lebenslauf (CV) *", "file") +
      '<textarea aria-label="Anschreiben"></textarea>' + field("aq_509695", "Anschreiben", "file") +
      field("aq_509696", "Zeugnisse", "file") + field("aq_509697", "Verfügbar ab (TT.MM.JJJJ) *") +
      '<label><input name="aq_509700" type="radio">B1</label><label><input id="germanB2" name="aq_509700" type="radio">B2</label>' +
      field("aq_509698", "Verfügbar bis (TT.MM.JJJJ) *"),
    answers:{...name, "E-Mail":"synthetic@example.invalid", "Verfügbar ab (TT.MM.JJJJ)":"01.03.2027",
      "Deutschkenntnisse":"B2", Telefon:"+49 151 23456789"},
    documents:[cv, letter, certificate], remaining:[],
    fields:[["#first_name", "Synthetic"], ["#phone_prefix", "+49"], ["#phone", "15123456789"],
      ["#aq_509697", "01.03.2027"], ["#aq_509698", ""]],
    slots:[["#cv", [cv.name]], ["#aq_509695", [letter.name]], ["#aq_509696", [certificate.name]]],
    check:"#germanB2",
  },
  reply:{
    markup:'<label title="Vorname*"><input name="firstName" required></label>' +
      '<label title="Nachname*"><input name="lastName" required></label>' +
      '<input placeholder="E-Mail*" name="email" type="email">' +
      '<label title="Telefon* (z.B. +49 xxx xxxxxxx)"><input name="telephone" type="tel"></label>' +
      field("cv", "Lebenslauf*", "file") + field("other", "Sonstige Dokumente", "file", "otherDoc") +
      '<iframe src="https://www.google.com/recaptcha/api2/anchor?size=invisible"></iframe>',
    answers:{...name, "E-Mail":"synthetic@example.invalid", Telefon:"+49 151 23456789"},
    documents:[cv, {...certificate, category:"other"}], remaining:[],
    fields:[["input[name=firstName]", "Synthetic"], ["input[name=telephone]", "+49 151 23456789"]],
    slots:[["#cv",[cv.name]], ["#other",[certificate.name]]],
  },
  msg:{
    markup:field("firstName", "Vorname:*") + field("lastName", "Nachname:*") +
      field("desiredSalary", "Gehaltsvorstellung:*") + field("ADDRESS_1_city", "Ort:*") +
      '<label for="german">Deutschkenntnisse:*</label><select id="german" name="screeningQuestion.8" hidden>' +
      '<option>Bitte wählen</option><option value="12">gute Kenntnisse (B2)</option></select>' +
      '<label for="attachmentFile">Vollständige Bewerbungsunterlagen:</label>' +
      '<input type="file" name="attachmentFile" id="attachmentFile" multiple>' +
      '<input type="file" id="consentOfLegalGuardiansAttachmentFile">',
    answers:{...name, "Deutschkenntnisse":"gute Kenntnisse (B2)", "Gehaltsvorstellung":"50.000 EUR brutto pro Jahr",
      Ort:"Teststadt", PLZ:"53111"},
    documents:[cv, letter, certificate].map(item => ({...item, category:"documents"})), remaining:["PLZ"],
    fields:[["#firstName", "Synthetic"], ["#desiredSalary", "50.000 EUR brutto pro Jahr"],
      ["#ADDRESS_1_city", "Teststadt"], ["#german", "12"]],
    slots:[["#attachmentFile", [cv.name, letter.name, certificate.name]], ["#consentOfLegalGuardiansAttachmentFile", []]],
  },
};

async function runFixture(t, markup) {
  let writes = 0;
  const server = createServer((request, response) => {
    if (request.method !== "GET") {
      writes++;
      response.writeHead(400).end();
    } else if (request.url === "/application") {
      response.setHeader("Content-Type", "text/html; charset=utf-8");
      response.end('<!doctype html><meta charset="utf-8"><title>Synthetic application</title>' +
        '<main><form id="application-form">' + markup +
        '<label>Unknown required <input name="unanswered" required></label>' +
        '<label>Consent <input type="checkbox" name="consent" required></label>' +
        '<button type="submit">Final Submit</button></form></main><script src="/guard.js"></script>');
    } else if (request.url === "/guard.js") {
      response.setHeader("Content-Type", "text/javascript");
      response.end("document.querySelector('form').addEventListener('input', () => {" +
        "fetch('/unexpected', {method:'POST', body:'synthetic only'}).catch(() => {" +
        "document.body.dataset.blocked='yes';});}, {once:true});" +
        "document.querySelector('button').addEventListener('click', () => document.body.dataset.submit='clicked');");
    } else response.writeHead(404).end();
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  let browser;
  t.after(async () => {
    await browser?.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  });
  browser = await chromium.launch({channel:"chrome", chromiumSandbox:true, headless:process.env.APPLIER_HEADED_TEST !== "1"});
  const context = await browser.newContext({serviceWorkers:"block"});
  return {context, destination:"http://127.0.0.1:" + server.address().port + "/application",
    writes:() => writes};
}

for (const [adapter, expected] of Object.entries(cases)) {
  test(adapter + " fills known values, selects only matched PDFs and leaves its form editable", async t => {
    const {context, destination, writes} = await runFixture(t, expected.markup);
    const calls = [];
    const result = await preparePortal(context, destination, {
      progress:phase => calls.push(phase),
      authorize:async action => {
        calls.push(action);
        return action === "fill_form" ? expected.answers : expected.documents;
      },
    }, {fixtureAdapter:adapter});
    const page = context.pages().at(-1);
    assert.deepEqual(calls, ["Opening application page", "Verifying form", "Filling personal information",
      "fill_form", "Attaching documents", "upload"]);
    assert.deepEqual(result.remaining, expected.remaining);
    assert.equal(result.manual, true);
    for (const [selector, value] of expected.fields) assert.equal(await page.locator(selector).inputValue(), value);
    for (const [selector, names] of expected.slots) {
      const actual = await page.locator(selector).evaluate(el => Array.from(el.files, item => item.name));
      assert.deepEqual(actual, names);
    }
    if (expected.check) assert.equal(await page.locator(expected.check).isChecked(), true);
    assert.equal(await page.getByLabel("Unknown required").inputValue(), "");
    assert.equal(await page.getByLabel("Consent", {exact:true}).isChecked(), false);
    await page.locator('body[data-blocked=yes]').waitFor({state:"attached"});
    assert.equal(await page.locator("body").getAttribute("data-submit"), null);
    assert.equal(writes(), 0);
    const first = page.locator(expected.fields[0][0]);
    await first.fill("Edited by candidate");
    assert.equal(await first.inputValue(), "Edited by candidate");
  });
}

test("Reply stops on an active challenge before requesting approved data", async t => {
  const {context, destination, writes} = await runFixture(t, cases.reply.markup +
    '<iframe src="https://www.google.com/recaptcha/api2/bframe"></iframe>');
  const actions = [];
  await assert.rejects(preparePortal(context, destination, {
    progress:() => {}, authorize:action => actions.push(action),
  }, {fixtureAdapter:"reply"}), /CAPTCHA/);
  assert.deepEqual(actions, []);
  assert.equal(writes(), 0);
});

test("Portal worker refuses external fixture destinations and unlisted employer URLs", async () => {
  const neverUsed = {};
  await assert.rejects(preparePortal(neverUsed, "https://example.invalid/application", {}, {fixtureAdapter:"msg"}),
    /no enabled browser adapter/);
  await assert.rejects(preparePortal(neverUsed, "https://example.invalid/application", {}), /no enabled browser adapter/);
});
