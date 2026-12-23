// A whole call in a real browser: microphone -> LiveKit -> agent -> speaker.
// Paid services are replaced by tests/fakes.py. Needs livekit-server, espeak-ng,
// ffmpeg and Playwright. Add INBOUND=1 for a phone call to a client's number, SILENT=1 to test a caller who never speaks, or BUSY=1 for calls that arrive together. Run: LIVEKIT_SERVER=/path/to/livekit-server node tests/e2e_call.cjs
const { spawn, execFileSync } = require("child_process");
const fs = require("fs"), os = require("os"), path = require("path"), assert = require("assert");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, ".."), tmp = fs.mkdtempSync(path.join(os.tmpdir(), "e2e-"));
const out = process.env.SHOTS || tmp, python = path.join(root, ".venv/bin/python");
const day = new Date(); do day.setDate(day.getDate() + 1); while (day.getDay() !== 4);
const iso = `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
const LONG = "Yes, there is paid parking at Marina Walk, and the first hour is free when you book. The entrance is beside the pharmacy, on the left as you drive in, and you can take the lift straight up to the salon from there.";

// [seconds of silence before, what the caller says]
const caller = process.env.SILENT || process.env.INBOUND ? [] : [[11.5, "Hello, are you free on Thursday for a haircut please"], [5.5, "Is there any parking near the salon"], [4, "Sorry, wait, please stop for a moment"], [4.5, "Yes please go ahead and book it for four"]];
const fakeCall = {
  caller: caller.map(c => c[1]),
  script: {
    "free on thursday": "We have four o'clock on Thursday. Shall I book it?", parking: LONG,
    stop: "Of course, go ahead.",
    "book it": ["book_appointment", { service: "Haircut", day: iso, time: "16:00", customer_name: "Aisha Khan", phone: "+971501234567" }],
    "typed hello": "I can read you too.", "that's all": ["end_call", {}],
  },
};
const parts = caller.flatMap(([gap, text], i) => {
  const f = path.join(tmp, `${i}.wav`); execFileSync("espeak-ng", ["-w", f, "-s", "150", text]);
  return ["-f", "lavfi", "-t", String(gap), "-i", "anullsrc=r=48000:cl=mono", "-i", f];
});
const n = caller.length * 2;
execFileSync("ffmpeg", ["-loglevel", "error", ...parts, "-f", "lavfi", "-t", "90", "-i", "anullsrc=r=48000:cl=mono", "-filter_complex",
  [...Array(n + 1).keys()].map(i => `[${i}]aresample=48000,aformat=channel_layouts=mono[a${i}]`).join(";") + ";" + [...Array(n + 1).keys()].map(i => `[a${i}]`).join("") + `concat=n=${n + 1}:v=0:a=1`, path.join(tmp, "mic.wav")]);

// WebRTC ignores loopback, so both sides connect through this computer's own address.
const ip = Object.values(os.networkInterfaces()).flat().find(i => i.family === "IPv4" && !i.internal).address;
const local = `localhost,127.0.0.1,${ip}`;
const env = { ...process.env, LIVEKIT_URL: `ws://${ip}:7880`, LIVEKIT_API_KEY: "devkey", LIVEKIT_API_SECRET: "secret", PROVIDERS: "fake", FAKE_CALL: JSON.stringify(fakeCall), DATABASE_PATH: path.join(tmp, "e2e.db"), NO_PROXY: local, no_proxy: local };
const log = fs.openSync(path.join(tmp, "services.log"), "w"), opts = { cwd: root, env, stdio: ["ignore", log, log] };
const services = [spawn(process.env.LIVEKIT_SERVER || "livekit-server", ["--dev", "--bind", "0.0.0.0", "--node-ip", ip], opts), spawn(python, ["run.py", "--port", "8123"], opts)];
const text = () => fs.readFileSync(path.join(tmp, "services.log"), "utf8");
const until = async (what, fn, ms = 30000) => { const end = Date.now() + ms; while (Date.now() < end) { if (services[0].exitCode !== null) throw new Error("livekit-server stopped"); if (await fn()) return; await new Promise(r => setTimeout(r, 200)); } throw new Error("Timed out: " + what); };

(async () => {
  let browser, page;
  try {
    await until("services", async () => text().includes("registered worker") && (await fetch("http://127.0.0.1:8123/").catch(() => ({}))).ok);
    browser = await chromium.launch({ env, args: ["--proxy-server=direct://", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", `--use-file-for-fake-audio-capture=${path.join(tmp, "mic.wav")}%noloop`, "--autoplay-policy=no-user-gesture-required"] });
    const context = await browser.newContext({ viewport: { width: 1200, height: 860 }, deviceScaleFactor: 2 });
    await context.request.post("http://127.0.0.1:8123/api/signup", { data: { email: "a@example.com", password: "long enough", business: "Palm Studio Salon" } });
    if (process.env.BUSY) {
      for (let round = 1; round <= 4; round++) {
        const pages = await Promise.all([1, 2, 3].map(() => context.newPage()));
        await Promise.all(pages.map(p => p.goto("http://127.0.0.1:8123/call?agent=salon", { waitUntil: "networkidle" })));
        const t = Date.now(); await Promise.all(pages.map(p => p.click("#call")));
        await Promise.all(pages.map((p, i) => until(`round ${round}, caller ${i + 1} answered`, async () => (await p.textContent("#timer")) !== "", 12000)));
        const answeredIn = Date.now() - t; await new Promise(r => setTimeout(r, 3500));
        for (const p of pages) assert.equal(await p.locator("audio").count(), 1, "exactly one agent per call");
        console.log(`Round ${round}: 3 callers answered in ${(answeredIn / 1000).toFixed(1)} s`);
        await Promise.all(pages.map(async p => { await p.click("#call"); await p.close(); }));
        await new Promise(r => setTimeout(r, 4000)); // standby agents refill
      }
      console.log("PASS"); return;
    }
    page = await context.newPage();
    const problems = [];
    // livekit-client sometimes logs its own closing connections as errors at hang-up.
    const harmless = /^DataChannel error on \w+: User-Initiated Abort|^publisher data channel '\w+' closed unexpectedly/;
    page.on("pageerror", e => problems.push(e.message)); page.on("console", m => m.type() === "error" && !harmless.test(m.text()) && problems.push(m.text()));
    await page.goto(`http://127.0.0.1:8123/call?agent=${process.env.SILENT || process.env.INBOUND ? "acct-1" : "salon"}`);
    if (process.env.INBOUND) {
      // LiveKit gives a phone caller's room this same metadata and these attributes.
      await context.request.post("http://127.0.0.1:8123/api/owner/number", { data: { phone: "+442079460958", account_id: 1 } });
      const token = execFileSync(python, ["-c", `import json
from livekit import api
print(api.AccessToken("devkey","secret").with_identity("sip").with_attributes({"sip.trunkPhoneNumber":"+442079460958","sip.phoneNumber":"+447911123456"}).with_grants(api.VideoGrants(room_join=True,room="in-1")).with_room_config(api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name="receptionist",metadata=json.dumps({"inbound":True}))])).to_jwt())`]).toString().trim();
      await page.route("**/calls", r => r.fulfill({ json: { url: env.LIVEKIT_URL, token, call_id: "in-1" } }));
    }
    await page.click("#call:enabled");
    const turns = () => page.$$eval(".turn", ns => ns.map(n => ({ who: n.classList[1], text: n.childNodes[0].textContent, info: n.querySelector("small")?.textContent || "" })));
    const heard = async words => (await turns()).some(t => t.text.includes(words));
    await until("greeting", () => heard("Palm Studio Salon"), 25000);
    await until("agent audio in the browser", () => page.evaluate(() => [...document.querySelectorAll("audio")].some(a => a.currentTime > 0 && !a.paused)));
    if (process.env.INBOUND) {
      await page.fill("#text", "that's all"); await page.keyboard.press("Enter");
      await until("agent hangs up", async () => (await page.textContent("#state")) === "Call ended", 15000);
      let state; await until("charge and lead", async () => (state = await (await context.request.get("http://127.0.0.1:8123/api/state")).json()).balance === 9000, 15000);
      assert.equal(state.leads[0].phone, "+447911123456"); assert.equal(state.calls.length, 1);
      console.log((await turns()).map(t => t.text).join("\n"), "\nPASS"); return;
    }
    if (process.env.SILENT) {
      await until("check-in", () => heard("Are you still there?"), 25000);
      await until("hang up", async () => (await page.textContent("#state")) === "Call ended", 30000);
      await until("call log", async () => (await page.textContent("#calls")).includes("ended by silence"), 15000);
      // A client's own AI is charged: 5 minutes held, then one used and the rest returned.
      const { balance } = await (await context.request.get("http://127.0.0.1:8123/api/state")).json(); assert.equal(balance, 10000 - 1000);
      console.log((await turns()).map(t => t.text).join("\n"), "\nPASS"); return;
    }
    await until("first answer", () => heard("four o'clock on Thursday"), 20000);
    await until("interruption reply", () => heard("Of course, go ahead"), 20000);
    await until("booking on page", async () => (await page.textContent("#bookings")).includes("Aisha Khan"), 15000);
    await page.fill("#text", "typed hello"); await page.keyboard.press("Enter");
    await until("typed reply", () => heard("I can read you too"), 10000);
    await page.screenshot({ path: path.join(out, "desktop.png") });
    await page.fill("#text", "that's all"); await page.keyboard.press("Enter");
    await until("agent hangs up", async () => (await page.textContent("#state")) === "Call ended", 15000);
    const all = await turns(); console.table(all.map(t => ({ ...t, text: t.text.slice(0, 60) })));
    console.log(await page.textContent("#speed"));
    const cut = all.find(t => t.text.startsWith("Yes, there is paid"));
    assert(cut && cut.info.includes("interrupted") && cut.text.length < LONG.length, "the agent should stop when talked over");
    await until("call log", async () => (await page.textContent("#calls")).includes("ended by agent"), 15000);
    await page.setViewportSize({ width: 390, height: 844 }); await page.screenshot({ path: path.join(out, "mobile.png"), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    assert.deepEqual(problems, []);
    console.log("PASS");
  } catch (e) {
    console.error("FAIL", e.message, "\nPage:", await page?.textContent("#state").catch(() => ""), await page?.textContent("#notice").catch(() => ""), await page?.$$eval("#log > *", ns => ns.slice(-4).map(n => n.className + ": " + n.textContent)).catch(() => ""), "\n", text().split("\n").filter(l => !/\tDEBUG\t|libwebrtc:/.test(l)).slice(-25).join("\n")); process.exitCode = 1;
    if (page) await page.screenshot({ path: path.join(out, "fail.png") }).catch(() => {});
  } finally {
    await browser?.close(); services[1].kill("SIGINT");
    await Promise.race([new Promise(r => services[1].on("exit", r)), new Promise(r => setTimeout(r, 12000))]);
    services[0].kill("SIGKILL"); process.exit();
  }
})();
