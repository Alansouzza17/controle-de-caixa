import { cp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const configuredUrl = process.env.API_BASE_URL || process.env.RENDER_API_URL || "";
if (!configuredUrl) throw new Error("Defina API_BASE_URL no projeto Vercel com a URL HTTPS da API Render.");
const apiUrl = new URL(configuredUrl);
if (apiUrl.protocol !== "https:") throw new Error("API_BASE_URL precisa usar HTTPS.");

const output = path.join(root, "dist");
await rm(output, { recursive: true, force: true });
await mkdir(path.join(output, "static"), { recursive: true });
await cp(path.join(root, "static"), path.join(output, "static"), { recursive: true });
await cp(path.join(root, "static", "index.html"), path.join(output, "index.html"));
await writeFile(path.join(output, "static", "config.js"), `window.API_BASE_URL = ${JSON.stringify(apiUrl.origin)};\n`);
console.log("Frontend preparado para a API HTTPS do Render.");
