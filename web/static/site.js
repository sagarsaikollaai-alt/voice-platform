"use strict";
const $ = id => document.getElementById(id), svgNS = "http://www.w3.org/2000/svg";
function el(tag, cls, ...kids) { const e = document.createElement(tag); if (cls) e.className = cls; e.append(...kids); return e; }

// Six real skies: each city's colour follows its own clock.
const CITIES = [["Los Angeles", "America/Los_Angeles", 0], ["New York", "America/New_York", 1], ["London", "Europe/London", 2], ["Dubai", "Asia/Dubai", 3], ["Mumbai", "Asia/Kolkata", 4], ["Sydney", "Australia/Sydney", 5]];
const LINES = ["M0 100V62h14v-14h12v20h10V40l8-8 8 8v32h12V52h16v18h10V58h10v42z", "M0 100V50h12V34h8V16l5-12 5 12v20h9v18h9V28h14v26h8V40h14v22h16v38z", "M0 100V66h20V54h8V22l5-10 5 10v34h26V60h10V46h10v20h16v34z", "M0 100V60h16V46h10v14h10V30l5-26 5 26v36h12V50h12v16h10V42h14v58z", "M0 100V58h10V44h12v18h12V52q10-16 20 0v14h12V38h12v24h10V54h12v46z", "M0 100V70h16V60h8q6-26 18-28-2 18-4 28 8-22 20-22-4 14-6 22h10V44h12v24h26v32z"];
const DOING = { night: ["Answering a call", "Replying on WhatsApp"], day: ["Calling a new lead", "Booking an appointment"] };
function skies() {
  $("world").replaceChildren(...CITIES.map(([name, zone, i]) => {
    const now = new Date(), [h, m] = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: zone }).format(now).split(":").map(Number), t = h + m / 60;
    const [top, low, build, day] = t < 5 || t >= 21 ? ["#1b1430", "#3a2a5c", "#0f0b1c", 0] : t < 7.5 ? ["#8fb4d8", "#ffc9a8", "#5b4a72", 1] : t < 17 ? ["#7cc4e8", "#dff2fa", "#3f6f92", 1] : t < 19 ? ["#e98a6a", "#ffd0a0", "#6b3850", 1] : ["#3b2a63", "#c8587a", "#1f1433", 0];
    const s = document.createElementNS(svgNS, "svg"); s.setAttribute("viewBox", "0 0 98 100"); s.setAttribute("preserveAspectRatio", "xMidYMax slice"); s.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svgNS, "path"); path.setAttribute("d", LINES[i]); path.setAttribute("fill", build); s.append(path);
    if (!day) for (let k = 0; k < 9; k++) { const w = document.createElementNS(svgNS, "rect"); for (const [a, v] of Object.entries({ x: 5 + (k * 23 + i * 7) % 88, y: 71 + (k * 5) % 9, width: 2.4, height: 3.2, fill: "#ffd98a" })) w.setAttribute(a, v); s.append(w); }
    const orb = el("i", "orb"); orb.style.background = day ? "#fff6d8" : "#efe6ff"; orb.style.top = `${22 + Math.abs(t - 12.5) / 12 * 16}%`;
    const c = el("div", `city${day ? " day" : ""}`, orb, s, el("b", "", new Intl.DateTimeFormat([], { hour: "numeric", minute: "2-digit", timeZone: zone }).format(now)), el("span", "", name), el("span", "bubble", (h >= 10 && h < 18 ? DOING.day : DOING.night)[i % 2]));
    c.style.background = `linear-gradient(${top},${low})`; return c;
  }));
}
skies(); setInterval(skies, 30000);

const USES = {
  "Clinics": [["c", "Hi, do you have anything tomorrow? I've chipped a tooth."], ["ai", "Sorry to hear that. I have 9:30 or 11:15 tomorrow with the dentist. Which suits you?"], ["c", "11:15. Is it expensive?"], ["ai", "A check-up is 40, and the dentist will tell you the price of any repair first. What name should I put it under?"], "Check-up booked for 11:15, and the team can see why"],
  "Salons": [["c", "Can I bring my sister too on Saturday?"], ["ai", "Yes! I have two chairs free at 2 pm. A cut for both of you?"], ["c", "Cut for me, colour for her"], ["ai", "Perfect. Colour takes two hours, so she'd finish around 4. Shall I book both?"], "Two appointments booked in one chat"],
  "Real estate": [["ai", "Hi Daniel, this is the AI assistant from Harbour Homes. You asked about the two-bedroom flat. Is now a good time?"], ["c", "Sure. Is it still available?"], ["ai", "It is. Are you hoping to move soon, or just looking for now?"], ["c", "By March, up to 1,800 a month"], "Budget and move date saved, viewing booked for Thursday"],
  "Education": [["c", "When does the next data course start?"], ["ai", "On 12 January, with evening classes twice a week. Have you done any coding before?"], ["c", "A little Python"], ["ai", "Then you'd fit right in. Would you like a free 20-minute call with an adviser?"], "Adviser call booked, with the student's level noted"],
  "Home services": [["c", "My boiler stopped and it's freezing"], ["ai", "That sounds miserable. Is there any smell of gas?"], ["c", "No, it just won't start"], ["ai", "Good. I'm telling the engineer on call now, and they'll message you here. What's the address?"], "Sent to staff at once, with the address"],
  "Car dealers": [["ai", "Hi Priya, thanks for your interest in the hybrid. Would you like to try it this week?"], ["c", "Friday evening maybe"], ["ai", "I have 5:30 or 6:15 on Friday. Will you be trading in a car?"], ["c", "Yes, a 2019 hatchback. 6:15"], "Test drive booked and trade-in saved"],
};
function use(name) {
  const lines = USES[name];
  $("talk").replaceChildren(...lines.map(l => Array.isArray(l) ? el("div", `say ${l[0]}`, l[1]) : el("div", "result", l)), el("p", "fine", "Example conversation"));
  for (const b of $("tabs").children) { const on = b.textContent === name; b.setAttribute("aria-selected", on); b.tabIndex = on ? 0 : -1; }
}
for (const name of Object.keys(USES)) { const b = el("button", "", name); b.type = "button"; b.setAttribute("role", "tab"); b.onclick = () => use(name); $("tabs").append(b); }
$("tabs").onkeydown = e => { const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key]; if (!step) return; e.preventDefault(); const all = [...$("tabs").children], next = all[(all.indexOf(document.activeElement) + step + all.length) % all.length]; next.focus(); next.click(); };
use("Clinics");

(async () => {
  const P = await (await fetch("/api/public")).json();
  if (P.clips.length) { $("voices").hidden = false; $("clips").append(...P.clips.map(c => { const a = el("audio"); a.controls = true; a.preload = "none"; a.src = c.url; a.setAttribute("aria-label", c.name); return el("div", "", el("h3", "", c.name), a); })); }
  const names = new Intl.DisplayNames(["en"], { type: "region" }), guess = (navigator.language.split("-")[1] || "US").toUpperCase();
  const list = P.countries.map(c => [c, names.of(c) || c]).sort((a, b) => a[1].localeCompare(b[1]));
  $("country").append(...list.map(([v, t]) => new Option(t, v))); $("country").value = P.countries.includes(guess) ? guess : "US";
  const draw = () => {
    const c = $("country").value, r = P.rates[c] || P.rates.other, india = c === "IN", noMarketing = c === "US";
    const money = (paise, digits) => new Intl.NumberFormat(india ? "en-IN" : "en-US", { style: "currency", currency: india ? "INR" : "USD", minimumFractionDigits: digits, maximumFractionDigits: digits }).format(india ? paise / 100 : paise / 100 / P.usd_rate);
    const each = p => money(p, 2), n = { call: +$("calls").value, chat: +$("chats").value, marketing: noMarketing ? 0 : +$("msgs").value };
    $("msgs").disabled = noMarketing; $("n1").textContent = n.call.toLocaleString(); $("n2").textContent = n.chat.toLocaleString(); $("n3").textContent = noMarketing ? "Not delivered in the US" : n.marketing.toLocaleString();
    $("total").textContent = money(n.call * r.call + n.chat * r.chat + n.marketing * r.marketing, 0);
    $("rates").tBodies[0].replaceChildren(...[["AI phone call, per minute", r.call], ["AI WhatsApp chat, up to 30 replies in 24 hours", r.chat], ...(noMarketing ? [] : [["First message or follow-up", r.marketing]])].map(([t, p]) => { const row = el("tr", "", el("td", "", t), el("td", "", each(p))); return row; }));
    $("note").textContent = (P.rates[c] ? "" : "We don't have exact costs for this country yet, so this is our highest rate. ") + (india ? "GST is extra. " : "Local taxes may apply. ") + "Phone number rental is separate.";
  };
  $("calc").oninput = draw; $("calc").onsubmit = e => e.preventDefault(); draw();
})();
