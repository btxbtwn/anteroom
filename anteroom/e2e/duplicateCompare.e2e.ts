import { deflateSync } from "node:zlib";
import { expect, test } from "./fixtures";

function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) {
      crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
    }
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function pngChunk(type: string, data: Uint8Array): Buffer {
  const typeBytes = Buffer.from(type, "ascii");
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const body = Buffer.concat([typeBytes, Buffer.from(data)]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body), 0);
  return Buffer.concat([len, body, crc]);
}

function makeSwatchPng(r: number, g: number, b: number, accent: [number, number, number]): Buffer {
  const size = 96;
  const raw = Buffer.alloc((size * 3 + 1) * size);
  for (let y = 0; y < size; y++) {
    const rowStart = y * (size * 3 + 1);
    raw[rowStart] = 0;
    for (let x = 0; x < size; x++) {
      const inCenter = x >= 22 && x < 74 && y >= 22 && y < 74;
      const offset = rowStart + 1 + x * 3;
      raw[offset] = inCenter ? accent[0] : r;
      raw[offset + 1] = inCenter ? accent[1] : g;
      raw[offset + 2] = inCenter ? accent[2] : b;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // RGB
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  return Buffer.concat([
    signature,
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", deflateSync(raw)),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

test("Review duplicates opens a side-by-side comparison popup instead of navigating to Listings settings", async ({
  page,
  request,
  createConversation,
}, info) => {
  const sku = `DUP-${info.project.name.toUpperCase()}-42`;
  const titleA = `Vintage Carhartt Jacket (${info.project.name} A)`;
  const titleB = `Carhartt Detroit Jacket (${info.project.name} B)`;

  const resA = await createConversation({ title: titleA, notes: JSON.stringify({ sku }) });
  expect(resA.ok()).toBe(true);
  const convA = await resA.json();

  const resB = await createConversation({ title: titleB, notes: JSON.stringify({ sku }) });
  expect(resB.ok()).toBe(true);
  const convB = await resB.json();

  // Save listing fields on both items so side-by-side details are populated.
  const saveA = await request.put(`/api/conversations/${convA.id}/listing`, {
    data: {
      expected_revision_id: "",
      listing: {
        title: titleA,
        brand: "Carhartt",
        size: "L",
        condition: "Good",
        color: "Brown",
        sku,
        price: 95,
        description: "Heavyweight duck canvas jacket with blanket lining.",
      },
    },
  });
  expect(saveA.ok(), await saveA.text()).toBe(true);

  const saveB = await request.put(`/api/conversations/${convB.id}/listing`, {
    data: {
      expected_revision_id: "",
      listing: {
        title: titleB,
        brand: "Carhartt",
        size: "XL",
        condition: "Very Good",
        color: "Tan",
        sku,
        price: 110,
        description: "Classic Detroit workwear jacket with soft faded sleeves.",
      },
    },
  });
  expect(saveB.ok(), await saveB.text()).toBe(true);

  // Upload two photos to A and one photo to B so both sides have visual photos and A has a strip.
  const photo1 = makeSwatchPng(168, 128, 92, [104, 72, 46]);
  const photo2 = makeSwatchPng(212, 198, 178, [72, 60, 48]);
  const photo3 = makeSwatchPng(186, 152, 114, [120, 90, 58]);
  const upA = await request.post(`/api/conversations/${convA.id}/photos`, {
    multipart: { files: { name: "front-a.png", mimeType: "image/png", buffer: photo1 } },
  });
  expect(upA.ok()).toBe(true);
  const upA2 = await request.post(`/api/conversations/${convA.id}/photos`, {
    multipart: { files: { name: "tag-a.png", mimeType: "image/png", buffer: photo2 } },
  });
  expect(upA2.ok()).toBe(true);
  const upB = await request.post(`/api/conversations/${convB.id}/photos`, {
    multipart: { files: { name: "front-b.png", mimeType: "image/png", buffer: photo3 } },
  });
  expect(upB.ok()).toBe(true);

  await page.goto("/");
  await expect(page.getByRole("heading", { name: /Needs attention/ })).toBeVisible({ timeout: 10_000 });

  // Locate the specific duplicate alert row for our created pair.
  const dupRow = page.locator("li").filter({ hasText: titleA }).filter({ hasText: titleB });
  await expect(dupRow).toBeVisible({ timeout: 10_000 });

  await dupRow.getByRole("button", { name: "Review duplicates" }).click();

  // Confirm we stayed on Today and opened the side-by-side comparison popup.
  const dialog = page.getByRole("dialog", { name: "Compare possible duplicates" });
  await expect(dialog).toBeVisible({ timeout: 10_000 });
  await expect(dialog.getByText("Same SKU")).toBeVisible();

  const colA = dialog.locator("section").filter({ hasText: titleA });
  const colB = dialog.locator("section").filter({ hasText: titleB });
  await expect(colA).toBeVisible();
  await expect(colB).toBeVisible();
  await expect(colA.getByText("$95")).toBeVisible();
  await expect(colB.getByText("$110")).toBeVisible();
  await expect(colA.getByText("1 / 2")).toBeVisible();

  // Verify the two listing columns sit side-by-side horizontally on both desktop and phone.
  const boxA = await colA.boundingBox();
  const boxB = await colB.boundingBox();
  expect(boxA).not.toBeNull();
  expect(boxB).not.toBeNull();
  expect(Math.abs(boxA!.y - boxB!.y)).toBeLessThan(8);
  const [leftBox, rightBox] = boxA!.x < boxB!.x ? [boxA!, boxB!] : [boxB!, boxA!];
  expect(leftBox.x + leftBox.width).toBeLessThanOrEqual(rightBox.x + 1);

  await page.screenshot({ path: info.outputPath(`duplicate-compare-${info.project.name}.png`) });

  // Switch photos on listing A independently.
  await dialog.getByRole("button", { name: `Next photo for ${titleA}` }).click();
  await expect(colA.getByText("2 / 2")).toBeVisible();

  // Mark as Not duplicates from inside the popup and confirm the alert resolves.
  await dialog.getByRole("button", { name: "Not duplicates" }).click();
  await expect(dialog).toBeHidden({ timeout: 5_000 });
  await expect(page.getByRole("heading", { name: /Needs attention/ })).toBeVisible();
  await expect(dupRow).toHaveCount(0);
});
