const { test, expect } = require("@playwright/test");
const { execFileSync } = require("node:child_process");
const { mkdirSync } = require("node:fs");
const { dirname } = require("node:path");
const { open, noErrorCard } = require("./helpers.cjs");

for (const width of [1366,375]) test(`Retocar máscara, revisar e reutilizar a correção · ${width}px`, async ({page}, info) => {
  const video = info.outputPath("clip.mp4"), mask = info.outputPath("mask.mp4");
  mkdirSync(dirname(video), {recursive:true});
  for (const [dest, src] of [[video,"testsrc2=s=320x180:r=8:d=1"], [mask,"color=black:s=320x180:r=8:d=1"]]) {
    execFileSync("ffmpeg",["-v","error","-f","lavfi","-i",src, "-c:v","libx264","-threads","1",dest]);
  }
  const errors = await open(page,"#/apps/matte-edit",[width,820]);
  await noErrorCard(page);
  for (const [name,path] of [["video",video],["mask",mask]]) {
    await page.locator(`input[data-upload-field="${name}"]`).setInputFiles(path);
  }
  const ready = page.getByText(/Verde indica/);
  await expect(ready).toBeVisible({timeout:12000});
  const generate = page.getByRole("button",{name:"Gerar",exact:true});
  await expect(generate).toBeDisabled();
  await page.getByRole("button",{name:"Q3 · Máscara vazia"}).click();
  await expect(ready).toBeVisible();
  await expect(page.getByText("Quadro 3 / 8")).toBeVisible();
  await page.getByLabel("Duração do traço em quadros").fill("3");
  const canvas = page.locator(".matte-editor canvas");
  await canvas.evaluate(el=>el.scrollIntoView({block:"center"}));
  const box = await canvas.boundingBox();
  await page.mouse.move(box.x+.4*box.width,box.y+.5*box.height);
  await page.mouse.down();
  await page.mouse.move(box.x+.6*box.width,box.y+.5*box.height,{steps:6});
  await page.mouse.up();
  await expect(generate).toBeEnabled();
  await page.getByRole("button",{name:"Desfazer",exact:true}).click();
  await expect(generate).toBeDisabled();
  await page.getByRole("button",{name:"Refazer",exact:true}).click();
  const submission = page.waitForResponse(r=>r.url().endsWith("/jobs") && r.request().method()==="POST");
  await generate.click();
  const response = await submission;
  expect(response.status()).toBe(202);
  const [stroke] = response.request().postDataJSON().params.strokes;
  expect([stroke.start, stroke.end]).toEqual([2,4]);
  await expect(page.locator(".matte-summary")).toContainText("5 de 8", {timeout:12000});
  await page.getByRole("link",{name:"Reabrir traços"}).click();
  await expect(page).toHaveURL(/matte-edit\/edit\//);
  await page.reload();
  await expect(ready).toBeVisible({timeout:12000});
  await expect(page.getByText("Quadro 3 / 8")).toBeVisible();
  await expect(generate).toBeEnabled();
  await page.getByRole("button",{name:"Desfazer",exact:true}).click();
  await expect(generate).toBeDisabled();
  await page.getByRole("button",{name:"Usar como nova máscara",exact:true}).click();
  await expect(page).toHaveURL(/matte-edit\/from\//);
  await expect(ready).toBeVisible({timeout:12000});
  await expect(page.getByRole("button",{name:/Q3 ·/})).toHaveCount(0);
  await expect(generate).toBeDisabled();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
  expect(errors).toEqual([]);
});
