"use strict";

const {createServer} = require("node:http");
const {once} = require("node:events");

const DOCUMENT = Buffer.from("%PDF-1.4\n% Synthetic attachment for Applier tests\n%%EOF\n");

async function startFixture(mode = "normal") {
  let submissions = 0;
  const server = createServer((request, response) => {
    response.setHeader("Content-Security-Policy", "default-src 'none'; form-action 'self'; base-uri 'none'");
    response.setHeader("Content-Type", "text/html; charset=utf-8");
    if (request.method === "POST") {
      submissions++;
      response.writeHead(400).end("A synthetic submission was received unexpectedly.");
      return;
    }
    if (request.url === "/authenticate" && mode === "authentication") {
      response.setHeader("Set-Cookie", "fixture_login=yes; HttpOnly; SameSite=Strict; Max-Age=3600");
      response.writeHead(303, {Location:"/application"}).end();
      return;
    }
    if (request.url !== "/application") {
      response.writeHead(404).end();
      return;
    }
    response.write("<!doctype html><title>Applier synthetic application</title><h1>Synthetic application</h1>");
    if (mode === "captcha") response.write("<p data-gate='captcha'>Synthetic CAPTCHA</p>");
    if (mode === "authentication" && !request.headers.cookie?.includes("fixture_login=yes")) {
      response.end("<p data-gate='authentication'>Synthetic sign-in required</p><a href='/authenticate'>Sign in to the test fixture</a>");
      return;
    }
    response.end(`<form data-applier-fixture action="/submit" method="post" enctype="multipart/form-data">
      <p><label>Candidate name<input name="name" required></label></p>
      <p><label>Available from<input type="date" name="available" required></label></p>
      <p><label>Optional note<input name="note"></label></p>
      <p><label>CV attachment<input type="file" name="cv" required></label></p>
      ${mode === "unexpected" ? '<p><label>New required question<input name="unknown" required></label></p>' : ''}
      ${mode === "declaration" ? '<p><label data-declaration><input type="checkbox" required>Confirm declaration</label></p>' : ''}
      <button type="submit">Submit (human only)</button>
    </form>`);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return {origin:`http://127.0.0.1:${server.address().port}`, submissions:() => submissions,
    close:() => new Promise(resolve => {
      server.close(resolve);
      server.closeAllConnections();
    })};
}

module.exports = {DOCUMENT, startFixture};
