import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { categoryPathOptions, CategoryTreeSelect, DependentSelectPair, EbayCategorySelect, groupedChoices, SearchableMultiSelect, SearchableSelect, SegmentedTabs } from "./ListingFormControls";

describe("marketplace choice controls", () => {
  it("identifies an unsupported saved choice without silently clearing it", () => {
    const html = renderToStaticMarkup(<SearchableSelect id="size" fieldKey="size" value="Unknown size"
      options={["S", "M", "L"]} onChange={() => { throw new Error("Rendering must not save"); }} />);
    expect(html).toContain("Saved value");
    expect(html).toContain("Unknown size");
    expect(html).toContain('aria-invalid="true"');
    expect(html).toContain('role="alert"');
  });

  it("permits native free-text values outside the suggestions", () => {
    const html = renderToStaticMarkup(<SearchableSelect id="brand" fieldKey="brand" value="Independent maker"
      options={["Nike"]} selectionOnly={false} onChange={() => {}} />);
    expect(html).not.toContain("Saved value");
    expect(html).not.toContain('aria-invalid="true"');
  });

  it.each([
    ["condition", ["New With Tags/Box", "Pre-Owned - Good"]],
    ["size", ["S", "M", "L"]],
    ["primaryColor", ["Black", "White"]],
  ])("shows the empty meaning on an empty %s select instead of Search", (fieldKey, options) => {
    const html = renderToStaticMarkup(<SearchableSelect id={fieldKey} fieldKey={fieldKey} value=""
      options={options} onChange={() => {}} />);
    expect(html).toContain('placeholder="Choose…"');
    expect(html).not.toContain('placeholder="Search"');
  });

  it.each([
    { fieldKey: "condition", value: "Pre-Owned - Good", options: ["Pre-owned"] },
    { fieldKey: "depop_specifics.size", value: "M", options: ["S / 8", "M / 10", "L / 12"] },
  ])("preserves $fieldKey without a warning when a reference list omits its saved value", ({ fieldKey, value, options }) => {
    const html = renderToStaticMarkup(<SearchableSelect id={fieldKey} fieldKey={fieldKey}
      value={value} options={options} choicesVerified={false} onChange={() => { throw new Error("Rendering must not save"); }} />);
    expect(html).toContain(`value="${value}"`);
    expect(html).not.toContain('role="alert"');
    expect(html).not.toContain("aria-describedby");
    expect(html).not.toContain('aria-invalid="true"');
  });

  it("shows every selected value and permits correction of unavailable entries", () => {
    const html = renderToStaticMarkup(<SearchableMultiSelect id="season" fieldKey="ebay_specifics.season"
      value={["Spring", "Summer", "Obsolete"]} options={["Spring", "Summer", "Winter"]} maxValues={2}
      onChange={() => { throw new Error("Rendering must not save"); }} />);
    expect(html).toContain('aria-label="Remove Spring"');
    expect(html).toContain('aria-label="Remove Summer"');
    expect(html).toContain('aria-label="Remove Obsolete"');
    expect(html).toContain("Unavailable saved values: Obsolete");
    expect(html).toContain("Choose at most 2 values.");
    const field = html.slice(html.indexOf('data-slot="multi-select"'), html.indexOf('data-slot="combobox-popup"'));
    expect(field).toContain('aria-label="Remove Spring"');
    expect(field).toContain('data-listing-field="ebay_specifics.season"');
  });

  it("puts the hint and the selected count on one line under the field", () => {
    const html = renderToStaticMarkup(<SearchableMultiSelect id="occasion" fieldKey="depop_specifics.occasion"
      value={["Casual"]} options={["Casual", "Going out", "Holiday"]} maxValues={3} help="Add up to 3"
      onChange={() => { throw new Error("Rendering must not save"); }} />);
    expect(html).toContain('id="occasion-help"');
    expect(html).toContain("Add up to 3");
    expect(html).toContain('aria-label="1 of 3 selected"');
    expect(html).toContain(">1/3<");
    expect(html).toContain('aria-describedby="occasion-help"');
    const field = html.slice(html.indexOf('data-slot="multi-select"'), html.indexOf('id="occasion-help"'));
    expect(field).toContain('aria-label="Clear values"');
  });

  it("offers a clear control for a saved Depop style", () => {
    const html = renderToStaticMarkup(<SearchableMultiSelect id="style" fieldKey="depop_specifics.style"
      value={["Casual", "Minimalist", "Indie"]}
      options={["Casual", "Minimalist", "Indie", "Streetwear"]}
      onChange={() => { throw new Error("Rendering must not save"); }} />);
    expect(html).toContain('aria-label="Clear values"');
    expect(html).toContain('aria-label="Show options"');
    expect(html).toContain("Casual");
    expect(html).toContain("Minimalist");
    expect(html).toContain("Indie");
  });

  it("uses Choose… as the default placeholder for empty searchable selects", () => {
    const html = renderToStaticMarkup(<SearchableSelect id="condition" fieldKey="condition" value=""
      options={["New", "Pre-owned"]} onChange={() => {}} />);
    expect(html).toContain('placeholder="Choose…"');
    expect(html).not.toContain('placeholder="Search"');
  });

  it("gives SegmentedTabs a roving tabIndex so the tablist is a single Tab stop", () => {
    const html = renderToStaticMarkup(
      <SegmentedTabs
        label="Format"
        value="auction"
        tabs={[{ id: "fixed", label: "Fixed" }, { id: "auction", label: "Auction" }]}
        onChange={() => {}}
      />,
    );
    const matches = [...html.matchAll(/role="tab"[^>]*tabindex="(-1|0)"[^>]*aria-selected="(true|false)"/gi)]
      .map((match) => [match[1], match[2]]);
    expect(matches).toEqual([["-1", "false"], ["0", "true"]]);
  });
});

describe("category tree dropdown", () => {
  const ignore = () => { throw new Error("Rendering must not save"); };

  it("shows the chosen path with an arrow between each level", () => {
    const html = renderToStaticMarkup(<CategoryTreeSelect id="category" fieldKey="direct_category_ids.depop"
      value="Men > Bottoms > Jeans" choices={[
        { label: "Men > Bottoms > Jeans", id: "menswear_jeans" },
        { label: "Men > Tops > T-shirts", id: "menswear_tshirts" },
        { label: "Women > Dresses > Mini", id: "womenswear_mini" },
      ]} onChange={ignore} />);
    expect(html).toContain("Men → Bottoms → Jeans");
    expect(html).toContain('aria-label="Category: Men → Bottoms → Jeans"');
    expect(html).toContain('aria-haspopup="dialog"');
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain('data-listing-field="direct_category_ids.depop"');
    expect(html).not.toContain("<select");
  });

  it("asks for a category when none is chosen yet", () => {
    const html = renderToStaticMarkup(<CategoryTreeSelect id="category" fieldKey="mercari_specifics.nativeCategoryId"
      value="" choices={[
        { label: "Shoes", id: "69" },
        { label: "Furniture", id: "61" },
      ]} onChange={ignore} />);
    expect(html).toContain("Choose a category");
    expect(html).toContain('data-listing-field="mercari_specifics.nativeCategoryId"');
  });

  it("keeps a saved category that is outside the list and asks the seller to replace it", () => {
    const html = renderToStaticMarkup(<CategoryTreeSelect id="category" fieldKey="direct_category_ids.mercari"
      value="Kids > Girls tops > Gone" choices={[
        { label: "Kids > Girls tops > Girls (4+)", id: "1911" },
      ]} onChange={ignore} />);
    expect(html).toContain("Kids → Girls tops → Gone");
    expect(html).toContain("Saved category");
    expect(html).toContain('role="alert"');
  });

  it("says when the marketplace gave no categories", () => {
    const html = renderToStaticMarkup(<CategoryTreeSelect id="category" fieldKey="direct_category_ids.mercari"
      value="" choices={[]} onChange={ignore} />);
    expect(html).toContain("No categories are available yet.");
  });
});

describe("dependent category dropdowns", () => {
  const departments = [{
    id: "women",
    label: "Women",
    items: [
      { type: "category" as const, label: "Jeans", value: "women/jeans", children: [
        { label: "Skinny", value: "women/jeans/skinny" }, { label: "None", value: "women/jeans" },
      ] },
      { type: "group" as const, label: "Global & Traditional Wear", items: [
        { type: "category" as const, label: "Kilts", value: "women/kilts", children: [] },
      ] },
    ],
  }];

  it("shows the department, group and category with arrows, and the subcategory beside it", () => {
    const html = renderToStaticMarkup(<DependentSelectPair id="category" value="women/jeans/skinny" departments={departments} onChange={() => {}} />);
    expect(html).toContain("Women → Jeans");
    expect(html).toContain("Subcategory");
    expect(html).toContain("→</span>");
    expect(html).toContain(">Skinny</option>");
    expect(html).toContain(">None</option>");
    expect(html).toContain("Select Subcategory (optional)");
  });

  it("shows a group in the chosen path", () => {
    const html = renderToStaticMarkup(<DependentSelectPair id="category" value="women/kilts" departments={departments} onChange={() => {}} />);
    expect(html).toContain("Women → Global &amp; Traditional Wear → Kilts");
    expect(html).not.toContain("<select");
  });
});

describe("categoryPathOptions", () => {
  it("collapses the same category searched under differently cased paths", () => {
    expect(categoryPathOptions("", ["Men", "men", "Kids", "kids", "Women"])).toEqual(["Men", "Kids", "Women"]);
  });

  it("keeps the saved category first so it round-trips", () => {
    expect(categoryPathOptions("Kids > Shirts", ["Men > Shirts", "kids > shirts"])).toEqual(["Kids > Shirts", "Men > Shirts"]);
  });

  it("drops blank paths and keeps distinct categories apart", () => {
    expect(categoryPathOptions("", ["", "  ", "Men > Jeans", "Men > Shirts"])).toEqual(["Men > Jeans", "Men > Shirts"]);
  });
});

describe("groupedChoices", () => {
  it("keeps the marketplace's order and starts a heading wherever it changes", () => {
    expect(groupedChoices(["XS (0-2)", "S (4-6)", "XS Petite", "30", "One size"], {
      "XS (0-2)": "Standard", "S (4-6)": "Standard", "XS Petite": "Petite", "30": "Inch",
    }).map((group) => [group.value, group.items])).toEqual([
      ["Standard", ["XS (0-2)", "S (4-6)"]], ["Petite", ["XS Petite"]], ["Inch", ["30"]], ["", ["One size"]],
    ]);
  });
});

it("uses live category search for Canada even when the US tree is cached", () => {
  const client = new QueryClient();
  client.setQueryData(["seller-region"], { country: "CA", currency: "CAD" });
  client.setQueryData(["catalog-categories", "ebay"], { coverage: "tree", complete: true, nodes: [
    { id: "123", path: "US category", label: "US category", is_leaf: true, has_children: false },
  ] });
  const html = renderToStaticMarkup(<QueryClientProvider client={client}>
    <EbayCategorySelect id="category" value="" onChange={() => {}} />
  </QueryClientProvider>);
  expect(html).toContain("Type at least 3 characters to search eBay categories.");
  expect(html).not.toContain("US category");
  expect(html).not.toContain('aria-label="Choose a category"');
});
