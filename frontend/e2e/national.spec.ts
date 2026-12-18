import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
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

const NATIONAL_PORT = 8012;
const NATIONAL_URL = `http://127.0.0.1:${NATIONAL_PORT}`;
const REPO_ROOT = path.resolve(process.cwd(), "..");
const NATIONAL_DB_PATH = path.join(REPO_ROOT, "data", "local", "railify-national.db");

let serverProc: ChildProcess | null = null;

async function waitForReadyz(url: string, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(`${url}/readyz`);
      if (resp.status === 200) {
        return;
      }
    } catch {
      // Server still booting
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`National runtime server at ${url} did not become ready within ${timeoutMs}ms`);
}

test.describe("Phase 5 National SQLite Runtime E2E", () => {
  test.skip(!fs.existsSync(NATIONAL_DB_PATH), "data/local/railify-national.db not built locally");

  test.beforeAll(async () => {
    serverProc = spawn(
      "uv",
      ["run", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(NATIONAL_PORT)],
      {
        cwd: REPO_ROOT,
        env: {
          ...process.env,
          RAILIFY_RUNTIME_BACKEND: "national_sqlite",
        },
        stdio: "ignore",
      },
    );
    await waitForReadyz(NATIONAL_URL, 30_000);
  });

  test.afterAll(async () => {
    if (serverProc && !serverProc.killed) {
      if (process.platform === "win32" && serverProc.pid) {
        spawn("taskkill", ["/pid", String(serverProc.pid), "/T", "/F"], { stdio: "ignore" });
      } else {
        serverProc.kill("SIGTERM");
      }
      serverProc = null;
    }
  });

  test("National SQLite /readyz, z4 Pulse, Top Bottleneck, data_provenance filter, and Trackside Radar", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    const tile404s: string[] = [];

    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(String(err)));
    page.on("response", (resp) => {
      const url = resp.url();
      if (resp.status() === 404 && (url.includes("/api/tiles/") || url.includes("/api/terrain/"))) {
        tile404s.push(`${resp.status()} ${url}`);
      }
    });

    await page.route("https://tiles.openfreemap.org/**", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(OFFLINE_STYLE),
      });
    });

    // Verify /readyz returns 200 with national_sqlite real_timetable metadata
    const readyResp = await page.request.get(`${NATIONAL_URL}/readyz`);
    expect(readyResp.status()).toBe(200);
    const readyBody = (await readyResp.json()) as {
      status: string;
      backend_mode: string;
      station_count: number;
      data_provenance: string;
    };
    expect(readyBody.status).toBe("ready");
    expect(readyBody.backend_mode).toBe("national_sqlite");
    expect(readyBody.station_count).toBeGreaterThan(8000);
    expect(readyBody.data_provenance).toBe("real_timetable");

    await page.goto(NATIONAL_URL);
    const mapRegion = page.locator(".rail-map");
    await expect(mapRegion).toHaveAttribute("data-map-ready", "true", { timeout: 20_000 });

    // z4 National Pulse + real_timetable provenance badge
    const pulseStrip = page.getByTestId("national-pulse-strip");
    await expect(pulseStrip.locator(".pulse-provenance")).toContainText("real timetable", {
      timeout: 15_000,
    });
    await expect(pulseStrip).toContainText(/\d{4}\s*active/, { timeout: 15_000 });

    // Toggle data_provenance -> Real Schedules Only and verify real_timetable remains clean
    const provBtn = page.getByTestId("provenance-filter-toggle");
    const realPulsePromise = page.waitForResponse(
      (resp) =>
        resp.url().includes("/api/radar/pulse") &&
        resp.url().includes("data_provenance=real_timetable") &&
        resp.status() === 200,
    );
    await provBtn.click();
    await realPulsePromise;
    await expect(provBtn).toHaveAttribute("aria-pressed", "true");
    await expect(pulseStrip.locator(".pulse-provenance")).toContainText("real timetable");

    // Toggle back to All Schedules and click Top Bottleneck fly-to
    const allPulsePromise = page.waitForResponse(
      (resp) =>
        resp.url().includes("/api/radar/pulse") &&
        resp.url().includes("data_provenance=all") &&
        resp.status() === 200,
    );
    await provBtn.click();
    await allPulsePromise;
    await expect(pulseStrip).toContainText(/\d{4}\s*active/, { timeout: 10_000 });

    const bottleneckChip = pulseStrip.locator(".bottleneck-chip").first();
    await expect(bottleneckChip).toBeVisible();
    await bottleneckChip.click();
    await expect(mapRegion).toHaveAttribute("data-heatmap-visible", "true");

    // Trackside Radar preset at Kanpur/Fatehpur trunk
    await page.getByRole("button", { name: "Trackside Radar" }).click();
    const drawer = page.getByTestId("trackside-drawer");
    await expect(drawer).toBeVisible();
    const nearbyPromise = page.waitForResponse(
      (resp) => resp.url().includes("/api/trains/nearby") && resp.status() === 200,
    );
    await drawer.getByRole("button", { name: "Fatehpur Trunk (CNB–FTP)" }).click();
    await nearbyPromise;
    await expect(mapRegion).toHaveAttribute("data-pin-active", "true");

    expect(tile404s).toEqual([]);
    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });
});
