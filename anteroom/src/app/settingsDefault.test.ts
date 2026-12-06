import source from "./App.tsx?raw";
import { expect, it } from "vitest";

it("opens Settings at General unless a hosted Settings link names a supported section", () => {
  expect(source).toContain("linkedSettingsSection ?? DEFAULT_SETTINGS_SECTION");
  expect(source).toContain("setSettingsSection(DEFAULT_SETTINGS_SECTION)");
  expect(source).not.toContain('runtime.hosted ? "providers" : DEFAULT_SETTINGS_SECTION');
});
