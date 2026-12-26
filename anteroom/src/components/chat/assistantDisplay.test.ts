import { expect, it } from "vitest";
import { assistantDisplayText } from "./assistantDisplay";

it.each([
  "Run this\n```sh\necho ok\n```",
  "Read\n[more](https://example.org)\nNext",
  "[Note] Keep this",
  "Try\n```\n[ -f file ]\n```",
])("preserves Markdown in %s", (text) => expect(assistantDisplayText(text)).toBe(text));

it("hides streaming and complete JSON alongside prose", () => {
  expect(assistantDisplayText('Saved\n[{"op":')).toBe("Saved");
  expect(assistantDisplayText('Saved\n```json\n{"title":"coat"}\n```')).toBe("Saved");
  expect(assistantDisplayText('{"message":"Done"}')).toBe("Done");
});
