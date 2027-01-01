import { expect, FrameLocator, Page, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { signInAsNewOwner } from "./sign-in";

/*
 * The card that ChatGPT and Claude draw in the chat, run in a real browser engine against the real API.
 * The host around it is a stand-in for each app's documented bridge: MCP Apps messages, or window.openai.
 * This proves the card. It does not prove how a particular app behaves; that is checked by hand on staging.
 */

type Bridge = "standard" | "chatgpt";
type Result = { structuredContent?: Record<string, unknown>; isError?: boolean; content?: { type: string; text: string }[] };
type Plan = { discovery_session_id: string; version: number; status: string; question: { id: string; prompt: string } | null };

const CARD = path.resolve("../api/src/gluons/mcp/widgets/card.html");
const COUNTRY = "Which country do you pay tax in?";
const MARKET = "Where will most of your customers be?";
const PARTNER = "Which print-on-demand partner will make and ship your products?";

class Host {
  calls: { name: string; args: Record<string, unknown> }[] = [];
  /** Runs before a tool call, to delay it, refuse it, or change the plan first. */
  before: (name: string, args: Record<string, unknown>) => Promise<Result | void> = async () => {};
  constructor(readonly web: Page, readonly page: Page, readonly bridge: Bridge) {}

  get card(): FrameLocator { return this.page.frameLocator("iframe"); }

  /** The same operations as the assistant's tools, through the API that shares their code. */
  async tool(name: string, args: Record<string, unknown>): Promise<Result> {
    const id = String(args.discovery_session_id || "");
    const { discovery_session_id: _id, archetype_id, idempotency_key, answer, ...rest } = args;
    const request: Record<string, [string, string, unknown?]> = {
      start_business_discovery: ["POST", "/v1/discovery/sessions", { archetype_id }],
      get_business_discovery_state: ["GET", `/v1/discovery/sessions/${id}`],
      answer_business_discovery: ["POST", `/v1/discovery/sessions/${id}/answers`, { ...rest, value: answer }],
      revise_business_discovery_answer: ["POST", `/v1/discovery/sessions/${id}/revise`, rest],
      get_owner_fit_questions: ["GET", `/v1/archetypes/${archetype_id}/owner-fit`],
      assess_owner_fit: ["POST", `/v1/archetypes/${archetype_id}/owner-fit`, { answers: rest }],
      materialize_business_blueprint: ["POST", `/v1/discovery/sessions/${id}/materialize`],
    };
    const [method, url, body] = request[name];
    const { ok, data } = await this.web.evaluate(async ([method, url, body, key]) => {
      const csrf = document.cookie.split("; ").find(item => item.startsWith("gluons_csrf="))?.slice(12) || "";
      const response = await fetch(`/api${url}`, { method: method as string, headers: { "Content-Type": "application/json",
        "X-CSRF-Token": decodeURIComponent(csrf), "Idempotency-Key": key as string }, body: body === undefined || body === null ? undefined : JSON.stringify(body) });
      return { ok: response.ok, data: await response.json() };
    }, [method, url, body ?? null, String(idempotency_key || crypto.randomUUID())]);
    if (ok) return { structuredContent: data };
    return { isError: true, content: [{ type: "text", text: `Error executing tool ${name}: ${JSON.stringify(data.error)}` }] };
  }

  async open() {
    await this.page.exposeFunction("gluonsTool", async (name: string, args: Record<string, unknown>) => {
      this.calls.push({ name, args });
      return await this.before(name, args) || this.tool(name, args);
    });
    await this.page.setContent(`<!doctype html><body style="margin:12px;background:#fff"></body>`);
    await this.page.evaluate(() => {
      const host = window as unknown as Record<string, unknown>;
      Object.assign(host, { sent: [], opened: [], notes: [], heights: [], widgetState: null });
      const push = (list: string, value: unknown) => (host[list] as unknown[]).push(value);
      window.addEventListener("message", async event => {
        const frame = document.querySelector("iframe")!; const message = event.data;
        if (event.source !== frame.contentWindow || !message) return;
        const reply = (result: unknown) => frame.contentWindow!.postMessage({ jsonrpc: "2.0", id: message.id, result }, "*");
        const call = host.gluonsTool as (name: string, args: unknown) => Promise<unknown>;
        if (message.openai) {  // The window.openai stand-in, below.
          const [name, value] = message.openai;
          if (name === "callTool") frame.contentWindow!.postMessage({ openaiReply: message.id, result: await call(value[0], value[1]) }, "*");
          if (name === "setWidgetState") host.widgetState = value;
          if (name === "sendFollowUpMessage") push("sent", value.prompt);
          if (name === "openExternal") push("opened", value.href);
          if (name === "notifyIntrinsicHeight") push("heights", value);
          return;
        }
        if (message.method === "ui/initialize") return reply({ protocolVersion: message.params.protocolVersion, hostInfo: { name: "Test host", version: "1" }, hostCapabilities: {}, hostContext: { theme: "light" } });
        if (message.method === "ui/notifications/initialized" && host.output) frame.contentWindow!.postMessage({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: { structuredContent: host.output } }, "*");
        if (message.method === "ui/notifications/size-changed") { push("heights", message.params.height); frame.style.height = `${message.params.height}px`; }
        if (message.method === "tools/call") reply(await call(message.params.name, message.params.arguments));
        if (message.method === "ui/message") { push("sent", message.params.content.text); reply({}); }
        if (message.method === "ui/open-link") { push("opened", message.params.url); reply({}); }
        if (message.method === "ui/update-model-context") { push("notes", message.params.content[0].text); reply({}); }
      });
    });
  }

  /** Draws the card for a tool result, or draws it again as an app does when the chat is reopened. */
  async draw(output: unknown) {
    const html = await readFile(CARD, "utf8");
    await this.page.evaluate(([html, output, bridge]) => {
      const host = window as unknown as Record<string, unknown>; const chatgpt = bridge === "chatgpt";
      host.output = chatgpt ? null : output;
      const inject = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">` + (chatgpt ? `<script>
        (() => { let id = 0; const waiting = new Map(); const send = (name, value) => parent.postMessage({ id: ++id, openai: [name, value] }, "*");
          addEventListener("message", event => { const done = waiting.get(event.data.openaiReply); if (done) { waiting.delete(event.data.openaiReply); done(event.data.result); } });
          const globals = () => dispatchEvent(new CustomEvent("openai:set_globals", { detail: {} }));
          window.openai = { theme: "light", toolOutput: ${JSON.stringify(output).replaceAll("<", "\\u003c")}, widgetState: ${JSON.stringify(host.widgetState).replaceAll("<", "\\u003c")},
            callTool: (name, args) => new Promise(done => { send("callTool", [name, args]); waiting.set(id, done); }),
            setWidgetState: async state => { window.openai.widgetState = state; send("setWidgetState", state); globals(); },
            sendFollowUpMessage: async value => send("sendFollowUpMessage", value), openExternal: value => send("openExternal", value),
            notifyIntrinsicHeight: value => send("notifyIntrinsicHeight", value) };
        })();<\/script>` : "");
      document.querySelector("iframe")?.remove();
      const frame = document.createElement("iframe"); frame.setAttribute("sandbox", "allow-scripts allow-forms");
      frame.style.cssText = "width:100%;max-width:420px;height:700px;border:0"; frame.srcdoc = (html as string).replace("<head>", `<head>${inject}`);
      document.body.append(frame);
    }, [html, output, this.bridge]);
  }

  read<T>(name: string) { return this.page.evaluate(key => (window as unknown as Record<string, unknown>)[key], name) as Promise<T>; }
  /** Waits until the app has stored the card's place. The card tells it by message, so a redraw must not overtake it. */
  keeps(place: Record<string, unknown>) {
    return expect.poll(async () => (await this.read<{ privateContent?: Record<string, unknown> } | null>("widgetState"))?.privateContent).toMatchObject(place);
  }
  asks(prompt: string | RegExp) { return expect(this.card.getByRole("heading", { name: prompt })).toBeVisible(); }
  tap(name: string | RegExp) { return this.card.getByRole("button", { name, exact: typeof name === "string" }).click(); }
  async country(code: string) { await this.card.getByRole("combobox", { name: "Country" }).selectOption(code); await this.tap("Answer"); }
}

async function start(page: Page, bridge: Bridge, archetype = "print_on_demand_merch") {
  await signInAsNewOwner(page, "Fictional Card Studio");
  const host = new Host(page, await page.context().newPage(), bridge);
  await host.open();
  const first = (await host.tool("start_business_discovery", { archetype_id: archetype })).structuredContent as unknown as Plan;
  await host.draw(first);
  await host.asks(COUNTRY);
  return { host, first };
}

async function finishQuestions(host: Host) {
  await host.asks(COUNTRY); await host.country("US");
  await host.asks(MARKET); await host.tap("In my own country");
  await host.asks(PARTNER); await host.tap(/^Printful/);
  await host.asks("Where will you sell?"); await host.tap("My own Shopify store");
  await host.asks(/physical sample/); await host.tap("Yes");
  await host.asks(/stop promising holiday delivery/); await host.tap("Yes");
  await host.asks(/cannot be returned/); await host.tap("Yes");
  await host.asks(/payment provider/); await host.tap("Stripe");
  await host.asks("Your answers are saved");
}

for (const bridge of ["standard", "chatgpt"] as const) {
  test(`the ${bridge} card goes from the first question to an agreed split and the finished plan`, async ({ page }, testInfo) => {
    const { host, first } = await start(page, bridge);
    const problems: string[] = [];
    host.page.on("console", message => { if (message.type() === "error") problems.push(message.text()); });
    host.page.on("pageerror", error => problems.push(error.message));
    await finishQuestions(host);
    await host.tap("Continue");

    await host.asks("A bit about you");
    const split = host.card.getByRole("button", { name: "See how we split the work" });
    await expect(split).toBeDisabled();
    for (const choice of ["Never, this is my first time", "Yes, I have them", "Under 5 hours", "Handle what you can, ask me to approve"]) await host.tap(choice);
    await expect(split).toBeEnabled();
    await split.click();

    await host.asks("Here’s how we split the work");
    for (const column of ["Gluons handles", "You decide", "You do"]) await expect(host.card.getByText(column, { exact: true })).toBeVisible();
    await host.page.locator("iframe").screenshot({ path: testInfo.outputPath("split.png") });
    await host.tap("Sounds good");
    await expect(host.card.getByRole("button", { name: "✓ Agreed" })).toBeDisabled();
    await expect.poll(() => host.read<string[]>("sent")).toEqual(["Sounds good. Build it."]);

    // The assistant builds the plan, and the app draws a new card with the result.
    const built = await host.tool("materialize_business_blueprint", { discovery_session_id: first.discovery_session_id });
    await host.page.evaluate(() => { (window as unknown as Record<string, unknown>).widgetState = null; });
    await host.draw(built.structuredContent);
    await host.asks("Your store is set up");
    await expect(host.card.getByText("Store preview. Nothing is published.")).toBeVisible();
    await expect(host.card.locator(".shop li")).toContainText(["Night Owl", "Slow Tide", "Day One"]);
    await expect(host.card.locator(".shop svg")).toHaveCount(3);
    await host.page.locator("iframe").screenshot({ path: testInfo.outputPath("built.png") });
    await expect(host.card.getByText(/paused until you approve/)).toBeVisible();
    await host.tap("Open Gluons");
    await expect.poll(() => host.read<string[]>("opened")).toHaveLength(1);
    expect(new URL((await host.read<string[]>("opened"))[0]).pathname).toBe("/live");
    await host.tap("See your store");
    await expect.poll(async () => new URL((await host.read<string[]>("opened")).at(-1)!).pathname).toMatch(/^\/store\/lpl_/);
    expect(problems).toEqual([]);
  });

  test(`the ${bridge} card never sends the owner back to a question they answered`, async ({ page }) => {
    const { host, first } = await start(page, bridge);
    await host.country("US");
    await host.asks(MARKET); await host.tap("In my own country");
    await host.asks(PARTNER);

    // Reopening the chat draws the card again with its first result.
    if (bridge === "chatgpt") await host.keeps({ version: first.version + 2 });
    await host.draw(first);
    if (bridge === "standard") {
      await expect(host.card.getByText("United States", { exact: true })).toBeVisible();
      await host.tap("Continue your plan");
    }
    await host.asks(PARTNER);
    await host.tap(/^Printify/);
    await host.asks("Where will you sell?");
    const answers = host.calls.filter(call => call.name === "answer_business_discovery");
    expect(answers.map(call => call.args.question_id)).toEqual(["q_tax_country", "q_country_and_market", "q_pod_partner"]);
  });
}

test("the owner's place survives a reopened chat while they answer the questions about themselves", async ({ page }) => {
  const { host, first } = await start(page, "chatgpt");
  await finishQuestions(host);
  await host.tap("Continue");
  await host.asks("A bit about you");
  await host.tap("Never, this is my first time");
  await host.keeps({ fit: { selling_experience: "never" } });
  await host.draw(first);
  await host.asks("A bit about you");
  await expect(host.card.getByRole("button", { name: "Never, this is my first time" })).toHaveAttribute("aria-pressed", "true");
  for (const choice of ["Yes, I have them", "Under 5 hours", "Handle what you can, ask me to approve"]) await host.tap(choice);
  await host.tap("See how we split the work");
  await host.asks("Here’s how we split the work");
  await host.tap("Sounds good");
  await expect(host.card.getByRole("button", { name: "✓ Agreed" })).toBeVisible();
  await host.keeps({ agreed: true });
  await host.draw(first);
  await expect(host.card.getByRole("button", { name: "✓ Agreed" })).toBeDisabled();
  expect(await host.read<string[]>("sent")).toHaveLength(1);
});

test("a tap on a plan that moved on elsewhere shows the latest step", async ({ page }) => {
  const { host, first } = await start(page, "standard");
  // The owner types the answer in the chat while the card still shows the question.
  await host.tool("answer_business_discovery", { discovery_session_id: first.discovery_session_id, question_id: "q_tax_country", answer: "GB", expected_version: first.version });
  await host.country("US");
  await host.asks(MARKET);
  await expect(host.card.getByRole("status")).toContainText("already moved on");
  const plan = (await host.tool("get_business_discovery_state", { discovery_session_id: first.discovery_session_id })).structuredContent as { answers: { value: unknown }[] };
  expect(plan.answers.map(item => item.value)).toContain("GB");
});

test("a risk warning can be accepted or answered differently in the card", async ({ page }) => {
  const { host } = await start(page, "standard", "clothing_streetwear_brand");
  await host.country("US");
  await host.asks(MARKET); await host.tap("In my own country");
  await host.asks(/How many designs/);
  await host.card.getByRole("spinbutton").fill("4"); await host.tap("Answer");
  const launch = "Will you launch with stock already made, or take pre-orders and manufacture after?";
  await host.asks(launch);
  await host.card.getByRole("button", { name: /pre-?order/i }).first().click();
  await host.tap("Pick a different answer");
  await host.asks(launch);
  await host.card.getByRole("button", { name: /pre-?order/i }).first().click();
  await host.tap("I understand, keep my answer");
  // The warning already hides the question, so wait for the accepting call itself to reach the host.
  await expect.poll(() => host.calls.filter(call => call.args.acknowledge).length).toBe(1);
  await expect(host.card.getByRole("heading", { name: launch })).toBeHidden();
  const accepted = host.calls.filter(call => call.args.acknowledge);
  expect(accepted[0].args.acknowledge).toEqual(["preorder_reserve"]);
});

test("questions with several answers send all of them, within the limits", async ({ page }) => {
  const { host } = await start(page, "standard", "digital_products_templates");
  await host.country("US");
  await host.asks(MARKET); await host.tap("In my own country");
  await host.asks(/Choose all that apply/);
  await expect(host.card.getByRole("button", { name: "Continue", exact: true })).toBeDisabled();
  await host.tap("Ebooks and guides"); await host.tap("Templates and spreadsheets"); await host.tap("Code or UI kits"); await host.tap("Code or UI kits");
  await host.tap("Continue");
  await expect(host.card.getByRole("heading", { name: /Choose all that apply/ })).toBeHidden();
  expect((host.calls.filter(call => call.name === "answer_business_discovery").at(-1)!.args.answer as string[]).sort()).toEqual(["ebooks", "templates"]);
});

test("refusals and slow answers stay readable, and one tap sends one answer", async ({ page }) => {
  const { host } = await start(page, "chatgpt");
  // The list only offers real countries, so the refusal comes from changing the answer on its way to the API.
  host.before = async (name, args) => name === "answer_business_discovery" ? host.tool(name, { ...args, answer: "1" }) : undefined;
  await host.country("US");
  await expect(host.card.getByRole("alert")).toHaveText("Enter a two-letter country code, such as US, GB, DE or IN.");
  host.before = async name => name === "answer_business_discovery" ? { isError: true, content: [{ type: "text", text: "upstream <html>502" }] } : undefined;
  await host.country("US");
  await expect(host.card.getByRole("alert")).toHaveText("Gluons couldn't do that step. Try again.");
  host.before = async () => { await new Promise(done => setTimeout(done, 700)); };
  await host.tap("Answer");
  await expect(host.card.getByRole("button", { name: "Answer" })).toBeDisabled();
  await host.asks(MARKET);
  await host.tap("In my own country");
  await expect(host.card.getByRole("button", { pressed: false }).first()).toBeDisabled();
  await host.asks(PARTNER);
  expect(host.calls.filter(call => call.name === "answer_business_discovery")).toHaveLength(4);

  // An answer can be changed, and the server asks everything after it again.
  await host.tap("Change my last answer");
  await host.asks(MARKET);
});

test("the card grows and shrinks with its content", async ({ page }) => {
  const { host } = await start(page, "standard");
  await host.country("US"); await host.asks(MARKET); await host.tap("In my own country");
  await host.asks(PARTNER); await host.tap(/^Printful/); await host.asks("Where will you sell?");
  await expect.poll(async () => { const heights = await host.read<number[]>("heights"); return Math.max(...heights) > heights.at(-1)!; }).toBe(true);
  const size = await host.card.locator(".card").evaluate(node => ({ overflow: node.scrollWidth - node.clientWidth, card: node.getBoundingClientRect().height, page: innerHeight }));
  expect(size.overflow).toBeLessThanOrEqual(0);
  expect(Math.abs(size.card - size.page)).toBeLessThanOrEqual(2);
});

test("the country saved with the business is one tap, and any other is chosen by name", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Passport Studio");
  const host = new Host(page, await page.context().newPage(), "standard");
  await host.open();
  const first = (await host.tool("start_business_discovery", { archetype_id: "print_on_demand_merch" })).structuredContent as unknown as Plan;
  await host.draw({ ...first, question: { ...first.question, suggested_value: "US" } });
  await host.asks(COUNTRY);
  await expect(host.card.getByRole("combobox")).toHaveCount(0);
  await host.tap("Another country");
  await host.country("DE");
  await host.asks(MARKET);
  expect(host.calls.find(call => call.name === "answer_business_discovery")!.args.answer).toBe("DE");
});
