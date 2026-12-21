import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "WORK_MANAGER_");
  return {
    base: "/app/",
    plugins: [react()],
    build: {
      license: { fileName: "THIRD-PARTY-NOTICES.txt" },
      // Separate the large third-party libraries so each file stays under the size warning.
      rolldownOptions: {
        output: {
          manualChunks(id: string) {
            if (!id.includes("node_modules")) return undefined;
            if (/[\\/](react-aria|react-aria-components|@react-aria|@react-stately|@react-types|@internationalized)[\\/]/.test(id)) return "vendor-aria";
            if (/[\\/](react|react-dom|scheduler|@tanstack|openapi-fetch)[\\/]/.test(id)) return "vendor-react";
            if (id.includes("lucide")) return "vendor-icons";
            return undefined;
          },
        },
      },
    },
    server: {
      host: "127.0.0.1",
      proxy: {
        "/api": env.WORK_MANAGER_API_ORIGIN ?? "http://127.0.0.1:8000",
      },
    },
  };
});
