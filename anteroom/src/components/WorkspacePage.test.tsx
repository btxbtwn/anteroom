import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { RowList, ScrollableList } from "./WorkspacePage";

describe("ScrollableList", () => {
  it("caps a long list to a scrollable, keyboard-reachable group", () => {
    const html = renderToStaticMarkup(
      <ScrollableList label="Long list">
        <ul><li>One</li></ul>
      </ScrollableList>,
    );
    expect(html).toContain('role="group"');
    expect(html).toContain('aria-label="Long list"');
    expect(html).toContain('tabindex="0"');
    expect(html).toContain("max-h-80");
    expect(html).toContain("overflow-y-auto");
  });

  it("lets RowList scroll its rows", () => {
    const html = renderToStaticMarkup(
      <RowList scrollable label="Rows">
        <li>One</li>
      </RowList>,
    );
    expect(html).toContain('aria-label="Rows"');
    expect(html).toContain("max-h-80");
    expect(html).toContain("divide-y");
  });
});
