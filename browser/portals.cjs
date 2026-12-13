"use strict";

const profiles = require("./profiles.cjs").loadProfile("portals");
const {hash} = require("./autofill.cjs");

function comparable(value) {
  return value.trim().replace(/[\s:*]+$/u, "").replace(/\s+/gu, " ");
}

async function labelMatches(control, expected) {
  if (!expected) return true;
  const labels = await control.evaluate(element => [
    ...(Array.from(element.labels || []).map(label => label.innerText)),
    element.getAttribute("aria-label") || "",
    element.getAttribute("placeholder") || "",
    element.closest("label")?.getAttribute("title") || "",
  ]);
  return labels.some(label => comparable(label) === comparable(expected));
}

async function fieldControl(page, field) {
  const control = page.locator(field.selector);
  if (await control.count() !== 1 || !(await control.isEnabled())) return null;
  const matches = await control.evaluate((element, type) =>
    type === "select" ? element instanceof HTMLSelectElement && !element.multiple :
      element instanceof HTMLInputElement && element.type === type, field.type);
  if (!matches || !(await labelMatches(control, field.label))) return null;
  if (field.type !== "select" && (!(await control.isVisible()) || !(await control.isEditable()))) return null;
  return control;
}

async function writeField(page, field, value) {
  if (field.type === "radio") {
    const choices = page.locator(field.selector).and(page.getByRole("radio", {name:value, exact:true}));
    if (await choices.count() !== 1 || !(await choices.isEnabled())) return false;
    await choices.check({timeout:2500});
    return await choices.isChecked();
  }
  const control = await fieldControl(page, field);
  if (!control) return false;
  if (field.type === "select") {
    const options = await control.evaluate((element, text) => Array.from(element.options)
      .filter(option => !option.disabled && option.text.trim() === text).map(option => option.value), value);
    if (options.length !== 1 || !options[0]) return false;
    await control.selectOption({value:options[0]}, {force:true, timeout:2500});
    return await control.inputValue() === options[0];
  }
  if (field.prefix) {
    const prefix = page.locator(field.prefix);
    const number = value.replace(/[\s().-]/g, "");
    if (!/^\+\d{7,15}$/.test(number) || await prefix.count() !== 1 || !(await prefix.isEnabled())) return false;
    const codes = await prefix.evaluate(element => element instanceof HTMLSelectElement && !element.multiple ?
      Array.from(element.options).filter(option => !option.disabled).map(option => option.value) : []);
    const code = codes.filter(code => /^\+\d{1,4}$/.test(code) && number.startsWith(code))
      .sort((a, b) => b.length - a.length)[0];
    if (!code || codes.filter(item => item === code).length !== 1) return false;
    await prefix.selectOption({value:code}, {timeout:2500});
    value = number.slice(code.length);
  }
  await control.fill(value, {timeout:2500});
  return (await control.inputValue()) === value;
}

function invisibleCaptchaAnchor(url) {
  return url.protocol === "https:" && ["www.google.com", "www.recaptcha.net"].includes(url.hostname) &&
    /^\/recaptcha\/(?:api2|enterprise)\/anchor$/.test(url.pathname) && url.searchParams.get("size") === "invisible";
}

async function challengePresent(page, allowInvisibleCaptcha) {
  if (await page.locator("input[type=password]:visible, [data-gate]:visible").count()) return true;
  const captcha = page.locator("iframe[src*='captcha' i]:visible, iframe[src*='challenges.cloudflare.com']:visible");
  const frames = await captcha.evaluateAll(items => items.map(frame => frame.src));
  return frames.some(src => !allowInvisibleCaptcha || !invisibleCaptchaAnchor(new URL(src)));
}

function loopbackFixture(destination) {
  return /^http:\/\/127\.0\.0\.1:\d+\/application$/.test(destination);
}

async function preparePortal(context, destination, job, {fixtureAdapter} = {}) {
  const profile = fixtureAdapter && loopbackFixture(destination) ? profiles[fixtureAdapter] :
    Object.values(profiles).find(item => item.enabled && item.destination === destination);
  if (!profile || (fixtureAdapter && !loopbackFixture(destination))) {
    throw new Error("This destination has no enabled browser adapter.");
  }
  const page = await context.newPage();
  const origin = new URL(destination).origin;
  let frozen = false;
  let handedOver = false;
  const traffic = async route => {
    const request = route.request();
    const target = new URL(request.url());
    const publicAsset = ["script", "stylesheet", "font", "image"].includes(request.resourceType()) &&
      (target.protocol === "https:" || (fixtureAdapter && target.origin === origin));
    const sameOriginRead = target.origin === origin && ["fetch", "xhr"].includes(request.resourceType());
    const captchaInit = !fixtureAdapter && profile.allowInvisibleCaptcha && invisibleCaptchaAnchor(target);
    const initialRequest = request.isNavigationRequest() ? request.url() === destination || captchaInit :
      publicAsset || sameOriginRead;
    if (!frozen && request.method() === "GET" && initialRequest) await route.continue();
    else await route.abort();
  };
  await page.route("**/*", traffic);
  await page.routeWebSocket("**/*", socket => {
    if (handedOver) socket.connectToServer();
    else socket.close();
  });

  async function verify({anchors = false} = {}) {
    if (page.url() !== destination) throw new Error("The exact employer destination changed.");
    if (await challengePresent(page, profile.allowInvisibleCaptcha)) {
      throw new Error("The employer form requires manual sign-in or a CAPTCHA.");
    }
    if (anchors && (!(await fieldControl(page, profile.fields.Vorname)) || !(await fieldControl(page, profile.fields.Nachname)))) {
      throw new Error("The expected employer form was not found or its controls have changed.");
    }
  }

  try {
    job.progress("Opening application page");
    const response = await page.goto(destination, {waitUntil:"domcontentloaded", timeout:16000});
    if (!response?.ok()) throw new Error("The employer application page did not open.");
    job.progress("Verifying form");
    await page.locator(profile.fields.Vorname.selector).waitFor({state:"visible", timeout:18000});
    await verify({anchors:true});
    frozen = true;
    await context.setOffline(true);

    job.progress("Filling personal information");
    const answers = await job.authorize("fill_form");
    const remaining = [], attached = [];
    for (const [label, value] of Object.entries(answers)) {
      const field = Object.hasOwn(profile.fields, label) && profile.fields[label];
      if (!field || typeof value !== "string" ||
          (field.choices && !Object.values(field.choices).includes(value))) {
        throw new Error("An answer is outside the reviewed form scope.");
      }
      await verify();
      try {
        if (await writeField(page, field, value)) continue;
      } catch {
        // A widget can reject an otherwise valid approved value. Leave that field for the candidate.
      }
      remaining.push(label);
    }

    job.progress("Attaching documents");
    await verify();
    const documents = await job.authorize("upload");
    for (const [category, slot] of Object.entries(profile.uploads)) {
      await verify();
      const items = documents.filter(document => document.category === category);
      if (!items.length) continue;
      const input = page.locator(slot.selector);
      if (await input.count() !== 1 || !(await input.isEnabled()) || !(await labelMatches(input, slot.label))) {
        remaining.push(...items.map(document => "Attach manually: " + document.name));
        continue;
      }
      const fileControl = await input.evaluate(element => ({
        isFile: element instanceof HTMLInputElement && element.type === "file",
        multiple: element.multiple, accept: element.accept,
      }));
      const accepts = fileControl.accept.toLowerCase().split(",").map(value => value.trim());
      if (!fileControl.isFile || (fileControl.accept && !accepts.includes(".pdf") && !accepts.includes("application/pdf"))) {
        remaining.push(...items.map(document => "Attach manually: " + document.name));
        continue;
      }
      const limit = fileControl.multiple ? (slot.capacity ?? items.length) : 1;
      const selected = items.slice(0, limit);
      const files = selected.map(document => {
        const bytes = Buffer.from(document.data, "base64");
        if (!/\.pdf$/i.test(document.name) || hash(bytes) !== document.sha256) {
          throw new Error("An approved PDF is missing or has changed.");
        }
        return {name:document.name, mimeType:"application/pdf", buffer:bytes};
      });
      try {
        await input.setInputFiles(files, {timeout:3500});
      } catch {
        remaining.push(...items.map(document => "Attach manually: " + document.name));
        continue;
      }
      const retained = await input.evaluate(element => Array.from(element.files, file => file.name)).catch(() => []);
      for (const document of items) {
        if (retained.includes(document.name)) attached.push(document.name);
        else remaining.push("Attach manually: " + document.name);
      }
    }
    await verify();
    return {manual:true, remaining, attached};
  } finally {
    handedOver = true;
    if (!page.isClosed()) await page.unroute("**/*", traffic);
    if (frozen && context.pages().length) await context.setOffline(false);
    if (!page.isClosed()) await page.bringToFront().catch(() => {});
  }
}

module.exports = {preparePortal};
