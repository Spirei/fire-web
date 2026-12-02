import { createHmac } from "node:crypto";
import { createServer } from "node:http";
import { isIP } from "node:net";
import next from "next";

const [mode, hostname, portText] = process.argv.slice(2);
const port = Number(portText);
const secret = process.env.FIRE_INTERNAL_GATEWAY_KEY;
const trusted = new Set((process.env.FIRE_QR_TRUSTED_REVERSE_PROXIES || "").split(",").map((v) => v.trim()).filter(Boolean));
if (!secret || [...trusted].some((value) => !isIP(value))) throw new Error("Invalid Fire gateway configuration");
const application = next({ dev: mode === "dev", hostname, port });
await application.prepare();
const handle = application.getRequestHandler();
const upgrade = application.getUpgradeHandler();

function cleanAddress(value = "") {
  return value.startsWith("::ffff:") && isIP(value.slice(7)) === 4 ? value.slice(7) : value;
}

function source(request) {
  let peer = cleanAddress(request.socket.remoteAddress);
  const chain = request.headers["x-forwarded-for"];
  if (typeof chain === "string" && chain.length <= 2048) {
    for (const hop of chain.split(",").reverse()) {
      if (!trusted.has(peer)) break;
      peer = cleanAddress(hop.trim());
      if (!isIP(peer)) return null;
    }
  }
  // A private socket peer could be a shared gateway. Account, device and
  // ticket budgets still apply when that gateway has no configured trust path.
  if (!isIP(peer) || trusted.has(peer) || peer === "::1" || /^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|f[cd]|fe80:)/i.test(peer)) return null;
  return peer;
}

const server = createServer((request, response) => {
  delete request.headers["x-fire-qr-peer"];
  delete request.headers["x-fire-qr-peer-proof"];
  const pathname = request.url?.split("?", 1)[0];
  if (pathname === "/api/app/auth/qr-login" || pathname === "/api/v2/auth/qr-login") {
    const address = source(request);
    if (address) {
      request.headers["x-fire-qr-peer"] = address;
      request.headers["x-fire-qr-peer-proof"] = createHmac("sha256", secret).update(address).digest("hex");
    }
  }
  void handle(request, response).catch(() => {
    if (response.headersSent) response.destroy();
    else response.writeHead(500).end();
  });
});
server.on("upgrade", (request, socket, head) => { void upgrade(request, socket, head).catch(() => socket.destroy()); });
server.listen(port, hostname);
