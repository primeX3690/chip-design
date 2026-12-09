// Minimal DOM stub + real fetch against a running cloud server: executes cloud/static/index.html's script end to end (init, login, submit, poll, result, chart).
// usage: node dashboard_smoke.js <index.html> <base-url> <token>
const fs = require("fs");
const [, , htmlPath, base, token] = process.argv;
const html = fs.readFileSync(htmlPath, "utf8");
const script = /<script>([\s\S]*?)<\/script>/.exec(html)[1];
const ids = [...html.matchAll(/id="([^"]+)"/g)].map(m => m[1]);
class Node_ { constructor(tag) { this.tagName = tag; this.children = []; this.attrs = {}; this.style = {}; this.listeners = {}; this.hidden = false; this.value = ""; this.textContent_ = ""; this.dataset = {};
    this.classList = { toggle: (c, on) => { this.cls = this.cls || new Set(); on ? this.cls.add(c) : this.cls.delete(c); } }; this.files = []; }
  set textContent(v) { this.textContent_ = String(v); this.children = []; } get textContent() { return this.textContent_ + this.children.map(c => c.textContent !== undefined ? c.textContent : "").join(""); }
  append(...k) { for (const c of k) this.children.push(typeof c === "string" ? { textContent: c } : c); } replaceChildren(...k) { this.children = []; this.append(...k); }
  setAttribute(k, v) { this.attrs[k] = v; } addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); } click() { (this.listeners.click || []).forEach(f => f({})); }
  set className(v) { this.cls = new Set(String(v).split(" ")); } remove() {} }
const errors = [];
const els = {}; for (const id of ids) { const n = new Node_("div"); n.id = id; els[id] = n; }
els.types.children = ["rtl", "yosys_json", "bench"].map(t => { const b = new Node_("button"); b.dataset.t = t; return b; });
els.target.value = process.argv[5] || "RL-Auto"; els.period.value = "3"; els.top.value = "m"; els.token.value = token;
els.vfile.files = [{ text: "module m(input a,b,output y); assign y=a^b; endmodule" }];
global.document = { getElementById: (id) => els[id], createElement: (t) => new Node_(t), createElementNS: (ns, t) => new Node_(t), createTextNode: (s) => ({ textContent: String(s) }), body: new Node_("body") };
global.Node = class {}; Object.defineProperty(global.Node, Symbol.hasInstance, { value: (o) => o instanceof Node_ || (o && o.textContent !== undefined && !(typeof o === "string")) });
global.localStorage = { getItem: () => token, setItem() {} }; URL.createObjectURL = () => "blob:x"; global.Blob = class {};
global.FileReader = class { readAsText(f) { setTimeout(() => { this.result = f.text; this.onload(); }, 0); } };
const realFetch = globalThis.fetch.bind(globalThis); globalThis.fetch = async (p, o) => { try { return await realFetch(String(p).startsWith("http") ? p : base + p, o); } catch (e) { errors.push("fetch " + p + ": " + e.message + " cause=" + (e.cause && e.cause.message)); throw e; } };
global.setInterval = (f, t) => 0; global.clearInterval = () => {};
process.on("unhandledRejection", (e) => { errors.push(String(e)); });
(async () => {
  eval(script + "\n;globalThis.__S = S; globalThis.__submit = submit; globalThis.__tick = tick; globalThis.__refresh = [refreshAccount, refreshJobs];");
  await new Promise(r => setTimeout(r, 800));
  const bal = els.bal.textContent; if (!/credits/.test(bal)) errors.push("balance not shown: " + bal);
  els.submit.click(); await new Promise(r => setTimeout(r, 500));
  if (els.msg.textContent) errors.push("submit error: " + els.msg.textContent);
  for (let i = 0; i < 160 && !(__S.sel && !els.result.hidden); i++) { await new Promise(r => setTimeout(r, 500)); await __tick(); }
  if (els.result.hidden) errors.push("result never shown: " + els.errbox.textContent + " | " + els.dtitle.textContent);
  else { if (els.kpis.children.length < 6) errors.push("kpis missing"); if (els.chart.children.length < 4) errors.push("chart not drawn"); if (!els.receipt.children.length) errors.push("receipt missing"); if (!els.arts.children.length) errors.push("artifact links missing"); }
  console.log(JSON.stringify({ title: els.dtitle.textContent, kpis: els.kpis.children.length, chart_nodes: els.chart.children.length, receipt_nodes: els.receipt.children.length, artifacts: els.arts.children.length, errors }));
  process.exit(errors.length ? 1 : 0);
})();
