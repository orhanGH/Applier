"use strict";

const assert = require("node:assert/strict");
const {createServer} = require("node:http");
const {once} = require("node:events");
const {mkdir, mkdtemp, realpath, rm} = require("node:fs/promises");
const {dirname, join, resolve} = require("node:path");
const test = require("node:test");
const profile = require("./personio.json");
const {hash, openProfile} = require("./autofill.cjs");
const {DOCUMENT} = require("./fixture.cjs");
const {preparePersonio} = require("./personio.cjs");

async function fixture(t) {
  const root = resolve(__dirname, "../.chrome_profile");
  await mkdir(root, {recursive:true});
  const parent = await realpath(root);
  const directory = await mkdtemp(join(parent, "test-personio-"));
  let context, received = 0, mode = "normal";
  const server = createServer((request, response) => {
    if (request.method !== "GET") {
      received++;
      response.writeHead(400).end();
      return;
    }
    if (request.url !== "/application") {
      response.writeHead(404).end();
      return;
    }
    const fields = Object.values(profile.fields).map(field =>
      `<label for="field-${field.name}">${field.label}${field.required ? " *" : ""}</label>
      <input id="field-${field.name}" type="${field.type}" name="${field.name}" ${field.required ? "required" : ""}>`).join("");
    const files = Object.values(profile.uploads).map(file =>
      `<input type="file" id="${file.id}" name="${file.name}" aria-label="${file.label}" accept=".pdf,.docx" multiple>`).join("");
    const gate = mode === "captcha" ? '<p data-gate="captcha">CAPTCHA</p>' : "";
    response.writeHead(200, {"Content-Type":"text/html; charset=utf-8"});
    response.end(`<!doctype html><title>Synthetic Personio</title>${gate}<form action="/submit" method="post">
      ${fields}${files}<label>Unreviewed question<input name="custom" required></label>
      <label>Talent pool consent<input type="checkbox" name="talent_pool"></label><button>Submit</button></form>
      <script>
        document.querySelector('#field-first_name').addEventListener('input', () => {
          fetch('/submit', {method:'POST', body:'must remain local'}).catch(() => {
            document.body.dataset.attempt = 'blocked';
          });
        });
      </script>`);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(async () => {
    await context?.close();
    server.closeAllConnections();
    await new Promise(done => server.close(done));
    const checked = await realpath(directory);
    if (dirname(checked) !== parent) throw new Error("Synthetic profile resolved outside its test directory.");
    await rm(checked, {recursive:true, force:true, maxRetries:5});
  });
  context = await openProfile(directory, {headless:process.env.APPLIER_HEADED_TEST !== "1"});
  return {context, destination:`http://127.0.0.1:${server.address().port}/application`,
    submissions:() => received, captcha:() => {mode = "captcha";}};
}

test("Personio verifies controls, asks for separate approval checks, and leaves each tab open", async t => {
  const {context, destination, submissions, captcha} = await fixture(t);
  const steps = [];
  const answers = {Vorname:"Synthetic", Nachname:"Candidate", Email:"fixture@example.invalid",
    "Verfügbar ab":"01.03.2027", "Gehaltsvorstellung (brutto/Jahr)":"50.000 EUR"};
  const document = {category:"cv", name:"Synthetic CV.pdf", sha256:hash(DOCUMENT), data:DOCUMENT.toString("base64")};
  const adapter = {
    progress:phase => steps.push(phase),
    authorize:async action => {
      steps.push(action);
      return action === "fill_form" ? answers : [document];
    },
  };
  assert.deepEqual(await preparePersonio(context, destination, adapter, {fixture:true}), {manual:true});
  assert.deepEqual(steps, ["Opening application page", "Verifying form", "Filling personal information", "fill_form",
    "Attaching documents", "upload"]);
  const applied = context.pages().at(-1);
  assert.equal(await applied.locator("#field-first_name").inputValue(), answers.Vorname);
  assert.equal(await applied.getByLabel("Unreviewed question").inputValue(), "");
  assert.equal(await applied.getByLabel("Talent pool consent").isChecked(), false);
  assert.equal(await applied.locator("#field-phone").inputValue(), "");
  const attached = await applied.locator("#doc-input-cv").evaluate(async input =>
    [...new Uint8Array(await input.files[0].arrayBuffer())]);
  assert.equal(hash(Buffer.from(attached)), document.sha256);
  assert.equal(await applied.getByRole("button", {name:"Submit"}).isVisible(), true);
  await applied.locator('body[data-attempt="blocked"]').waitFor({state:"attached"});
  assert.equal(submissions(), 0);

  captcha();
  steps.length = 0;
  await assert.rejects(preparePersonio(context, destination, adapter, {fixture:true}), /sign-in or CAPTCHA/);
  assert.deepEqual(steps, ["Opening application page", "Verifying form"]);
  assert.equal(applied.isClosed(), false);
  assert.notEqual(context.pages().at(-1), applied);
  assert.equal(submissions(), 0);
});

test("Personio excludes unverified live destinations", async () => {
  await assert.rejects(preparePersonio(null, "https://another.jobs.personio.de/job/1/apply", {}), /verified adapter/);
});
