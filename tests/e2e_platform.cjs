// The whole dashboard in a real browser, in practice mode: no keys and nothing really sent.
// Run: node tests/e2e_platform.cjs   (SHOTS=/folder keeps the screenshots)
const { spawn, execFileSync } = require("child_process");
const fs = require("fs"), os = require("os"), path = require("path"), assert = require("assert");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, ".."), tmp = fs.mkdtempSync(path.join(os.tmpdir(), "e2e-")), out = process.env.SHOTS || tmp, python = path.join(root, ".venv/bin/python");
const env = { ...process.env, DATABASE_PATH: path.join(tmp, "e2e.db"), NO_PROXY: "127.0.0.1" };
// Empty values also stop a local .env from switching real services on.
for (const k of ["ANTHROPIC_API_KEY", "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "ELEVEN_API_KEY", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "PUBLIC_URL", "SIGNUPS", "SIP_OUTBOUND_TRUNK_ID", "PROVIDERS"]) env[k] = "";
execFileSync(python, ["-c", `import openpyxl,sys
b=openpyxl.Workbook()
for r in [["Name","Phone","City"],["Ravi Kumar",9876500001,"Hyderabad"],["Meena Rao","98765 00002","Pune"],["No phone","12",""]]: b.active.append(r)
b.save(sys.argv[1])`, path.join(tmp, "leads.xlsx")]);
const log = fs.openSync(path.join(tmp, "log"), "w"), server = spawn(python, ["run.py", "--port", "8124"], { cwd: root, env, stdio: ["ignore", log, log] });

(async () => {
  let browser, page;
  const problems = [];
  try {
    for (let i = 0; !(await fetch("http://127.0.0.1:8124/").catch(() => ({}))).ok; i++) { assert(i < 100, "server did not start"); await new Promise(r => setTimeout(r, 200)); }
    browser = await chromium.launch({ args: ["--proxy-server=direct://"] });
    page = await browser.newPage({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: 2 });
    page.setDefaultTimeout(9000);
    page.on("pageerror", e => problems.push(e.message)); page.on("console", m => m.type() === "error" && !/401/.test(m.text()) && problems.push(m.text())); page.on("dialog", d => d.accept());
    const see = t => page.getByText(t).first().waitFor(), go = async n => { await page.locator("nav a", { hasText: n }).click(); await page.waitForTimeout(300); }, shot = (n, fullPage = true) => page.screenshot({ path: path.join(out, `${n}.png`), fullPage });
    await page.goto("http://127.0.0.1:8124/"); await page.getByRole("tab", { name: "Real estate" }).click(); await see("Budget and move date saved, viewing booked for Thursday"); await page.evaluate(() => scrollTo(0, 0)); await shot("site-top", false); await shot("site");
    for (const width of [390, 720]) { await page.setViewportSize({ width, height: 844 }); await page.waitForTimeout(200); assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, "the website is too wide"); await shot(`site-${width}`); }
    await page.setViewportSize({ width: 1280, height: 860 }); await page.goto("http://127.0.0.1:8124/app#signup");
    await page.getByLabel("Business name").fill("Glow Salon"); await page.getByLabel("Country").selectOption("IN"); await page.getByLabel("Email").fill("owner@example.com"); await page.getByLabel(/Password/).fill("long enough");
    await page.getByRole("button", { name: "Create account" }).click();
    await see("What's connected");

    // A visitor asks about the service, and an invited client joins. Neither sees the owner's things.
    const visitor = await (await browser.newContext()).newPage(); visitor.setDefaultTimeout(9000); visitor.on("pageerror", e => problems.push(e.message));
    await visitor.goto("http://127.0.0.1:8124/#contact"); await visitor.getByLabel("Your name").fill("Dana"); await visitor.getByLabel("Business", { exact: true }).fill("Dana Dental"); await visitor.getByLabel(/Phone or WhatsApp/).fill("07911 123456"); await visitor.getByRole("checkbox").check(); await visitor.getByRole("button", { name: "Send" }).click(); await visitor.getByText(/Start your number with/).waitFor();
    await visitor.getByLabel(/Phone or WhatsApp/).fill("+44 7911 123456"); await visitor.getByRole("button", { name: "Send" }).click(); await visitor.getByText("Thank you. We'll be in touch soon.").waitFor();
    await visitor.getByRole("link", { name: "Client sign in" }).first().click(); await visitor.getByText("New clients join with the link we send them.").waitFor(); assert.equal(await visitor.getByLabel("Business name").count(), 0);
    await go("Leads"); await page.reload(); await see("Dana"); await go("Owner"); await page.getByLabel("Business", { exact: true }).fill("Dana Dental"); await page.getByRole("button", { name: "Create invitation link" }).click();
    const link = await page.getByLabel(/Send this link/).inputValue(); await shot("invite", false); await visitor.goto("about:blank"); await visitor.goto(link); assert.equal(await visitor.getByLabel("Business name").inputValue(), "Dana Dental"); await visitor.screenshot({ path: path.join(out, "join.png") });
    await visitor.getByLabel("Email").fill("dana@example.com"); await visitor.getByLabel(/Password/).fill("long enough"); await visitor.getByRole("button", { name: "Create account" }).click(); await visitor.getByText("What's connected").waitFor(); assert.equal(await visitor.locator("nav a", { hasText: "Owner" }).count(), 0); await visitor.context().close();
    await page.reload(); await go("Leads"); await page.waitForTimeout(100); await go("Home");

    // An ad lead is answered, chats, and books.
    await page.getByLabel("Phone").fill("98765 43210"); await page.getByLabel("What they need").fill("Bridal makeup"); await page.getByRole("button", { name: "Send test lead" }).click();
    await go("Chats"); await page.locator(".people button", { hasText: "Asha" }).click(); await page.waitForFunction(() => document.querySelector(".talk header")?.textContent.includes("Asha")); await page.locator(".msg.out").first().waitFor();
    const customer = async t => { const n = await page.locator(".msg.out").count(); await page.getByLabel("Pretend to be the customer").fill(t); await page.keyboard.press("Enter"); await page.waitForFunction(n => document.querySelectorAll(".msg.out").length > n, n); };
    await customer("What is the price?"); await customer("Yes, please book it"); await see(/Done! Booked/);
    await page.getByLabel("Reply as staff").fill("See you soon, Asha!"); await page.getByRole("button", { name: "Reply", exact: true }).click(); await see("See you soon, Asha!");
    await shot("chats", false);
    await go("Calls and bookings"); await see("+919876543210");

    // Excel upload to campaign.
    await go("Leads"); await page.setInputFiles("input[type=file]", path.join(tmp, "leads.xlsx")); await page.getByLabel(/These people agreed/).check(); await page.getByRole("button", { name: "Upload" }).click();
    await see("Ravi Kumar"); await see(/2 added.*1 skipped/); await shot("leads");
    await page.getByRole("button", { name: "Message or call 2" }).click(); await page.getByLabel(/Follow up automatically/).check(); await page.getByLabel(/These people agreed/).check(); await shot("campaign-new");
    await page.getByRole("button", { name: "Start campaign" }).click(); await see("Campaign started for 2 leads.");
    await page.waitForTimeout(2000); await page.reload(); await page.waitForFunction(() => document.querySelector("tbody .num")?.textContent === "2"); await shot("campaigns");
    await go("Chats"); await page.locator(".people button", { hasText: "Ravi Kumar" }).click(); await page.waitForFunction(() => document.querySelector(".talk header")?.textContent.includes("Ravi"));
    await page.getByLabel("Pretend to be the customer").fill("STOP"); await page.keyboard.press("Enter"); await see("This person asked not to be contacted.");

    // Settings are saved and read back.
    await go("Automation"); await page.getByRole("button", { name: "Add follow-up" }).click(); await page.getByRole("button", { name: "Save automation" }).click(); await see("Automation saved."); assert.equal(await page.getByLabel("Hours", { exact: true }).count(), 3); await shot("automation");
    await go("Settings"); await page.getByLabel("AI's name").fill("Riya"); await page.getByLabel(/Services, one per line/).fill("Facial | 45 | ₹1,500\nHaircut | 30 | ₹400"); await page.getByRole("button", { name: "Save business" }).click(); await see("Business saved."); await page.reload(); await see("What the AI knows"); assert.equal(await page.getByLabel("AI's name").inputValue(), "Riya"); assert.match(await page.getByLabel(/Services, one per line/).inputValue(), /Facial \| 45 \| ₹1,500/); await shot("settings");
    await go("Credits"); await see("AI chat with Asha"); await shot("credits");
    await go("Owner"); await see("Your money"); await see("Prices and margin"); await page.getByLabel("Rupees", { exact: true }).fill("250"); await page.getByRole("button", { name: "Add credits" }).click(); await see("Credits added."); await shot("owner");
    await go("Home"); await see("Send test lead"); await shot("home");
    for (const width of [390]) { await page.setViewportSize({ width, height: 844 }); for (const n of ["home", "leads", "chats", "campaigns", "automation", "calls", "credits", "settings", "owner"]) { await page.goto(`http://127.0.0.1:8124/app#${n}`); await page.waitForTimeout(400); assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, `${n} is too wide`); if (["home", "chats"].includes(n)) await shot(`phone-${n}`, false); } }
    await page.emulateMedia({ colorScheme: "dark" }); await page.setViewportSize({ width: 1280, height: 860 }); await page.goto("http://127.0.0.1:8124/app#home"); await page.waitForTimeout(400); await shot("dark");
    assert.deepEqual(problems, []); console.log("PASS");
  } catch (e) {
    process.exitCode = 1; console.error("FAIL", e.message, problems, fs.readFileSync(path.join(tmp, "log"), "utf8").slice(-2500));
    await page?.screenshot({ path: path.join(out, "fail.png") }).catch(() => {});
  } finally { await browser?.close(); server.kill("SIGINT"); await new Promise(r => { server.on("exit", r); setTimeout(r, 8000); }); process.exit(); }
})();
