import { createListing, expect, test as base } from "./fixtures";

export const test = base.extend<{ draftWithPhoto: (title: string) => Promise<string> }>({
  draftWithPhoto: async ({ request }, provide) => {
    const ids: string[] = [];
    await provide(async title => {
      const id = await createListing(request, title);
      ids.push(id);
      return id;
    });
    for (const id of ids) {
      const response = await request.delete(`/api/conversations/${id}`);
      expect(response.ok(), "Remove this test's draft").toBe(true);
    }
  },
});
