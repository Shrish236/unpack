import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

process.env.TZ = "UTC";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    environmentOptions: { jsdom: { url: "http://localhost:8000/" } },
    include: ["tests/**/*.test.{ts,tsx}"],
    setupFiles: "tests/setup.ts",
    restoreMocks: true,
    // Raise these when more is covered. Lowering them means that something is no longer tested.
    coverage: { include: ["src/**"], exclude: ["src/main.tsx"], reporter: ["text"], thresholds: { statements: 90, lines: 90, branches: 85, functions: 90 } },
  },
});
