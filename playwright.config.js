const { defineConfig } = require("@playwright/test");
const fs = require("node:fs");
const path = require("node:path");

const root = __dirname;
const venvPython = path.join(root, ".venv", "Scripts", "python.exe");
const python = process.env.PYTHON || (fs.existsSync(venvPython) ? venvPython : "python");

module.exports = defineConfig({
  testDir: "./tests/e2e",
  testMatch: "**/*.spec.js",
  fullyParallel: false,
  workers: 1,
  timeout: 60000,
  expect: { timeout: 10000 },
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:5180",
    browserName: "chromium",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: {
    command: `"${python}" tests/e2e_server.py`,
    url: "http://127.0.0.1:5180/api/health",
    reuseExistingServer: false,
    timeout: 120000,
    env: {
      PRESENCE_E2E_PASSWORD: "E2eTestPass!123",
    },
  },
});
