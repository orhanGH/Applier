"use strict";

const profile = require("./profiles.cjs").loadProfile("personio");
const {hash} = require("./autofill.cjs");

function isFixture(url) {
  return url.protocol === "http:" && url.hostname === "127.0.0.1" &&
    url.port && url.pathname === "/application" && !url.search && !url.hash && !url.username && !url.password;
}

async function verifyPersonio(page, destination) {
  if (page.url() !== destination) throw new Error("The exact Personio destination changed.");
  if (await page.locator("input[type=password], iframe[src*='captcha' i], [data-gate]").count()) {
    throw new Error("A sign-in or CAPTCHA needs your attention. No automated answer was given.");
  }
  const form = page.locator("form").filter({has:page.locator('input[name="first_name"]')});
  if (await form.count() !== 1) throw new Error("The expected Personio form was not found.");
  const controls = await form.evaluate(element => [...element.elements].map(control => ({
    name:control.name, id:control.id, type:control.type, disabled:control.matches(":disabled"),
    labels:[...control.labels || []].map(label => label.textContent.trim()).join(" "),
    ariaLabel:control.getAttribute("aria-label"),
    accepts:control.accept || "",
    multiple:control.multiple,
  })));
  const mapped = new Set();
  for (const field of Object.values(profile.fields)) {
    const matches = controls.filter(control => control.name === field.name);
    if (matches.length !== 1 || matches[0].disabled || matches[0].type !== field.type ||
        matches[0].id !== "field-" + field.name ||
        matches[0].labels.split("*")[0].trim() !== field.label) {
      throw new Error("A mapped Personio field changed. Review the form manually.");
    }
    mapped.add(field.name);
  }
  for (const upload of Object.values(profile.uploads)) {
    const matches = controls.filter(control => control.name === upload.name);
    if (matches.length !== 1 || matches[0].disabled || matches[0].type !== "file" ||
        matches[0].id !== upload.id || matches[0].ariaLabel !== upload.label ||
        !matches[0].accepts.toLowerCase().split(",").includes(".pdf") || !matches[0].multiple) {
      throw new Error("A Personio document control changed. Review attachments manually.");
    }
    mapped.add(upload.name);
  }
  const unknown = controls.some(control => control.name && !mapped.has(control.name) &&
    !["submit", "button", "reset", "hidden"].includes(control.type));
  return {form, unknown};
}

async function preparePersonio(context, destination, job, {fixture = false, report = false} = {}) {
  const target = new URL(destination);
  if (fixture ? !isFixture(target) : destination !== profile.destination) {
    throw new Error("This Personio destination does not have a verified adapter.");
  }
  const page = await context.newPage();
  let frozen = false;
  const traffic = async route => {
    const request = route.request();
    const url = new URL(request.url());
    const asset = !fixture && ["script", "stylesheet", "font", "image"].includes(request.resourceType()) &&
      ((url.origin === target.origin && url.pathname.startsWith("/_next/static/")) ||
       (url.origin === "https://assets.cdn.personio.de" &&
        url.pathname.startsWith("/artifact-service/personio-jobs/")));
    if (!frozen && request.method() === "GET" && (url.href === destination || asset)) await route.continue();
    else await route.abort();
  };
  await page.route("**/*", traffic);
  await page.routeWebSocket("**/*", socket => socket.close());
  try {
    job.progress("Opening application page");
    const response = await page.goto(destination, {waitUntil:"domcontentloaded", timeout:15000});
    if (!response?.ok()) throw new Error("Personio did not open a usable form. Check the browser tab.");
    job.progress("Verifying form");
    if (!fixture) await page.waitForLoadState("load", {timeout:10000});
    frozen = true;
    await context.setOffline(true);
    const {form, unknown} = await verifyPersonio(page, destination);
    const attached = [];
    job.progress("Filling personal information");
    const answers = await job.authorize("fill_form");
    for (const [label, value] of Object.entries(answers)) {
      if (!Object.hasOwn(profile.fields, label) || typeof value !== "string") {
        throw new Error("A reviewed answer does not match the verified Personio adapter.");
      }
    }
    for (const [label, value] of Object.entries(answers)) {
      await verifyPersonio(page, destination);
      const field = profile.fields[label];
      await form.locator(`#field-${field.name}`).fill(value, {timeout:6000});
    }
    await verifyPersonio(page, destination);
    job.progress("Attaching documents");
    const documents = await job.authorize("upload");
    const grouped = {cv:[], other:[]};
    for (const document of documents) {
      if (!Object.hasOwn(grouped, document.category) || !/\.pdf$/i.test(document.name)) {
        throw new Error("A reviewed document has no verified Personio upload slot.");
      }
      const buffer = Buffer.from(document.data, "base64");
      if (hash(buffer) !== document.sha256) throw new Error("A reviewed document has changed.");
      grouped[document.category].push({name:document.name, mimeType:"application/pdf", buffer});
    }
    if (grouped.cv.length !== 1) throw new Error("The Personio adapter needs exactly one reviewed CV.");
    for (const [category, files] of Object.entries(grouped)) {
      if (!files.length) continue;
      await verifyPersonio(page, destination);
      const input = form.locator(`#${profile.uploads[category].id}`);
      await input.setInputFiles(files, {timeout:6000});
      const names = await input.evaluate(control => [...control.files].map(file => file.name));
      for (const file of files) {
        if (!names.includes(file.name) && !(await form.getByText(file.name, {exact:true}).isVisible())) {
          throw new Error("Personio did not retain a selected attachment. Check the tab manually.");
        }
        attached.push(file.name);
      }
    }
    await page.bringToFront();
    const manual = unknown || Object.entries(profile.fields).some(([label, field]) =>
      field.required && !Object.hasOwn(answers, label));
    return report ? {manual, attached, remaining:unknown ? ["Additional questions on the employer form"] : []} : {manual};
  } finally {
    // The automation is finished. Only the person in the tab can now choose to submit.
    if (!page.isClosed()) await page.unroute("**/*", traffic);
    if (frozen && context.pages().length) await context.setOffline(false);
  }
}

module.exports = {preparePersonio, verifyPersonio};
