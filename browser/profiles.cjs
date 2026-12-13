"use strict";

const {existsSync} = require("node:fs");
const {join} = require("node:path");

exports.loadProfile = function loadProfile(name) {
  const local = join(__dirname, `${name}.local.json`);
  return require(existsSync(local) ? local : join(__dirname, `${name}.json`));
};
