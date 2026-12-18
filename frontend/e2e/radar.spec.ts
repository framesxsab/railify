import { expect, test } from "@playwright/test";

const OFFLINE_STYLE = {
  version: 8,
  sources: {},
  layers: [
    {
      id: "bg",
      type: "background",
      paint: { "background-color": "#101e2d" },
    },
  ],
};

test("Phase 3/4/5 live WebGL map, inspector, Trackside Radar, Chenab 3D Ride, and z14 overzoom", async ({
  page,
}) => {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const tile404s: string[] = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    pageErrors.push(String(err));
  });
  page.on("response", (resp) => {
    const url = resp.url();
    if (resp.status() === 404 && (url.includes("/api/tiles/") || url.includes("/api/terrain/"))) {
      tile404s.push(`${resp.status()} ${url}`);
    }
  });

  // Intercept only external basemap tiles/styles so local FastAPI & WebGL run deterministically offline
  await page.route("https://tiles.openfreemap.org/**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(OFFLINE_STYLE),
    });
  });

  await page.goto("/");

  // 1. WebGL MapLibre canvas + curved sections + active trains
  const canvas = page.locator("canvas.maplibregl-canvas");
  await expect(canvas).toBeVisible({ timeout: 20_000 });
  const box = await canvas.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.width).toBeGreaterThan(300);
  expect(box!.height).toBeGreaterThan(300);

  const mapRegion = page.locator(".rail-map");
  await expect(mapRegion).toHaveAttribute("data-map-ready", "true", { timeout: 20_000 });
  await expect
    .poll(async () => Number(await mapRegion.getAttribute("data-section-count")), {
      timeout: 15_000,
    })
    .toBeGreaterThan(0);
  await expect
    .poll(async () => Number(await mapRegion.getAttribute("data-train-count")), {
      timeout: 15_000,
    })
    .toBeGreaterThanOrEqual(5);

  // 2. Click active train chip 12004 -> Train Inspector shows historical prior + ripple risk
  await page.locator(".train-chip", { hasText: "12004" }).click();
  const inspector = page.locator(".inspector-card");
  await expect(inspector).toBeVisible();
  await expect(inspector).toContainText("historical_estimated");
  await expect(inspector).toContainText("train_section_hour");
  await expect(inspector).toContainText("Corridor Ripple Risk");

  // 3. Toggle Corridor Heatmap
  const heatmapBtn = page.getByRole("button", { name: /Corridor Heatmap:/ });
  await expect(heatmapBtn).toHaveAttribute("aria-pressed", "false");
  await heatmapBtn.click();
  await expect(heatmapBtn).toHaveAttribute("aria-pressed", "true");
  await expect(mapRegion).toHaveAttribute("data-heatmap-visible", "true");

  // 4. Time-Scrub slider (-60 min) and Live / Now reset
  const slider = page.locator(".scrub-slider-label input[type='range']");
  await slider.fill("-60");
  await slider.dispatchEvent("change");
  await expect(page.locator(".scrub-slider-label")).toContainText("-1h 00m");
  await page.getByRole("button", { name: "Live / Now" }).click();
  await expect(page.locator(".scrub-slider-label")).toContainText("(LIVE)");

  // 5. Open Trackside Radar, activate Drop Pin on Map, click map canvas
  await page.getByRole("button", { name: "Drop Pin on Map" }).click();
  const drawer = page.getByTestId("trackside-drawer");
  await expect(drawer).toBeVisible();

  const nearbyPromise = page.waitForResponse(
    (resp) => resp.url().includes("/api/trains/nearby") && resp.status() === 200,
  );
  await page.mouse.click(box!.x + box!.width * 0.5, box!.y + box!.height * 0.5);
  await nearbyPromise;
  await expect(mapRegion).toHaveAttribute("data-pin-active", "true");

  // 6. Select Fatehpur Trunk (CNB-FTP) preset -> renders Just Passed & Approaching with livery badges
  const presetNearbyPromise = page.waitForResponse(
    (resp) =>
      resp.url().includes("/api/trains/nearby") &&
      resp.url().includes("26.023507") &&
      resp.status() === 200,
  );
  await drawer.getByRole("button", { name: "Fatehpur Trunk (CNB–FTP)" }).click();
  await presetNearbyPromise;

  const justPassedCards = page.getByTestId("trackside-just-passed").locator(".nearby-card");
  const approachingCards = page.getByTestId("trackside-approaching").locator(".nearby-card");
  await expect(justPassedCards.first()).toBeVisible();
  await expect(approachingCards.first()).toBeVisible();
  expect(await justPassedCards.count()).toBeGreaterThanOrEqual(1);
  expect(await approachingCards.count()).toBeGreaterThanOrEqual(1);
  await expect(approachingCards.first().locator(".livery-badge")).toBeVisible();

  // 7. Tap "I Saw This Train" on train 12004 -> POST /api/sightings -> promoted to crowd spotted
  const card12004 = drawer.locator(".nearby-card", { hasText: "12004" });
  const sightingPromise = page.waitForResponse(
    (resp) => resp.url().includes("/api/sightings") && resp.request().method() === "POST",
  );
  await card12004.getByRole("button", { name: "I Saw This Train" }).click();
  const sightingResp = await sightingPromise;
  expect(sightingResp.status()).toBe(200);
  await expect(drawer.locator(".nearby-card", { hasText: "12004" }).locator(".sighting-feedback")).toBeVisible();
  await expect(drawer.locator(".nearby-card", { hasText: "12004" })).toContainText("crowd spotted");

  // 8. Phase 4 National Pulse HUD, quick-jump All India -> click Top Bottleneck -> Corridor Heatmap + Ripple
  const pulseStrip = page.getByTestId("national-pulse-strip");
  await expect(pulseStrip).toBeVisible();
  await expect(pulseStrip).toContainText("active");
  await expect(pulseStrip).toContainText("on-time");

  await pulseStrip.getByRole("button", { name: "All India" }).click();
  await pulseStrip.getByRole("button", { name: "Delhi–Prayagraj Trunk" }).click();
  const bottleneckChip = pulseStrip.locator(".bottleneck-chip").first();
  if ((await bottleneckChip.count()) > 0) {
    await bottleneckChip.click();
    await expect(mapRegion).toHaveAttribute("data-heatmap-visible", "true");
    await expect(page.locator(".ripple-card")).toBeVisible();
  }

  // Verify PMTiles range endpoint if built locally
  const pmtilesProbe = await page.request.get("/api/tiles/india-rail.pmtiles", {
    headers: { Range: "bytes=0-7" },
  });
  expect([200, 206]).toContain(pmtilesProbe.status());

  // 9. Phase 5 Chenab Bridge 3D Ride flow: launch 3D ride -> terrain/pitch -> telemetry updates -> drag releases follow -> z14 overzoom
  const elevationPromise = page.waitForResponse(
    (resp) =>
      resp.url().includes("/api/trains/26401/runs/2026-07-02/elevation") &&
      resp.status() === 200,
  );
  await page.getByTestId("launch-chenab-3d-btn").click();
  await elevationPromise;

  await expect(mapRegion).toHaveAttribute("data-terrain-active", "true");
  await expect(mapRegion).toHaveAttribute("data-follow-active", "true");
  await expect
    .poll(async () => Number(await mapRegion.getAttribute("data-pitch")), { timeout: 10_000 })
    .toBeGreaterThanOrEqual(50);

  const telemetryStrip = page.getByTestId("elevation-telemetry-strip");
  await expect(telemetryStrip).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("elevation-profile-svg")).toBeVisible();
  const liveDot = page.getByTestId("elevation-live-dot");
  await expect(liveDot).toBeVisible();

  // Verify telemetry & SVG live dot update during playback
  const initialDotX = await liveDot.getAttribute("cx");
  await expect
    .poll(
      async () => {
        const curX = await liveDot.getAttribute("cx");
        return curX !== null && curX !== initialDotX;
      },
      { timeout: 10_000 },
    )
    .toBe(true);

  // Manual drag on map canvas releases follow cleanly and reveals Re-lock Follow chip
  const freshBox = await canvas.boundingBox();
  expect(freshBox).not.toBeNull();
  await page.mouse.move(freshBox!.x + freshBox!.width * 0.5, freshBox!.y + freshBox!.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(
    freshBox!.x + freshBox!.width * 0.5 + 80,
    freshBox!.y + freshBox!.height * 0.5 + 40,
    { steps: 6 },
  );
  await page.mouse.up();

  await expect(mapRegion).toHaveAttribute("data-follow-paused", "true", { timeout: 5_000 });
  const relockChip = page.getByTestId("relock-follow-chip");
  await expect(relockChip).toBeVisible();
  await relockChip.click();
  await expect(mapRegion).toHaveAttribute("data-follow-active", "true");

  // Trigger z14 overzoom via wheel zoom and verify 0 404 tile fetches
  await page.mouse.move(freshBox!.x + freshBox!.width * 0.5, freshBox!.y + freshBox!.height * 0.5);
  await page.mouse.wheel(0, -400);
  await page.waitForTimeout(400);

  expect(tile404s).toEqual([]);
  expect(consoleErrors).toEqual([]);
  expect(pageErrors).toEqual([]);
});
