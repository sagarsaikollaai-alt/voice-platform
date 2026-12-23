"use strict";
const root = document.getElementById("root");
let S = null, openLead = null, chosen = new Set(), chatSeen = "", toastTimer = 0;

// h("p.soft", {onclick}, "text", child) builds an element. Text is never read as HTML.
function h(spec, ...rest) {
  const [tag, ...cls] = spec.split("."), e = document.createElement(tag || "div");
  if (cls.length) e.className = cls.join(" ");
  if (rest[0] && typeof rest[0] === "object" && !rest[0].nodeType && !Array.isArray(rest[0]))
    for (const [k, v] of Object.entries(rest.shift())) k in e && k !== "list" ? (e[k] = v) : v != null && v !== false && e.setAttribute(k, v);
  e.append(...rest.flat(3).filter(x => x != null && x !== false));
  return e;
}
const inr = paise => "₹" + (paise / 100 || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
// Clients in India see rupees and everyone else sees US dollars. The wallet itself is in paise.
const rupees = paise => S?.usd_rate ? "$" + (paise / 100 / S.usd_rate).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 3 }) : inr(paise);
const region = new Intl.DisplayNames(["en"], { type: "region" });
const countries = codes => codes.map(c => [c, region.of(c) || c]).sort((a, b) => a[1].localeCompare(b[1]));
const when = s => new Date(typeof s === "number" ? s * 1000 : s).toLocaleString([], { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
const who = l => l.name || l.phone;
const field = (label, input) => h("label", label, input);
const check = (text, props) => { const box = h("input", { type: "checkbox", ...props }); return Object.assign(h("label.check", box, h("span", text)), { box }); };
const pick = (options, value, props = {}) => { const s = h("select", props, options.map(o => (Array.isArray(o) ? o : [o, o])).map(([v, text]) => h("option", { value: v }, text))); s.value = value; return s; };
const table = (heads, rows, empty) => rows.length ? h("div.scroll", h("table", h("thead", h("tr", heads.map(x => h(x.startsWith("#") ? "th.num" : "th", x.replace("#", ""))))), h("tbody", rows))) : h("p.soft", empty);

function toast(text) { const t = document.getElementById("toast"); t.textContent = text; t.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => (t.hidden = true), 5000); }
async function api(path, body, options = {}) {
  const res = await fetch(path, body === undefined ? options : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), ...options });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && S) { S = null; gate(); }
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : data.detail?.[0] ? `${data.detail[0].loc.slice(1).join(" ")}: ${data.detail[0].msg}` : `The server returned an error (${res.status}).`);
  return data;
}
// Runs an action, shows what went wrong or right, then redraws.
async function act(button, work, done) {
  if (button) button.disabled = true;
  try { const r = await work(); if (done) toast(typeof done === "function" ? done(r) : done); await load(); return r; }
  catch (e) { toast(e.message); } finally { if (button) button.disabled = false; }
}
const form = (build, submit, done) => { const f = h("form", build); f.onsubmit = e => { e.preventDefault(); act(f.querySelector("button.main"), () => submit(f), done); }; return f; };

let invited = "";  // the last invitation link, shown until the page is reloaded
async function gate() {
  const token = location.hash.startsWith("#join=") ? location.hash.slice(6) : "", facts = await api("/api/public");
  let joining = null, problem = "";
  if (token) await api(`/api/invite/${encodeURIComponent(token)}`).then(r => joining = r, e => problem = e.message);
  const mode = joining || location.hash === "#signup" && facts.signups ? "up" : "in", zone = Intl.DateTimeFormat().resolvedOptions().timeZone, here = zone.endsWith("Kolkata") || zone.endsWith("Calcutta") ? "IN" : (navigator.language.split("-")[1] || "US").toUpperCase();
  const country = pick(countries(facts.countries), joining?.country || here);
  const up = mode === "up", email = h("input", { type: "email", required: true, autocomplete: "email" }), pass = h("input", { type: "password", required: true, minLength: up ? 8 : 0, autocomplete: up ? "new-password" : "current-password" }), biz = h("input", { required: up, maxLength: 80, value: joining?.business || "" });
  root.replaceChildren(h("div.gate", h("h1", up ? "Create your account" : "Sign in"), h("p.soft", up ? "Your leads, WhatsApp, AI calls and bookings, in one place." : "Leads, WhatsApp, AI calls and bookings in one place."), problem && h("p", { role: "alert" }, problem),
    h("section", form([up && field("Business name", biz), up && field("Country", country), field("Email", email), field(up ? "Password, at least 8 characters" : "Password", pass), h("button.main", up ? "Create account" : "Sign in")],
      () => api(up ? "/api/signup" : "/api/login", { email: email.value, password: pass.value, business: biz.value, ...(up && { country: country.value, timezone: zone, invite: token }) }).then(r => { if (up) location.hash = "home"; return r; }))),
    !joining && h("p", { style: "margin-top:14px" }, facts.signups ? (up ? "Have an account? " : "New here? ") : "New clients join with the link we send them.", facts.signups && h("a", { href: up ? "#" : "#signup", onclick: e => { e.preventDefault(); location.hash = up ? "" : "signup"; gate(); } }, up ? "Sign in" : "Create an account"))));
}

const PAGES = { home: ["Home", home], leads: ["Leads", leadsPage], chats: ["Chats", chats], campaigns: ["Campaigns", campaigns], automation: ["Automation", automation], calls: ["Calls and bookings", calls], credits: ["Credits", credits], settings: ["Settings", settings], owner: ["Owner", ownerPage] };
const current = () => (PAGES[location.hash.slice(1)] ? location.hash.slice(1) : "home");
async function load() { S = await api("/api/state"); draw(); }
function draw() {
  const here = current(), staff = S.leads.filter(l => l.needs_staff).length;
  const main = h("main");
  root.replaceChildren(h("div.app", h("nav", h("b", S.business.business),
    Object.entries(PAGES).filter(([k]) => k !== "owner" || S.owner).map(([k, [name]]) => h("a", { href: "#" + k, "aria-current": here === k ? "page" : null }, name, k === "chats" && staff ? h("span.tag.warn", String(staff)) : null)),
    h("div.end", h("strong", rupees(S.balance)), " credits", h("br"), S.email, h("br"), h("a", { href: "#", onclick: async e => { e.preventDefault(); await api("/api/logout", {}); S = null; gate(); } }, "Sign out"))), main));
  root.querySelector("nav a[aria-current]")?.scrollIntoView({ block: "nearest", inline: "center" });
  PAGES[here][1](main);
}

function home(m) {
  const count = f => S.leads.filter(f).length, L = S.live;
  const parts = [["WhatsApp", L.whatsapp, "Connected", "Practice: nothing is really sent"], ["AI chat replies", L.ai, "Claude is answering", "Practice: fixed replies until a Claude key is added"], ["Meta lead ads", L.meta, "Connected", "Not connected"], ["Test calls in the browser", L.calls, "Ready", "Needs LiveKit, Claude and ElevenLabs keys"], ["AI calls to phones", L.phone, "Ready", "Needs a phone line"], ["Online payments", L.payments, "Ready", "Not set up"]];
  const name = h("input", { required: true, value: "Asha" }), phone = h("input", { required: true, type: "tel", placeholder: "98765 43210" }), need = h("input", { placeholder: "Bridal makeup in March" });
  m.append(h("h1", "Home"), h("section.stats", [["Credits", rupees(S.balance)], ["Leads", S.leads.length], ["Replied", count(l => ["replied", "booked"].includes(l.status))], ["Booked", S.bookings.length], ["Need staff", count(l => l.needs_staff)]].map(([a, b]) => h("div", h("strong", String(b)), h("span", a)))),
    h("div.two", h("section", h("h2", "Try the automation"), h("p.soft", "Acts like someone who just filled in your ad form. Then open Chats to see what they get."),
      form([h("div.fields", field("Name", name), field("Phone", phone)), field("What they need", need), h("div", h("button.main", "Send test lead"))], () => api("/api/leads/try", { name: name.value, phone: phone.value, need: need.value }), "Test lead added. Open Chats in a few seconds.")),
      h("section", h("h2", "What's connected"), h("table", h("tbody", parts.map(([a, on, yes, no]) => h("tr", h("td", a), h("td", h(on ? "span.tag" : "span.tag.off", on ? yes : no)))))))),
    h("section", h("h2", "Waiting and failed tasks"), table(["Task", "Person", "When", "Status"], S.tasks.slice(0, 20).map(t => h("tr", h("td", `${t.why}${t.kind === "call" ? " (call)" : ""}`), h("td", t.name || t.phone || ""), h("td", when(t.run_at)), h("td", t.state === "pending" ? t.result || "Waiting" : `${t.state[0].toUpperCase()}${t.state.slice(1)}. ${t.result}`))), "Nothing is waiting.")));
}

function leadsPage(m) {
  const file = h("input", { type: "file", accept: ".xlsx,.csv", required: true }), ok = check("These people agreed to hear from my business on WhatsApp or by phone.", { required: true });
  const all = h("input", { type: "checkbox", "aria-label": "Choose all", onchange: () => { S.leads.forEach(l => all.checked && !l.opted_out ? chosen.add(l.id) : chosen.delete(l.id)); draw(); } });
  const able = S.leads.filter(l => !l.opted_out); all.checked = able.length > 0 && able.every(l => chosen.has(l.id));
  const go = h("button.main", { disabled: !chosen.size, onclick: () => (location.hash = "campaigns") }, chosen.size ? `Message or call ${chosen.size}` : "Choose leads to contact");
  m.append(h("h1", "Leads"), h("section", h("h2", "Upload from Excel"), h("p.soft", "Use an .xlsx or .csv file with a heading row. It needs a Phone column. Name and any other columns are kept too."),
    form([file, ok, h("div", h("button.main", "Upload"))], async () => {
      const f = file.files[0], r = await api(`/api/leads/import?agreed=${ok.box.checked}&filename=${encodeURIComponent(f.name)}`, undefined, { method: "POST", body: f });
      r.lead_ids.forEach(i => chosen.add(i)); return r;
    }, r => `${r.added} added, ${r.updated} already here${r.skipped ? `, ${r.skipped} skipped for a bad phone number (rows ${r.skipped_rows.join(", ")})` : ""}.`)),
    h("section", h("div.row", { style: "justify-content:space-between;margin-bottom:10px" }, h("h2", { style: "margin:0" }, `${S.leads.length} leads${S.leads.length === 5000 ? " (the most recent 5,000)" : ""}`), go),
      S.leads.length ? h("div.scroll", h("table", h("thead", h("tr", h("th", all), ["Name", "Phone", "From", "Status", "Details", ""].map(x => h("th", x)))), h("tbody", S.leads.map(l => {
        const box = h("input", { type: "checkbox", checked: chosen.has(l.id), disabled: !!l.opted_out, "aria-label": `Choose ${who(l)}`, onchange: () => { box.checked ? chosen.add(l.id) : chosen.delete(l.id); go.disabled = !chosen.size; go.textContent = chosen.size ? `Message or call ${chosen.size}` : "Choose leads to contact"; } });
        return h("tr", h("td", box), h("td", h("a", { href: "#chats", onclick: () => (openLead = l.id) }, l.name || "No name")), h("td", l.phone), h("td", l.source), h("td", h(l.opted_out ? "span.tag.warn" : "span.tag", l.opted_out ? "opted out" : l.status)), h("td.soft", Object.entries(l.details).slice(0, 4).map(([k, v]) => `${k}: ${v}`).join(", ")),
          h("td", h("button.danger", { onclick: e => confirm(`Delete ${who(l)} and their chat?`) && (chosen.delete(l.id), act(e.target, () => api(`/api/leads/${l.id}`, undefined, { method: "DELETE" }), "Lead deleted.")) }, "Delete")));
      })))) : h("p.soft", "No leads yet. Upload a file, or connect Meta or Google ads in Settings.")));
}

const chatLeads = () => S.leads.filter(l => l.last_text != null || l.id === openLead);
const people = list => list.map(l => h("button", { "aria-current": l.id === openLead ? "true" : null, onclick: () => { openLead = l.id; draw(); } }, h("span", who(l), " ", l.needs_staff ? h("span.tag.warn", "Needs staff") : null), h("small", l.last_text || "No messages yet")));
function chats(m) {
  const list = chatLeads();
  openLead = list.some(l => l.id === openLead) ? openLead : list[0]?.id ?? null;
  const talk = h("div.talk");
  m.append(h("h1", "Chats"), list.length ? h("section.chat", h("div.people", people(list)), talk) : h("section", h("p.soft", "No chats yet. Send a test lead from Home, or start a campaign.")));
  chatSeen = ""; if (openLead) showChat(talk);
}
async function showChat(talk) {
  const id = openLead, { lead, chat, can_write } = await api(`/api/leads/${id}`).catch(() => ({}));
  if (!lead || id !== openLead || !talk.isConnected) return;
  const seen = JSON.stringify([lead, chat, can_write]); if (seen === chatSeen) return; chatSeen = seen;
  const names = { ai: "AI", staff: "Staff", campaign: "Template", customer: "Customer" };
  const log = h("div.log", { tabIndex: 0 }, chat.map(c => h(`div.msg.${c.direction}`, { dir: "auto" }, c.body, h("small", `${names[c.author]}, ${when(c.at)}${c.direction === "out" ? `, ${c.status}` : ""}`))));
  const change = body => act(null, () => api(`/api/leads/${id}`, body));
  const old = talk.querySelectorAll("footer input"), drafts = [...old].map(i => i.value), focus = [...old].indexOf(document.activeElement);
  const say = (label, path, button, main) => { const t = h("input", { required: true, autocomplete: "off", "aria-label": label, placeholder: label }); const f = h("form", t, h(main ? "button.main" : "button", button)); f.onsubmit = async e => { e.preventDefault(); const text = t.value; t.value = ""; try { await api(`/api/leads/${id}/${path}`, { text }); showChat(talk); } catch (x) { t.value = text; toast(x.message); } }; return f; };
  talk.replaceChildren(h("header", h("div.row", { style: "justify-content:space-between" }, h("strong", `${who(lead)}, ${lead.phone}`), h("div.row", lead.needs_staff ? h("button", { onclick: () => change({ needs_staff: false }) }, "Mark handled") : null, lead.opted_out ? h("span.tag.warn", "Opted out") : h("button", { onclick: () => change({ ai_on: !lead.ai_on }) }, lead.ai_on ? "Turn AI off" : "Turn AI on"))), h("div.soft", Object.entries(lead.details).map(([k, v]) => `${k}: ${v}`).join(", "))),
    log, h("footer", !S.live.whatsapp && !lead.opted_out ? say("Pretend to be the customer", "pretend", "Send as customer", true) : null, can_write ? say("Reply as staff", "send", "Reply") : h("p.soft", { style: "margin:6px 0 0" }, lead.opted_out ? "This person asked not to be contacted." : "Staff can reply for 24 hours after the customer writes.")));
  talk.querySelectorAll("footer input").forEach((i, n) => { if (drafts[n]) i.value = drafts[n]; if (n === focus) i.focus(); });
  log.scrollTop = log.scrollHeight;
}

function campaigns(m) {
  const picked = S.leads.filter(l => chosen.has(l.id) && !l.opted_out), P = S.prices;
  const name = h("input", { required: true, value: `Campaign ${S.campaigns.length + 1}`, maxLength: 80 }), channel = pick([["whatsapp", "WhatsApp message"], ["call", "AI phone call"]], "whatsapp"), template = pick(S.templates.map(t => t.name), S.templates[0]?.name);
  const agreed = check("These people agreed to hear from my business.", { required: true }), follow = check(`Follow up automatically if they don't reply (${S.settings.follow_ups.length} messages, each charged when sent)`, {}), preview = h("p.soft"), tpl = field("Message", template);
  const show = () => { const w = channel.value === "whatsapp", t = S.templates.find(t => t.name === template.value); tpl.hidden = !w; preview.textContent = w ? `“${t.body.replace("{{1}}", picked[0]?.name || "there")}” Cost: ${rupees(P[t.category].price * picked.length)} for ${picked.length}. AI replies: ${rupees(P.chat.price)} for each person who answers.` : `Cost: ${rupees(P.call.price)} a minute, only while someone is on the line.${S.live.phone ? "" : " No phone line is connected yet, so calls will be skipped."}`; };
  channel.onchange = template.onchange = show; show();
  m.append(h("h1", "Campaigns"), h("section", h("h2", "New campaign"), picked.length ? form([h("p", `Sending to ${picked.length} chosen ${picked.length === 1 ? "lead" : "leads"}. `, h("a", { href: "#leads" }, "Change")), h("div.fields", field("Name", name), field("Send", channel), tpl), preview, follow, agreed, h("div", h("button.main", "Start campaign"))],
    async () => { const r = await api("/api/campaigns", { name: name.value, channel: channel.value, template: template.value, lead_ids: picked.map(l => l.id), follow_up: follow.box.checked, agreed: agreed.box.checked }); chosen.clear(); return r; }, r => `Campaign started for ${r.leads} ${r.leads === 1 ? "lead" : "leads"}.`) : h("p", "Choose people on the ", h("a", { href: "#leads" }, "Leads page"), " first.")),
    h("section", h("h2", "Your campaigns"), table(["Name", "Type", "#Sent", "#Replied", "#Waiting", "#Not sent", ""], S.campaigns.map(c => { const n = c.counts, wait = (n.pending || 0) + (n.running || 0) + (n["no credits"] || 0); return h("tr", h("td", c.name, h("div.soft", c.problem || when(c.created_at))), h("td", c.channel === "call" ? "AI call" : "WhatsApp"), h("td.num", String(n.done || 0)), h("td.num", String(c.replied)), h("td.num", String(wait)), h("td.num", String((n.failed || 0) + (n.skipped || 0))), h("td", c.stopped ? h("span.tag.off", "Stopped") : h("button.danger", { onclick: e => act(e.target, () => api(`/api/campaigns/${c.id}/stop`, {}), "Campaign and its follow-ups stopped.") }, "Stop"))); }), "No campaigns yet.")));
}

function automation(m) {
  const s = S.settings, names = S.templates.map(t => t.name), hour = v => pick([...Array(14)].map((_, i) => [String(i + 8), `${(i + 8) % 12 || 12} ${i + 8 < 12 ? "am" : "pm"}`]), String(v));
  const wa = check("Send a WhatsApp message at once", { checked: s.instant_whatsapp }), first = pick(names, s.instant_template), call = check("Call them with the AI within a minute, during calling hours", { checked: s.instant_call }), from = hour(s.call_from), to = hour(s.call_to), steps = h("div.stack");
  const step = f => { const r = h("div.row", "After", h("input", { type: "number", min: 1, max: 720, value: f.hours, style: "width:90px", "aria-label": "Hours" }), "hours, send", pick(names, f.template, { style: "width:auto", "aria-label": "Message" }), h("button", { type: "button", onclick: () => r.remove() }, "Remove")); return r; };
  steps.append(...s.follow_ups.map(step));
  const t = { name: h("input", { required: true, pattern: "[a-z0-9_]{1,60}", placeholder: "festival_offer" }), language: h("input", { required: true, value: "en" }), category: pick([["marketing", "Marketing: offers and follow-ups"], ["utility", "Utility: about an existing booking"]], "marketing"), body: h("textarea", { required: true, maxLength: 1024, placeholder: "Hi {{1}}, …" }) };
  m.append(h("h1", "Automation"), h("section", h("h2", "When someone fills in an ad form"), form([wa, field("First message", first), call, h("div.fields", field("Calls from", from), field("Calls until", to)), h("h3", "If they don't reply"), steps, h("div", h("button", { type: "button", onclick: () => steps.children.length < 5 && steps.append(step({ hours: Math.min(720, Math.max(0, ...[...steps.querySelectorAll("input")].map(i => +i.value)) + 48), template: names.at(-1) })) }, "Add follow-up")), h("p.soft", "Follow-ups stop as soon as the person replies, and nobody is contacted after they send STOP."), h("div", h("button.main", "Save automation"))],
      () => api("/api/settings", { ...s, instant_whatsapp: wa.box.checked, instant_template: first.value, instant_call: call.box.checked, call_from: +from.value, call_to: +to.value, follow_ups: [...steps.children].map(r => ({ hours: +r.querySelector("input").value, template: r.querySelector("select").value })) }), "Automation saved.")),
    h("section", h("h2", "Message templates"), h("p.soft", "Meta must approve a message before you can start a chat with it. {{1}} becomes the person's name."), S.live.whatsapp ? h("p", h("button", { onclick: e => act(e.target, () => api("/api/templates-refresh", {}), "Checked with Meta.") }, "Check approval with Meta")) : null,
      table(["Name", "Message", "Type", "Meta approval", ""], S.templates.map(x => h("tr", h("td", x.name), h("td", x.body), h("td", x.category), h("td", h(x.status === "approved" ? "span.tag" : "span.tag.off", x.status)), h("td", h("div.row", h("button", { onclick: () => { for (const k in t) t[k].value = x[k]; t.body.focus(); } }, "Edit"), S.live.whatsapp && x.status === "not submitted" ? h("button", { onclick: e => act(e.target, () => api(`/api/templates/${x.name}/submit`, {}), "Sent to Meta for approval.") }, "Submit") : null)))), "No messages yet."),
      h("h3", "Add or change a message"), form([h("div.fields", field("Name, small letters and _", t.name), field("Language code", t.language), field("Type", t.category)), field("Message", t.body), h("div", h("button.main", "Save message"))], () => api("/api/templates", Object.fromEntries(Object.entries(t).map(([k, v]) => [k, v.value]))), "Message saved.")));
}

function calls(m) {
  m.append(h("h1", "Calls and bookings"), h("section", h("h2", "Your phone number"), h("p", S.numbers.length ? `Your AI answers calls to ${S.numbers.join(", ")}.` : "No number is connected yet, so your AI can't take phone calls. Ask us for one.")), h("section", h("h2", "Talk to your AI"), h("p", S.live.calls ? `Call your AI from this browser. It costs ${rupees(S.prices.call.price)} a minute.` : "Voice calls are off until the LiveKit, Claude and ElevenLabs keys are in the .env file."), S.live.calls ? h("a", { href: "/call" }, "Open the test call page") : null),
    h("section", h("h2", "Bookings"), table(["Time", "Service", "Customer", "Phone", "From"], S.bookings.map(b => h("tr", h("td", when(b.starts_at)), h("td", b.service), h("td", b.customer), h("td", b.phone), h("td", b.call_id.startsWith("whatsapp") ? "WhatsApp" : "Call"))), "No bookings yet.")),
    h("section", h("h2", "Messages for staff"), table(["When", "From", "Message"], S.messages.map(x => h("tr", h("td", when(x.created_at)), h("td", x.customer, h("div.soft", x.phone)), h("td", x.message))), "No messages yet.")),
    h("section", h("h2", "Call log"), table(["When", "#Seconds", "Ended by", "What was said"], S.calls.map(c => h("tr", h("td", when(c.started_at)), h("td.num", String(Math.round(c.seconds))), h("td", c.ended_by), h("td", c.turns.length ? h("details", h("summary", `${c.turns.length} turns`), c.turns.map(t => h("p", { dir: "auto" }, h("b", t.role === "user" ? "Caller: " : "AI: "), t.text))) : "Nothing"))), "No calls yet.")));
}

function credits(m) {
  const amount = h("input", { type: "number", min: S.usd_rate ? 5 : 100, max: S.usd_rate ? 2000 : 100000, step: 1, value: S.usd_rate ? 25 : 1000, required: true }), total = h("p.soft"), show = () => (total.textContent = `${S.usd_rate ? `You pay $${amount.value} and get the same in credits.` : `You pay ₹${(amount.value * 1.18).toLocaleString("en-IN", { maximumFractionDigits: 2 })} with 18% GST, and get ₹${(+amount.value).toLocaleString("en-IN")} in credits.`}`);
  amount.oninput = show; show();
  m.append(h("h1", "Credits"), h("div.two", h("section", h("h2", "Balance"), h("div.stats", h("div", h("strong", rupees(S.balance)), h("span", "available"))), h("h3", "Buy credits"), S.live.payments ? form([field(S.usd_rate ? "Amount in US dollars" : "Amount in rupees", amount), total, h("div", h("button.main", "Pay"))], () => pay(+amount.value)) : h("p.soft", "Online payment isn't set up yet. The platform owner can add credits for you.")),
    h("section", h("h2", "What each task costs"), h("table", h("tbody", Object.values(S.prices).map(p => h("tr", h("td", p.label), h("td.num", rupees(p.price)))))), h("p.soft", { style: "margin-top:10px" }, "The platform is free. If a message fails, its credits come back. These prices are for people in India; reaching other countries costs more, as Meta and phone companies charge more there."))),
    h("section", h("h2", "History"), table(["When", "What", "#Credits"], S.ledger.map(r => h("tr", h("td", when(r.at)), h("td", r.note), h("td.num", (r.paise > 0 ? "+" : "") + rupees(r.paise).replace(/^(\+?)(.)-/, "$1-$2")))), "Nothing yet.")));
}
async function pay(amount) {
  const o = await api("/api/topup", { amount });
  if (!window.Razorpay) await new Promise((ok, no) => document.head.append(h("script", { src: "https://checkout.razorpay.com/v1/checkout.js", onload: ok, onerror: () => no(new Error("The payment page couldn't load.")) })));
  await new Promise((done, stop) => new Razorpay({ key: o.key, order_id: o.order, amount: o.total, currency: o.currency, name: "Credits", prefill: { email: S.email },
    handler: r => api("/api/topup/confirm", { order_id: r.razorpay_order_id, payment_id: r.razorpay_payment_id, signature: r.razorpay_signature }).then(x => { toast(x.added ? "Credits added." : "Payment received. Credits will appear shortly."); done(); }, stop), modal: { ondismiss: done } }).open());
}

function settings(m) {
  const b = S.business, L = S.live, days = { mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday" };
  const f = { business: h("input", { required: true, value: b.business }), business_type: h("input", { required: true, value: b.business_type }), agent_name: h("input", { required: true, value: b.agent_name }), address: h("input", { value: b.address }), greeting: h("textarea", { required: true, value: b.greeting }) };
  const lang = pick(S.voice_languages.map(c => [c, S.languages[c]]), b.language), others = Object.entries(S.languages).map(([c, n]) => Object.assign(check(S.voice_languages.includes(c) ? n : `${n} (WhatsApp only)`, { checked: b.other_languages.includes(c) }), { code: c })), zone = h("input", { value: b.timezone, required: true }), country = pick(countries(S.countries), S.settings.country), capacity = h("input", { type: "number", min: 1, value: b.capacity });
  const services = h("textarea", { required: true, value: b.services.map(s => `${s.name} | ${s.minutes} | ${s.price}`).join("\n") }), faqs = h("textarea", { value: b.faqs.map(q => `${q.question} | ${q.answer}`).join("\n") }), rules = h("textarea", { value: b.rules.join("\n") });
  const hours = Object.keys(days).map(d => { const v = b.hours[d], open = check(days[d], { checked: !!v }), a = h("input", { type: "time", value: (v?.[0] || "10:00").slice(0, 5), "aria-label": `${days[d]} opens` }), z = h("input", { type: "time", value: (v?.[1] || "19:00").slice(0, 5), "aria-label": `${days[d]} closes` }); open.style.width = "120px"; a.style.width = z.style.width = "150px"; return { d, open, a, z, row: h("div.row", open, a, "to", z) }; });
  const lines = t => t.value.split("\n").map(x => x.trim()).filter(Boolean), split = x => x.split("|").map(y => y.trim());
  const w = { phone_id: h("input", { required: true, inputMode: "numeric" }), waba_id: h("input", { required: true, inputMode: "numeric" }), token: h("input", { type: "password", required: true, autocomplete: "off" }) }, p = { page_id: h("input", { required: true, inputMode: "numeric" }), token: h("input", { type: "password", required: true, autocomplete: "off" }) };
  const vals = o => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, v.value]));
  const connection = (title, on, what, about, build, send, done) => h("section", h("h2", title, " ", h(on ? "span.tag" : "span.tag.off", on ? "Connected" : "Not connected")), about, on ? h("button.danger", { onclick: e => confirm(`Disconnect ${title}?`) && act(e.target, () => api(`/api/disconnect/${what}`, {}), "Disconnected.") }, "Disconnect") : form([...build, h("div", h("button.main", "Check and connect"))], send, done));
  m.append(h("h1", "Settings"), h("section", h("h2", "What the AI knows about your business"), form([h("div.fields", field("Business name", f.business), field("What kind of business", f.business_type), field("AI's name", f.agent_name), field("Address", f.address)), field("How it answers a call", f.greeting), h("div.fields", field("Main language", lang), field("Time zone", zone), field("Country", country), field("Bookings at the same time", capacity)),
      h("details", h("summary", "Other languages it may speak"), h("div.fields", { style: "margin-top:10px" }, others)),
      field("Services, one per line: name | minutes | price", services), field("Common questions, one per line: question | answer", faqs), field("Rules for the AI, one per line", rules), h("h3", "Opening hours"), hours.map(x => x.row), h("div", h("button.main", "Save business"))],
      async () => { await api("/api/business", { ...vals(f), language: lang.value, other_languages: others.filter(o => o.box.checked && o.code !== lang.value).map(o => o.code), timezone: zone.value.trim(), capacity: +capacity.value, services: lines(services).map(split).map(([name, minutes, price = ""]) => ({ name, minutes: +minutes || 30, price })), faqs: lines(faqs).map(split).map(([question, ...a]) => ({ question, answer: a.join(" | ") })), rules: lines(rules), hours: Object.fromEntries(hours.map(x => [x.d, x.open.box.checked ? [x.a.value, x.z.value] : null])) }); await api("/api/settings", { ...S.settings, country: country.value }); }, "Business saved.")),
    connection("WhatsApp", L.whatsapp, "whatsapp", h("p.soft", "From your Meta app: WhatsApp, API Setup. Use a permanent token from a system user. Meta bills its own message fees to the payment card on this WhatsApp account."), [h("div.fields", field("Phone number ID", w.phone_id), field("WhatsApp Business Account ID", w.waba_id)), field("Access token", w.token)], () => api("/api/connect/whatsapp", vals(w)), r => `Connected ${r.number}.`),
    connection("Meta lead ads", L.meta, "meta", h("p.soft", "New leads from Facebook and Instagram forms arrive here and are answered at once."), [field("Facebook Page ID", p.page_id), field("Page access token", p.token)], () => api("/api/connect/meta", vals(p)), "Connected. New leads will arrive here."),
    h("section", h("h2", "Google Ads lead forms"), S.public ? [h("p.soft", "In the lead form's settings, open Lead delivery, then Webhook, and paste these."), h("p", "Webhook URL: ", h("code", S.google.url)), h("p", "Key: ", h("code", S.google.key))] : h("p.soft", "Google can send leads here once the platform is hosted at a public address.")));
}

async function ownerPage(m) {
  const o = await api("/api/owner"); if (current() !== "owner" || !m.isConnected) return;
  const inputs = {}, box = (k, f) => ((inputs[k] ??= {})[f] = h("input", { type: "number", min: 0, step: 0.01, value: o.prices[k][f] / 100, style: "width:100px", "aria-label": `${o.prices[k].label} ${f}` })), trial = h("input", { type: "number", min: 0, value: o.trial / 100 }), usd = h("input", { type: "number", min: 10, step: 0.01, value: o.usd_rate }), paise = i => Math.round(i.value * 100);
  const charged = o.tasks.reduce((n, t) => n + t.charged, 0), cost = o.tasks.reduce((n, t) => n + t.cost, 0);
  const inviteName = h("input", { required: true, maxLength: 80 }), inviteCountry = pick(countries(S.countries), S.settings.country);
  const num = h("input", { type: "tel", required: true, placeholder: "+1 415 555 0123" }), numClient = pick(o.clients.map(c => [String(c.id), c.business]), String(o.clients[0].id));
  const client = pick(o.clients.map(c => [String(c.id), `${c.business} (${c.email})`]), String(o.clients[0].id)), amount = h("input", { type: "number", min: 1, required: true, value: 500 }), note = h("input", { maxLength: 100, placeholder: "Bank transfer" });
  m.append(...[h("h1", "Owner"), h("p.soft", "Only you can see this page."), h("section", h("h2", "Invite a client"), h("p.soft", "They open the link, choose a password and get their own dashboard. Each link works once."),
      form([h("div.fields", field("Business", inviteName), field("Country", inviteCountry)), h("div", h("button.main", "Create invitation link"))], async () => { const r = await api("/api/owner/invite", { business: inviteName.value, country: inviteCountry.value }); invited = r.link; }, "Invitation link created."),
      invited && h("div", { style: "margin-top:14px" }, field("Send this link to the client. It works for 7 days.", h("input", { readOnly: true, value: invited, onfocus: e => e.target.select() })))),
    o.voice && o.voice.left < o.voice.limit * 0.15 ? h("section", h("h2", h("span.tag.warn", "Voice credits are low")), h("p", `ElevenLabs has ${o.voice.left.toLocaleString()} of ${o.voice.limit.toLocaleString()} credits left. When they run out, calls stop for every client.`)) : null,
    o.voice_key && !o.voice ? h("section", h("p", "We can't see how many ElevenLabs credits are left. Give the API key the User read permission in ElevenLabs to get a warning here before they run out.")) : null,
    h("section", h("h2", "Your money"), h("div.scroll", h("table", h("tbody", [["Clients paid online", o.money.received], ["GST to hand over", -o.money.gst], ["Payment fees, about", -o.money.fees], ["API costs so far, about", -o.money.spent], [`Keep aside for APIs, to cover ${inr(o.money.unused)} of unused credits`, -o.money.reserve]].map(([t, v]) => h("tr", h("td", t), h("td.num", inr(v).replace("₹-", "-₹")))), h("tr", h("td", h("strong", "Yours, before salaries, servers and tax")), h("td.num", h("strong", inr(o.money.yours).replace("₹-", "-₹"))))))), h("p.soft", { style: "margin-top:10px" }, "Payments reach your bank through Razorpay. Credits you add by hand or give free aren't counted as paid, but their API cost is. Turn on automatic recharge in each API account so it never stops.")),
    h("section", h("h2", "Last 30 days"), h("div.stats", [["Credits used", charged], ["Estimated cost to you", cost], ["Left for salaries and profit", charged - cost]].map(([a, b]) => h("div", h("strong", inr(b)), h("span", a)))), h("p.soft", { style: "margin-top:10px" }, "Includes free and practice credits. Costs are estimates before GST, servers and payment fees.")),
    h("section", h("h2", "Prices and margin"), form([h("div.scroll", h("table", h("thead", h("tr", h("th", "Task"), h("th", "Client pays (₹)"), h("th", "Costs you (₹)"), h("th.num", "You keep"))), h("tbody", Object.entries(o.prices).map(([k, p]) => h("tr", h("td", p.label), h("td", box(k, "price")), h("td", box(k, "cost")), h("td.num", `${inr(p.price - p.cost)} (${p.price ? Math.round(100 * (p.price - p.cost) / p.price) : 0}%)`)))))), h("p.soft", "These are for people in India. For other countries, the extra Meta or phone cost is added, and clients pay twice that extra cost."), h("div.fields", field("Free credits for a new client (₹)", trial), field("Rupees for one US dollar", usd)), h("div", h("button.main", "Save prices"))],
      () => api("/api/owner/prices", { trial: paise(trial), usd_rate: +usd.value, prices: Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, { price: paise(v.price), cost: paise(v.cost) }])) }), "Prices saved.")),
    h("section", h("h2", "Clients"), table(["Business", "WhatsApp", "#Leads", "#Used", "#Balance"], o.clients.map(c => h("tr", h("td", c.business, h("div.soft", c.email)), h("td", c.whatsapp ? "Connected" : "Practice"), h("td.num", String(c.leads)), h("td.num", inr(c.used)), h("td.num", inr(c.balance)))), ""),
      h("h3", "Add credits"), form([h("div.fields", field("Client", client), field("Rupees", amount), field("Reason", note)), h("div", h("button.main", "Add credits"))], () => api("/api/owner/credit", { account_id: +client.value, rupees: +amount.value, note: note.value }), "Credits added.")),
    h("section", h("h2", "Phone numbers"), h("p.soft", "Calls to these numbers are answered by that client's AI."), table(["Number", "Client", ""], Object.entries(o.numbers).map(([n, id]) => h("tr", h("td", n), h("td", o.clients.find(c => c.id === id)?.business || ""), h("td", h("button.danger", { onclick: e => act(e.target, () => api("/api/owner/number", { phone: n }), "Number removed.") }, "Remove")))), "No numbers yet."),
      form([h("div.fields", field("Number with country code", num), field("Client", numClient)), h("div", h("button.main", "Connect number"))], () => api("/api/owner/number", { phone: num.value, account_id: +numClient.value }), "Number connected."))].filter(Boolean));
}

root.addEventListener("input", e => (e.target.value ? e.target.setAttribute("data-typed", "") : e.target.removeAttribute("data-typed")));
window.onhashchange = () => { if (S) { draw(); scrollTo(0, 0); load().catch(() => {}); } };
setInterval(async () => { // keep chats and home fresh without disturbing someone who is typing
  if (!S || document.hidden) return;
  const here = current();
  if (here === "chats" && openLead) { const t = root.querySelector(".talk"); if (t) showChat(t); }
  if (!["home", "chats"].includes(here)) return;
  const fresh = await api("/api/state").catch(() => null);
  if (!fresh || !S || current() !== here) return;
  const busy = document.activeElement?.matches("main input, main textarea, main select") || root.querySelector("main [data-typed]");
  const changed = JSON.stringify(fresh) !== JSON.stringify(S);
  const side = here === "chats" && root.querySelector(".people");
  if (changed && side) { S = fresh; if (!side.contains(document.activeElement)) side.replaceChildren(...people(chatLeads())); }
  else if (changed && !busy) { S = fresh; draw(); }
}, 2500);
load().then(() => /^#(signup|join=)/.test(location.hash) && (location.hash = "home")).catch(() => gate());
