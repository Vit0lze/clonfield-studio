const {test} = require("@playwright/test");
const {open, expect, settle} = require("./helpers.cjs");

test("Força da foto inicial acompanha a seleção do LTX", async ({page}) => {
  const problems = await open(page, "#/apps/animate");
  await settle(page);
  await page.getByText("Ajustes avançados", {exact:true}).first().click();
  const control = page.locator(".field").filter({hasText:"Força da foto inicial"});
  await expect(control).toHaveCount(1);
  await expect(control).toBeHidden();
  const model = page.getByRole("button", {name:"Modelo", exact:true});
  await model.evaluate(el => el.scrollIntoView({block:"center",behavior:"instant"}));
  await page.waitForFunction(() => document.getAnimations().every(a => a.effect?.getTiming().iterations === Infinity || a.playState !== "running"));
  await model.click();
  await page.locator(".dd-opt", {hasText:"LTX-Video 2B"}).first().click();
  await expect(control).toBeVisible();
  await expect(control.locator('input[type="range"]')).toHaveValue("1");
  await model.evaluate(el => el.scrollIntoView({block:"center",behavior:"instant"}));
  await page.waitForFunction(() => document.getAnimations().every(a => a.effect?.getTiming().iterations === Infinity || a.playState !== "running"));
  await model.click();
  await page.locator(".dd-opt", {hasText:"5B · Q6_K"}).first().click();
  await expect(control).toBeHidden();
  expect(problems).toEqual([]);
});
