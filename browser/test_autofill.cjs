"use strict";

const assert = require("node:assert/strict");
const {mkdir, mkdtemp, realpath, rm} = require("node:fs/promises");
const {dirname, join, resolve} = require("node:path");
const test = require("node:test");
const {hash, makeFixtureReview, openProfile, prepareFixture} = require("./autofill.cjs");
const {DOCUMENT, startFixture} = require("./fixture.cjs");

async function environment(t, mode) {
  const profileRoot = resolve(__dirname, "../.chrome_profile");
  await mkdir(profileRoot, {recursive:true});
  const parent = await realpath(profileRoot);
  const directory = await mkdtemp(join(parent, "test-fixture-"));
  const site = await startFixture(mode);
  let context;
  t.after(async () => {
    await context?.close();
    await site.close();
    const checked = await realpath(directory);
    if (dirname(checked) !== parent) throw new Error("Synthetic profile resolved outside its test directory.");
    await rm(checked, {recursive:true, force:true, maxRetries:5});
  });
  context = await openProfile(directory, {headless:process.env.APPLIER_HEADED_TEST !== "1"});
  const packet = makeFixtureReview(site.origin, DOCUMENT);
  return {site, directory, context, packet, digest:hash(JSON.stringify(packet))};
}

test("requires exact scope and permits only synthetic localhost destinations", async () => {
  const packet = makeFixtureReview("http://127.0.0.1:8768", DOCUMENT);
  const digest = hash(JSON.stringify(packet));
  await assert.rejects(prepareFixture(null, packet, null, DOCUMENT), /Approval/);
  await assert.rejects(prepareFixture(null, {...packet, answers:{name:"Changed"}}, digest, DOCUMENT), /Approval/);
  await assert.rejects(prepareFixture(null, packet, digest, Buffer.from("changed")), /document has changed/);
  const external = {...packet, destination:"https://example.invalid/application"};
  await assert.rejects(prepareFixture(null, external, hash(JSON.stringify(external)), DOCUMENT), /loopback/);
});

test("fills verified fields and selects the exact file without submitting", async t => {
  const {site, context, packet, digest} = await environment(t);
  const {page, status} = await prepareFixture(context, packet, digest, DOCUMENT);
  assert.equal(status, "ready");
  assert.equal(await page.getByLabel("Candidate name").inputValue(), packet.answers.name);
  assert.equal(await page.getByLabel("Available from").inputValue(), packet.answers.available);
  assert.equal(await page.getByLabel("Optional note").inputValue(), "");
  const attached = await page.getByLabel("CV attachment").evaluate(async element => ({
    name:element.files[0].name, bytes:[...new Uint8Array(await element.files[0].arrayBuffer())],
  }));
  assert.equal(attached.name, packet.document.name);
  assert.equal(hash(Buffer.from(attached.bytes)), packet.document.sha256);
  assert.equal(await page.getByRole("button", {name:"Submit (human only)"}).isVisible(), true);
  assert.equal(site.submissions(), 0);
});

test("stops before writing for CAPTCHA, unknown fields, and declarations", async t => {
  for (const [mode, pattern] of [["captcha", /CAPTCHA/], ["unexpected", /unexpected field/],
    ["declaration", /declaration/]]) {
    await t.test(mode, async subtest => {
      const {site, context, packet, digest} = await environment(subtest, mode);
      const result = await prepareFixture(context, packet, digest, DOCUMENT);
      assert.equal(result.status, "blocked");
      assert.match(result.reason, pattern);
      assert.equal(await result.page.getByLabel("Candidate name").inputValue(), "");
      assert.equal(await result.page.getByLabel("CV attachment").inputValue(), "");
      assert.equal(site.submissions(), 0);
    });
  }
});

test("pauses for authentication and retains the synthetic session after reopening", async t => {
  const {site, context, directory, packet, digest} = await environment(t, "authentication");
  const before = await prepareFixture(context, packet, digest, DOCUMENT);
  assert.equal(before.status, "blocked");
  assert.match(before.reason, /Sign in manually/);
  // The fixture grants a fake session here to model the browser state after a person signs in.
  await context.request.get(new URL("/authenticate", site.origin).href);
  await context.close();
  const reopened = await openProfile(directory, {headless:process.env.APPLIER_HEADED_TEST !== "1"});
  try {
    const result = await prepareFixture(reopened, packet, digest, DOCUMENT);
    assert.equal(result.status, "ready");
    assert.equal(site.submissions(), 0);
  } finally {
    await reopened.close();
  }
});
