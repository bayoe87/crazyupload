// Inspeksi UI aplikasi lewat Chrome DevTools Protocol.
// Pemakaian:
//   node scripts/cdp.mjs "document.title"
//   node scripts/cdp.mjs -f expr.js        (baca ekspresi dari file)
//   KLIPKU_CDP_PORT=9333 node scripts/cdp.mjs "..."
// Mengembalikan nilai JSON dari Runtime.evaluate (returnByValue + awaitPromise).
import { readFileSync } from 'node:fs';

const port = process.env.KLIPKU_CDP_PORT || '9222';
let expr = process.argv[2];
if (expr === '-f') expr = readFileSync(process.argv[3], 'utf8');
if (!expr) {
  console.error('Usage: node scripts/cdp.mjs "<js>" | -f <file.js>');
  process.exit(2);
}

const targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
const page = targets.find((t) => t.type === 'page' && /index\.html/.test(t.url))
  || targets.find((t) => t.type === 'page');
if (!page) {
  console.error('Tidak ada page target — aplikasi berjalan dengan remote debugging?');
  process.exit(1);
}

const ws = new WebSocket(page.webSocketDebuggerUrl);
const result = await new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(new Error('timeout 15 dtk')), 15000);
  ws.onopen = () => ws.send(JSON.stringify({
    id: 1, method: 'Runtime.evaluate',
    params: { expression: expr, returnByValue: true, awaitPromise: true },
  }));
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id === 1) { clearTimeout(timer); resolve(msg); }
  };
  ws.onerror = (e) => { clearTimeout(timer); reject(new Error('websocket error')); };
});
ws.close();

const r = result.result;
if (r.exceptionDetails) {
  console.error('EXCEPTION:', JSON.stringify(r.exceptionDetails.exception?.description
    || r.exceptionDetails.text, null, 2));
  process.exit(1);
}
console.log(JSON.stringify(r.result?.value ?? r.result, null, 2));
