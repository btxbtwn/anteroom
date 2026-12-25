import { describe, expect, it } from "vitest";
import { queueFavoriteWrite } from "./favorites";

describe("favorites", () => {
  it("sends an item's star writes in order so the last choice is saved", async () => {
    const saved: boolean[] = [];
    let finishStar!: () => void;
    const star = queueFavoriteWrite("coat", () => new Promise<void>((resolve) => {
      finishStar = () => { saved.push(true); resolve(); };
    }));
    const unstar = queueFavoriteWrite("coat", async () => { saved.push(false); });
    const other = queueFavoriteWrite("jeans", async () => { saved.push(true); });
    await expect(other).resolves.toBe(true);
    expect(saved).toEqual([true]);
    finishStar();
    await expect(star).resolves.toBe(false);
    await expect(unstar).resolves.toBe(true);
    expect(saved).toEqual([true, true, false]);
  });

  it("reports only the latest write's failure", async () => {
    const older = queueFavoriteWrite("bag", () => Promise.reject(new Error("offline")));
    const newer = queueFavoriteWrite("bag", () => Promise.reject(new Error("still offline")));
    await expect(older).resolves.toBe(false);
    await expect(newer).rejects.toThrow("still offline");
    await expect(queueFavoriteWrite("bag", async () => {})).resolves.toBe(true);
  });
});
