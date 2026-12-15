import { expect, test } from "./fixtures";

const approval = (id: string, title: string, marketplaces: string[]) => ({
  id,
  automation_id: "sample-automation",
  run_id: "sample-run",
  conversation_id: `sample-${id}`,
  title,
  revision_id: `revision-${id}`,
  action: "update",
  marketplaces,
  targets: {},
  review_token: "0".repeat(64),
  status: "pending",
  state: "waiting for approval",
  changes: {
    price: { before: 45, after: 36 },
    fields: [],
    marketplaces: marketplaces.map((marketplace) => ({ marketplace, before: 45, after: 36 })),
  },
});

test("dismisses a reviewed set of pending approvals without any marketplace action", async ({ page, request, phone }, info) => {
  expect((await (await request.get("/api/status")).json()).sandbox, "Use only the offline sandbox").toBe(true);
  let waiting = [
    approval("a1", "Wool overshirt", ["ebay"]),
    approval("a2", "Canvas tote", ["poshmark"]),
  ];
  let posted: { confirm?: boolean; approval_ids?: string[] } | undefined;
  await page.route("**/api/automations/approvals", (route) =>
    route.request().method() === "GET" ? route.fulfill({ json: waiting }) : route.fallback());
  await page.route("**/api/automations/approvals/bulk-dismiss", (route) => {
    posted = route.request().postDataJSON();
    const ids = new Set(posted?.approval_ids ?? []);
    const dismissed = waiting.filter((row) => ids.has(row.id)).map((row) => ({ ...row, status: "dismissed", state: "dismissed" }));
    waiting = waiting.filter((row) => !ids.has(row.id));
    return route.fulfill({ json: { results: dismissed } });
  });
  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).first().click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Automations", exact: true }).click();
  } else {
    await page.getByRole("button", { name: "Automations", exact: true }).click();
  }
  await expect(page.getByText("Waiting for approval")).toBeVisible();
  const beforeName = `approval-review-${info.project.name}`;
  const beforePath = info.outputPath(`${beforeName}.png`);
  await page.screenshot({ path: beforePath, fullPage: true, animations: "disabled" });
  await info.attach(beforeName, { path: beforePath, contentType: "image/png" });

  await page.getByRole("checkbox", { name: "Select all awaiting approvals" }).click();
  await expect(page.getByRole("button", { name: "Dismiss selected (2)" })).toBeVisible();
  await page.getByRole("button", { name: "Dismiss selected (2)" }).click();
  await page.getByRole("button", { name: "Dismiss 2", exact: true }).click();
  await expect.poll(() => posted).toMatchObject({ confirm: true, approval_ids: ["a1", "a2"] });
  await expect(page.getByText("Waiting for approval")).toHaveCount(0);

  const name = `approval-dismissed-${info.project.name}`;
  const path = info.outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true, animations: "disabled" });
  await info.attach(name, { path, contentType: "image/png" });
});
