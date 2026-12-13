"use strict";

const {createInterface} = require("node:readline");
const {openProfile} = require("./autofill.cjs");
const {preparePersonio} = require("./personio.cjs");
const {preparePortal} = require("./portals.cjs");
const personio = require("./profiles.cjs").loadProfile("personio");
const fixture = process.argv[3];

const lines = createInterface({input:process.stdin, crlfDelay:Infinity});
const send = result => process.stdout.write(JSON.stringify(result) + "\n");
let context;
let running = false;
let reply;

async function start(message) {
  running = true;
  try {
    if (!context) {
      send({browser:"Opening Chrome"});
      try {
        context = await openProfile(process.argv[2]);
      } catch {
        send({browser:"Chrome is closed"});
        throw new Error("Chrome could not open the dedicated profile. Close any previous Applier Chrome window and retry.");
      }
      send({browser:"Chrome is open"});
      context.once("close", () => { context = undefined; send({browser:"Chrome is closed"}); });
    }
    if (fixture && message.destination !== fixture) throw new Error("The synthetic worker cannot open this destination.");
    const job = {
      progress:phase => send({phase}),
      authorize:action => new Promise((resolve, reject) => {
        reply = data => data.action === action && data.allowed === true ?
          resolve(data.value) : reject(new Error("The current job approval changed or was revoked."));
        send({authorize:action});
      })
    };
    const result = fixture || message.destination === personio.destination
      ? await preparePersonio(context, message.destination, job, {fixture:Boolean(fixture), report:true})
      : await preparePortal(context, message.destination, job);
    send({ready:true, ...result});
  } catch (error) {
    const text = error.message.split("\n")[0];
    send({error:text.length < 240 && !text.includes(":") ? text :
      "Chrome could not complete this form step. Inspect the tab before retrying."});
  } finally {
    running = false;
    reply = undefined;
  }
}

lines.on("line", line => {
  const message = JSON.parse(line);
  if (reply) {
    const deliver = reply;
    reply = undefined;
    deliver(message);
  } else if (!running && message.start === true) {
    void start(message);
  }
});
lines.on("close", () => { void context?.close(); });
