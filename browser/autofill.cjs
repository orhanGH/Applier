"use strict";

const {createHash} = require("node:crypto");
const {existsSync} = require("node:fs");
const {join} = require("node:path");
const {chromium} = require("playwright");

const FIXTURE = "applier-synthetic-v1";
const CONTROLS = [
  {name:"name", type:"text", label:"Candidate name", required:true},
  {name:"available", type:"date", label:"Available from", required:true},
  {name:"note", type:"text", label:"Optional note", required:false},
  {name:"cv", type:"file", label:"CV attachment", required:true},
];

function hash(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function checkFixture(packet, approvedDigest, document) {
  if (packet.id !== FIXTURE || approvedDigest !== hash(JSON.stringify(packet))) {
    throw new Error("Approval of the exact synthetic review is required.");
  }
  const url = new URL(packet.destination);
  if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || !url.port ||
      url.pathname !== "/application" || url.search || url.hash || url.username || url.password) {
    throw new Error("The browser pilot only accepts its loopback fixture.");
  }
  if (packet.document.name !== "Synthetic CV.pdf" || packet.document.sha256 !== hash(document)) {
    throw new Error("The synthetic document has changed.");
  }
  if (Object.keys(packet.answers).some(name => !["name", "available", "note"].includes(name)) ||
      !packet.answers.name || !/^\d{4}-\d{2}-\d{2}$/.test(packet.answers.available)) {
    throw new Error("The synthetic answers do not match the reviewed fields.");
  }
  return url;
}

function makeFixtureReview(origin, document) {
  return {id:FIXTURE, destination:new URL("/application", origin).href,
    answers:{name:"Synthetic Candidate", available:"2027-03-01"},
    document:{name:"Synthetic CV.pdf", sha256:hash(document)}};
}

async function openProfile(directory, {headless = false} = {}) {
  const chrome = process.platform === "win32" && [
    process.env.ProgramFiles, process.env["ProgramFiles(x86)"], process.env.LOCALAPPDATA,
  ].filter(Boolean).map(root => join(root, "Google", "Chrome", "Application", "chrome.exe")).find(existsSync);
  if (process.platform === "win32" && !chrome) throw new Error("Installed Google Chrome was not found.");
  return chromium.launchPersistentContext(directory, {
    channel:"chrome", ...(chrome ? {executablePath:chrome} : {}), headless, chromiumSandbox:true, acceptDownloads:false,
    serviceWorkers:"block", timeout:15000
  });
}

async function verifyForm(page, expected) {
  if (page.url() !== expected.href) return "The fixture destination changed.";
  if (await page.locator("[data-gate='captcha'], iframe[src*='captcha']").count()) return "CAPTCHA requires manual handling.";
  if (await page.locator("[data-gate='authentication'], input[type='password']").count()) return "Sign in manually, then review the form again.";
  if (await page.locator("[data-declaration], input[type='checkbox']").count()) return "An unverified declaration requires manual review.";
  const form = page.locator("form[data-applier-fixture]");
  if (await form.count() !== 1 || await page.locator("form").count() !== 1) return "The expected form was not found.";
  const shape = await form.evaluate(element => ({
    action:element.action,
    method:element.method,
    controls:[...element.elements].filter(control => !["submit", "button", "reset"].includes(control.type))
      .map(control => ({name:control.name, type:control.type, required:control.required,
        label:[...control.labels || []].map(label => label.textContent.trim()).join(" "), disabled:control.disabled}))
  }));
  if (shape.action !== new URL("/submit", expected).href || shape.method !== "post" ||
      shape.controls.length !== CONTROLS.length || shape.controls.some(control =>
        control.disabled || !CONTROLS.some(expectedControl => Object.keys(expectedControl)
          .every(key => expectedControl[key] === control[key])))) {
    return "An unexpected field or form change requires manual review.";
  }
  const names = new Set(shape.controls.map(control => control.name));
  return names.size === CONTROLS.length ? "" : "The form contains duplicate fields.";
}

async function prepareFixture(context, packet, approvedDigest, document) {
  const destination = checkFixture(packet, approvedDigest, document);
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const guard = async route => {
    const request = route.request();
    if (request.method() === "GET" &&
        [destination.href, new URL("/favicon.ico", destination).href].includes(request.url())) {
      await route.continue();
    } else await route.abort();
  };
  await page.route("**/*", guard);
  await page.routeWebSocket("**/*", socket => socket.close());
  try {
    await page.goto(destination.href, {waitUntil:"domcontentloaded", timeout:10000});
    let problem = await verifyForm(page, destination);
    if (problem) return {page, status:"blocked", reason:problem};
    for (const [field, value] of Object.entries(packet.answers)) {
      await page.locator(`[name="${field}"]`).fill(value);
    }
    problem = await verifyForm(page, destination);
    if (problem) return {page, status:"blocked", reason:problem};
    await page.locator('input[name="cv"]').setInputFiles({
      name:packet.document.name, mimeType:"application/pdf", buffer:document,
    });
    return {page, status:"ready"};
  } finally {
    // User-driven navigation and submission are possible after the handoff.
    await page.unroute("**/*", guard);
  }
}

module.exports = {hash, makeFixtureReview, openProfile, prepareFixture};
