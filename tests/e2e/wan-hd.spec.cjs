const {test} = require("@playwright/test");
const {open, expect, settle} = require("./helpers.cjs");

test("Atalhos HD da foto configuram o A14B e avisam ao trocar de modelo", async ({page}) => {
  const problems = await open(page, "#/apps/animate");
  await settle(page);
  const model = page.getByRole("button", {name:"Modelo", exact:true});
  const choose = async label => {
    await model.evaluate(el => el.scrollIntoView({block:"center",behavior:"instant"}));
    await page.waitForFunction(() => document.getAnimations().every(a => a.effect?.getTiming().iterations === Infinity || a.playState !== "running"));
    await model.click();
    await page.locator(".dd-opt", {hasText:label}).first().click();
  };
  await choose("Q4_K_S");
  const hd = page.getByRole("button", {name:"16:9 · 1280 × 720"});
  await hd.click();
  await expect(page.getByText(/1280 × 720 px\. Os atalhos/)).toBeVisible();
  await page.getByText("Ajustes avançados", {exact:true}).first().click();
  const value = label => page.locator(".field").filter({hasText:label}).locator("input").first();
  await expect(value("Largura (Personalizado)")).toHaveValue("1280");
  await expect(value("Altura (Personalizado)")).toHaveValue("720");
  await expect(value("Quadros por segundo")).toHaveValue("16");
  await expect(value("Duração (s)")).toHaveValue("2");
  await expect(page.locator("label.switch").filter({hasText:"LightX2V"}).locator("input")).toBeChecked();
  await page.getByRole("button", {name:"26:15 · 1248 × 720"}).click();
  await expect(value("Largura (Personalizado)")).toHaveValue("1248");
  await choose("5B · Q6_K");
  await expect(hd).toBeHidden();
  await expect(page.locator("label.switch").filter({hasText:"LightX2V"}).locator("input")).not.toBeChecked();
  await expect(page.getByText(/Este modelo exige múltiplos/)).toBeVisible();
  expect(problems).toEqual([]);
});
