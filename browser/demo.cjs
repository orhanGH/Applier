"use strict";

const {resolve} = require("node:path");
const {once} = require("node:events");
const {createInterface} = require("node:readline/promises");
const {hash, makeFixtureReview, openProfile, prepareFixture} = require("./autofill.cjs");
const {DOCUMENT, startFixture} = require("./fixture.cjs");

async function main() {
  const mode = process.argv[2] || "normal";
  if (!["normal", "authentication", "captcha", "unexpected", "declaration"].includes(mode)) {
    throw new Error("Choose a supported synthetic scenario.");
  }
  const site = await startFixture(mode);
  const terminal = createInterface({input:process.stdin, output:process.stdout});
  let context;
  try {
    const packet = makeFixtureReview(site.origin, DOCUMENT);
    const digest = hash(JSON.stringify(packet));
    const confirmation = "PREPARE SYNTHETIC " + digest.slice(0, 8);
    process.stdout.write(JSON.stringify(packet, null, 2) + "\n");
    const answer = await terminal.question("To approve this synthetic fixture, type " + confirmation + ": ");
    if (answer !== confirmation) return;
    context = await openProfile(resolve(__dirname, "../.chrome_profile/applier-fixtures"));
    let result = await prepareFixture(context, packet, digest, DOCUMENT);
    if (result.reason?.startsWith("Sign in manually")) {
      process.stdout.write(result.reason + "\n");
      const resume = await terminal.question("After signing in yourself, type RECHECK to inspect the form again: ");
      if (resume === "RECHECK") result = await prepareFixture(context, packet, digest, DOCUMENT);
    }
    process.stdout.write((result.reason || "Synthetic form is filled and open for your inspection.") + "\n");
    process.stdout.write("Close the browser when finished. The pilot never clicks Submit.\n");
    await once(context, "close");
    process.stdout.write("Synthetic POST requests observed: " + site.submissions() + "\n");
  } finally {
    terminal.close();
    await context?.close();
    await site.close();
  }
}

main().catch(error => {
  process.stderr.write(error.message + "\n");
  process.exitCode = 1;
});
