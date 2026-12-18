import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { chromium } from "@playwright/test";

const FRONTEND_DIR = process.cwd();
const REPO_ROOT = path.resolve(FRONTEND_DIR, "..");
const OUTPUT_DIR = path.join(REPO_ROOT, "artifacts", "rc1-screenshots");
const NATIONAL_DB_PATH = path.join(REPO_ROOT, "data", "local", "railify-national.db");
const PORT = Number(process.env.RAILIFY_SCREENSHOT_PORT || 8013);
const BASE_URL = `http://127.0.0.1:${PORT}`;
const BACKEND_MODE =
  process.env.RAILIFY_RUNTIME_BACKEND ||
  (fs.existsSync(NATIONAL_DB_PATH) ? "national_sqlite" : "dual_corridor");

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

const VIEWPORTS = [
  { name: "desktop", width: 1440, height: 900 },
  { name: "mobile", width: 390, height: 844 },
];

async function waitForReadyz(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(`${url}/readyz`);
      if (resp.status === 200) {
        return await resp.json();
      }
    } catch {
      // Server still starting
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`Railify server at ${url} did not become ready within ${timeoutMs}ms`);
}

function stopProcessTree(proc) {
  if (!proc || proc.killed) return;
  if (process.platform === "win32" && proc.pid) {
    spawn("taskkill", ["/pid", String(proc.pid), "/T", "/F"], {
      stdio: "ignore",
      detached: true,
    }).unref();
  } else {
    proc.kill("SIGTERM");
  }
}

async function waitUntil(fn, desc, timeoutMs = 20_000) {
  const deadline = Date.now() + timeoutMs;
  let lastErr = null;
  while (Date.now() < deadline) {
    try {
      if (await fn()) return;
    } catch (err) {
      lastErr = err;
    }
    await new Promise((r) => setTimeout(r, 120));
  }
  throw new Error(`Timed out waiting for: ${desc}${lastErr ? ` (${lastErr})` : ""}`);
}

async function waitForAttr(locator, attr, expected, timeoutMs = 20_000) {
  await waitUntil(
    async () => (await locator.getAttribute(attr)) === expected,
    `${attr}="${expected}"`,
    timeoutMs,
  );
}

async function checkLayoutGeometry(page, label) {
  return page.evaluate((viewLabel) => {
    const docOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
    const mapEl = document.querySelector(".rail-map");
    const mapRect = mapEl ? mapEl.getBoundingClientRect() : null;
    const pulseEl = document.querySelector(".national-pulse-strip");
    const pulseRect = pulseEl ? pulseEl.getBoundingClientRect() : null;
    const headEl = document.querySelector(".map-panel-head");
    const headRect = headEl ? headEl.getBoundingClientRect() : null;
    const relockEl = document.querySelector(".relock-follow-chip");
    const relockRect = relockEl ? relockEl.getBoundingClientRect() : null;
    const loadingEl = document.querySelector(".map-loading");
    const loadingRect = loadingEl ? loadingEl.getBoundingClientRect() : null;

    const overlaps = [];
    if (pulseRect && mapRect && pulseRect.bottom > mapRect.top + 1) {
      overlaps.push(
        `pulseStrip bottom (${pulseRect.bottom.toFixed(1)}) > map top (${mapRect.top.toFixed(1)})`,
      );
    }
    if (headRect && pulseRect && headRect.bottom > pulseRect.top + 1) {
      overlaps.push(
        `mapHead bottom (${headRect.bottom.toFixed(1)}) > pulseStrip top (${pulseRect.top.toFixed(1)})`,
      );
    }
    if (relockRect && pulseRect && relockRect.top < pulseRect.bottom - 1) {
      overlaps.push(
        `relockChip top (${relockRect.top.toFixed(1)}) overlaps pulseStrip bottom (${pulseRect.bottom.toFixed(1)})`,
      );
    }
    if (loadingRect && pulseRect && loadingRect.top < pulseRect.bottom - 1) {
      overlaps.push(
        `mapLoading top (${loadingRect.top.toFixed(1)}) overlaps pulseStrip bottom (${pulseRect.bottom.toFixed(1)})`,
      );
    }
    return {
      viewLabel,
      viewport: { width: window.innerWidth, height: window.innerHeight },
      horizontalOverflowPx: docOverflow,
      mapWidth: mapRect ? Math.round(mapRect.width) : 0,
      mapHeight: mapRect ? Math.round(mapRect.height) : 0,
      overlaps,
    };
  }, label);
}

async function captureViewport(browser, vp, backendMode) {
  const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height } });
  const page = await context.newPage();
  const consoleErrors = [];
  const pageErrors = [];
  const layoutReports = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(String(err)));

  if (process.env.RAILIFY_LIVE_BASEMAP !== "1") {
    await page.route("https://tiles.openfreemap.org/**", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(OFFLINE_STYLE),
      });
    });
  }

  await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
  const mapRegion = page.locator(".rail-map");
  await waitForAttr(mapRegion, "data-map-ready", "true", 25_000);

  // Wait for initial metadata, pulse, and active trains to load before View 1
  const pulseStrip = page.getByTestId("national-pulse-strip");
  await pulseStrip.waitFor({ state: "visible", timeout: 15_000 });
  await waitUntil(async () => {
    const cov = await page.locator(".coverage-status").textContent();
    const pulse = await pulseStrip.textContent();
    const trainCount = Number(await mapRegion.getAttribute("data-train-count"));
    return Boolean(cov && !cov.includes("loading") && pulse && !pulse.includes("— on-time") && trainCount > 0);
  }, "initial graph & radar data load");

  // 1. National India z4-z5 view with National Pulse HUD + Corridor Heatmap active
  await pulseStrip.getByRole("button", { name: "All India" }).click();
  await waitUntil(async () => {
    const z = Number(await mapRegion.getAttribute("data-zoom"));
    return Number.isFinite(z) && z <= 5.2;
  }, "All India z4-z5 zoom");
  const heatmapBtn = page.getByRole("button", { name: /Corridor Heatmap:/ });
  if ((await heatmapBtn.getAttribute("aria-pressed")) !== "true") {
    await heatmapBtn.click();
  }
  await waitForAttr(mapRegion, "data-heatmap-visible", "true", 10_000);
  await page.waitForTimeout(900);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(200);
  layoutReports.push(await checkLayoutGeometry(page, `${vp.name}-01-national`));
  await page.screenshot({
    path: path.join(OUTPUT_DIR, `01-national-pulse-heatmap-${vp.name}.png`),
    fullPage: false,
  });

  // 2. Zoomed z10 trunk corridor (NDLS-CNB-PRYJ) showing moving livery markers + uncertainty halos
  if ((await heatmapBtn.getAttribute("aria-pressed")) === "true") {
    await heatmapBtn.click();
  }
  await pulseStrip.getByRole("button", { name: "Delhi–Prayagraj Trunk" }).click();
  await waitUntil(async () => {
    const z = Number(await mapRegion.getAttribute("data-zoom"));
    return Number.isFinite(z) && z >= 6.8;
  }, "Delhi-Prayagraj Trunk flyTo");
  const canvas = page.locator("canvas.maplibregl-canvas");
  const box = await canvas.boundingBox();
  if (box) {
    await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5);
    for (let i = 0; i < 10; i += 1) {
      const z = Number(await mapRegion.getAttribute("data-zoom"));
      if (z >= 9.9) break;
      await page.mouse.wheel(0, -350);
      await page.waitForTimeout(160);
    }
  }
  await waitUntil(async () => {
    const z = Number(await mapRegion.getAttribute("data-zoom"));
    return Number.isFinite(z) && z >= 9.5;
  }, "trunk corridor z10 zoom");
  await page.waitForTimeout(900);
  await page.evaluate(() => window.scrollTo(0, 0));
  layoutReports.push(await checkLayoutGeometry(page, `${vp.name}-02-trunk-z10`));
  await page.screenshot({
    path: path.join(OUTPUT_DIR, `02-trunk-z10-livery-halos-${vp.name}.png`),
    fullPage: false,
  });

  // 3. Trackside Radar drawer open with Just Passed + Approaching Next results
  await page.getByRole("button", { name: "Trackside Radar" }).click();
  const drawer = page.getByTestId("trackside-drawer");
  await drawer.waitFor({ state: "visible", timeout: 10_000 });
  const presetLabel =
    backendMode === "national_sqlite" ? "Kanpur Central (CNB)" : "Fatehpur Trunk (CNB–FTP)";
  const nearbyWait = page.waitForResponse(
    (resp) => resp.url().includes("/api/trains/nearby") && resp.status() === 200,
  );
  await drawer.getByRole("button", { name: presetLabel }).click();
  await nearbyWait;
  await page.getByTestId("trackside-just-passed").waitFor({ state: "visible", timeout: 10_000 });
  await page.getByTestId("trackside-approaching").waitFor({ state: "visible", timeout: 10_000 });
  await page.waitForTimeout(700);
  if (vp.width < 900) {
    await drawer.scrollIntoViewIfNeeded();
  } else {
    await page.locator("#explorer").scrollIntoViewIfNeeded();
  }
  await page.waitForTimeout(200);
  layoutReports.push(await checkLayoutGeometry(page, `${vp.name}-03-trackside`));
  await page.screenshot({
    path: path.join(OUTPUT_DIR, `03-trackside-radar-${vp.name}.png`),
    fullPage: false,
  });

  // 4. Chenab Bridge 3D Ride (pitch: 62, DEM terrain, elevated 3D viaduct, Elevation/Grade HUD)
  await page.evaluate(() => window.scrollTo(0, 0));
  const elevWait = page.waitForResponse(
    (resp) => resp.url().includes("/elevation") && resp.status() === 200,
  );
  await page.getByTestId("launch-chenab-3d-btn").click();
  await elevWait;
  await waitForAttr(mapRegion, "data-terrain-active", "true", 15_000);
  await waitForAttr(mapRegion, "data-follow-active", "true", 15_000);
  const telemetryStrip = page.getByTestId("elevation-telemetry-strip");
  await telemetryStrip.waitFor({ state: "visible", timeout: 15_000 });
  await waitUntil(async () => {
    const pitch = Number(await mapRegion.getAttribute("data-pitch"));
    const txt = (await telemetryStrip.textContent()) || "";
    return pitch >= 55 && txt.includes("Chenab Rail Bridge");
  }, "Chenab Bridge 3D crossing telemetry");
  await page.waitForTimeout(80);
  if (vp.width < 900) {
    await page.locator("#explorer").scrollIntoViewIfNeeded();
  } else {
    await page.locator("#explorer").scrollIntoViewIfNeeded();
  }
  await page.waitForTimeout(200);
  layoutReports.push(await checkLayoutGeometry(page, `${vp.name}-04-chenab-3d`));
  await page.screenshot({
    path: path.join(OUTPUT_DIR, `04-chenab-3d-ride-${vp.name}.png`),
    fullPage: false,
  });

  if (vp.width < 900) {
    await telemetryStrip.scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    await page.screenshot({
      path: path.join(OUTPUT_DIR, `04b-chenab-3d-hud-${vp.name}.png`),
      fullPage: false,
    });
  }

  // Test Re-lock chip placement after drag release
  await canvas.scrollIntoViewIfNeeded();
  await page.waitForTimeout(100);
  const box3d = await canvas.boundingBox();
  if (box3d) {
    await page.mouse.move(box3d.x + box3d.width * 0.5, box3d.y + box3d.height * 0.5);
    await page.mouse.down();
    await page.mouse.move(box3d.x + box3d.width * 0.5 + 60, box3d.y + box3d.height * 0.5 + 30, {
      steps: 5,
    });
    await page.mouse.up();
    await page.getByTestId("relock-follow-chip").waitFor({ state: "visible", timeout: 5_000 });
    layoutReports.push(await checkLayoutGeometry(page, `${vp.name}-04c-relock-chip`));
  }

  await context.close();
  return { viewport: vp.name, consoleErrors, pageErrors, layoutReports };
}

async function main() {
  fs.mkdirSync(OUTPUT_DIR, { recursive: true });
  const serverProc = spawn(
    "uv",
    ["run", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(PORT)],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, RAILIFY_RUNTIME_BACKEND: BACKEND_MODE },
      stdio: "ignore",
    },
  );

  let browser;
  try {
    const ready = await waitForReadyz(BASE_URL, 30_000);
    browser = await chromium.launch({
      headless: true,
      args: [
        "--use-gl=angle",
        "--use-angle=swiftshader",
        "--enable-webgl",
        "--enable-unsafe-swiftshader",
        "--ignore-gpu-blocklist",
      ],
    });

    const results = [];
    for (const vp of VIEWPORTS) {
      results.push(await captureViewport(browser, vp, ready.backend_mode));
    }

    console.log(
      JSON.stringify(
        {
          backend_mode: ready.backend_mode,
          station_count: ready.station_count,
          section_count: ready.section_count,
          active_trains: ready.active_trains,
          output_dir: path.relative(REPO_ROOT, OUTPUT_DIR),
          results,
        },
        null,
        2,
      ),
    );
  } finally {
    if (browser) await browser.close();
    stopProcessTree(serverProc);
  }
  process.exit(0);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
