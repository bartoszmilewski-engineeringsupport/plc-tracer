// The browser view, end to end: load, switch scenarios, the console, and the audit D-3 / D-9 fixes.
import { test, expect } from "@playwright/test";

const ready = (page) => expect(page.locator("#db-info")).toContainText("in memory", { timeout: 30_000 });
const pressed = (page) => page.$$eval('#scenarios button[aria-pressed="true"]', (bs) => bs.map((b) => b.dataset.name));

test("a scenario loads, its trace shows, and the inputs summary is filled", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto("#jam_pe3/M1");
  await ready(page);
  await expect(page.locator("#why-title")).toContainText("M1");
  await expect(page.locator("#inputs-summary")).toContainText("inputs");
  expect(await pressed(page)).toEqual(["jam_pe3"]);
  expect(errors).toEqual([]);
});

test("every scenario button loads its scenario", async ({ page }) => {
  await page.goto("#normal");
  await ready(page);
  for (const name of await page.$$eval("#scenarios button", (bs) => bs.map((b) => b.dataset.name))) {
    await page.click(`#scenarios button[data-name="${name}"]`);
    await expect(page.locator("#db-info")).toContainText("in memory");
    expect(await pressed(page)).toEqual([name]);
  }
});

// D-3: picking the scenario again must restore the graph, not run the delete again
test("a write query is not re-run when the scenario is reloaded", async ({ page }) => {
  await page.goto("#jam_pe3/M1");
  await ready(page);
  await page.fill("#query", "MATCH (n) DETACH DELETE n");
  await page.click("#run");
  await expect(page.locator("#query-info")).toContainText("The graph changed");
  await page.click('#scenarios button[data-name="broken_m4"]');
  await ready(page);
  await expect(page.locator("#query-info")).toContainText("Not run again");
  await page.fill("#query", "MATCH (n) RETURN count(n) AS nodes");
  await page.click("#run");
  const nodes = Number(await page.locator("#result td").first().textContent());
  expect(nodes).toBeGreaterThan(100);
  await page.click('[data-ask="C1"]');
  await expect(page.locator("#inputs-summary")).not.toContainText("physical input itself");
});

// D-9: a failed load keeps the button of the scenario that is still on screen
test("a failed scenario load leaves the shown scenario's button pressed", async ({ page }) => {
  await page.route("**/data/broken_m4.json", (r) => r.fulfill({ status: 404, body: "missing" }));
  await page.goto("#jam_pe3/M1");
  await ready(page);
  await page.click('#scenarios button[data-name="broken_m4"]');
  await expect(page.locator("#db-info")).toContainText("Could not load broken_m4");
  expect(await pressed(page)).toEqual(["jam_pe3"]);
});

test("text from the demo folder is shown as text, never run as HTML", async ({ page }) => {
  const evil = '<img src=x onerror="window.__xss=1">';
  await page.route("**/data/jam_pe3.json", async (r) => {
    const body = await (await r.fetch()).json();
    for (const z of body.graph.nodes.Zone || []) z.description = evil;
    for (const d of body.graph.nodes.Device || []) d.location = evil;
    body.title = evil;
    await r.fulfill({ json: body });
  });
  await page.goto("#jam_pe3/M1");
  await ready(page);
  await page.click('[data-ask="C3"]');
  expect(await page.evaluate(() => window.__xss)).toBeUndefined();
  expect(await page.locator("img[src=x]").count()).toBe(0);
});

// W-1: a cause that is not one of the inputs was always said to act "through the safety relay"
test("a latch older than the loaded history is not blamed on the safety relay", async ({ page }) => {
  await page.goto("#stale_jam/M1");
  await ready(page);
  const summary = page.locator("#inputs-summary");
  await expect(summary).toContainText("latched before the loaded event history");
  await expect(summary).not.toContainText("safety relay");
});

test("an e-stop is still explained through the safety relay", async ({ page }) => {
  await page.goto("#estop_es2/M3");
  await ready(page);
  await expect(page.locator("#inputs-summary")).toContainText("safety relay's wiring");
});

test("a runtime error shows in the browser trace with its file and line", async ({ page }) => {
  await page.goto("#load_cell_over_range/LC1");
  await ready(page);
  await expect(page.locator("body")).toContainText("line.st:68");
});
