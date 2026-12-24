import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { DuplicateSkuWarning, SkuInventory } from "./DuplicateSkuWarning";

describe("duplicate SKU advice", () => {
  function render(sku: string, status = "sold", other = " AB 12 ") {
    return renderToStaticMarkup(
      <SkuInventory listings={[
        { id: "self", sku, title: "This listing" },
        { id: "other", sku: other, title: "Other jacket", status },
      ]}>
        <DuplicateSkuWarning sku={sku} currentId="self" onClear={() => {}} />
      </SkuInventory>,
    );
  }

  it.each(["draft", "active", "sold"])("finds a different %s listing despite case and spacing", status => {
    const html = render(" aB12 ", status);
    expect(html).toContain("SKU already in use");
    expect(html).toContain("Other jacket");
    expect(html).toContain("?listing=other");
    expect(html).toContain("Clear SKU");
  });

  it("ignores blank values, the current listing and partial matches", () => {
    expect(render(" ", "active", " ")).toBe("");
    expect(render("AB123")).toBe("");
    expect(render("AB-12")).toBe("");
  });
});
