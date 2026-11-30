// Build the vuurtoren wheel and stage the browser build's runtime assets: that wheel, the
// example household, and the pure-Python wheels the worker installs that this Pyodide
// release does not bundle, and the runtime itself (loader, wasm, stdlib), so the boot
// fetches only the compiled wheels from jsDelivr, each checked against the lockfile's sha256.
//   node scripts/build_browser_assets.mjs
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = join(dirname(fileURLToPath(import.meta.url)), "..");
const OUT = join(REPO, "frontend/public/pyodide");
const WHEEL_CACHE = join(REPO, "dist/pyodide-wheels");

execFileSync("uv", ["build", "--wheel", "--out-dir", join(REPO, "dist")], {
  cwd: REPO,
  stdio: "inherit",
});
// Numeric compare: a plain string sort puts 0.9.0 after 0.10.0.
const wheel = readdirSync(join(REPO, "dist"))
  .filter((f) => f.endsWith(".whl"))
  .sort((a, b) => a.localeCompare(b, "en", { numeric: true }))
  .at(-1);
if (!wheel) throw new Error("uv build produced no wheel");

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });
copyFileSync(join(REPO, "dist", wheel), join(OUT, wheel));
copyFileSync(join(REPO, "household.example.toml"), join(OUT, "household.example.toml"));

// Each pin in wheels.json must be the version uv.lock resolves (a vitest checks it too);
// the wheel's URL and sha256 come from uv.lock, so what ships is what the backend tests.
const pins = JSON.parse(readFileSync(join(REPO, "frontend/src/pyodide/wheels.json"), "utf8"));
const uvLock = readFileSync(join(REPO, "uv.lock"), "utf8");
mkdirSync(join(OUT, "wheels"), { recursive: true });
mkdirSync(WHEEL_CACHE, { recursive: true });
const wheels = [];
for (const [name, version] of Object.entries(pins.pypi)) {
  const block = uvLock.split("\n[[package]]\n").find((b) => b.startsWith(`name = "${name}"\n`));
  const locked = block && /^version = "([^"]+)"/m.exec(block)?.[1];
  if (locked !== version) {
    throw new Error(`wheels.json pins ${name} ${version} but uv.lock has ${locked}`);
  }
  const m = /url = "([^"]+-py3-none-any\.whl)", hash = "sha256:([0-9a-f]+)"/.exec(block);
  if (!m) throw new Error(`uv.lock has no pure-Python wheel for ${name} ${version}`);
  const [, url, sha256] = m;
  const file = url.split("/").at(-1);
  const cached = join(WHEEL_CACHE, file);
  const digest = (buf) => createHash("sha256").update(buf).digest("hex");
  if (!existsSync(cached) || digest(readFileSync(cached)) !== sha256) {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${url}: ${res.status}`);
    const buf = Buffer.from(await res.arrayBuffer());
    if (digest(buf) !== sha256) throw new Error(`${file}: sha256 does not match uv.lock`);
    writeFileSync(cached, buf);
  }
  copyFileSync(cached, join(OUT, "wheels", file));
  wheels.push(file);
}

// A site lockfile lets the loader fetch wheels during bootstrap without resolving
// dependencies at runtime. Bundled native wheels keep the release's CDN URLs.
const pyodideDir = join(REPO, "frontend/node_modules/pyodide");
for (const f of ["pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip"]) {
  copyFileSync(join(pyodideDir, f), join(OUT, f));
}
const pyodideVersion = JSON.parse(readFileSync(join(pyodideDir, "package.json"))).version;
const lockfile = JSON.parse(readFileSync(join(pyodideDir, "pyodide-lock.json")));
for (const pkg of Object.values(lockfile.packages)) {
  pkg.file_name = new URL(
    pkg.file_name,
    `https://cdn.jsdelivr.net/pyodide/v${pyodideVersion}/full/`,
  ).href;
}
const packages = [];
for (const file of [...wheels, wheel]) {
  const name = file.split("-")[0].replaceAll("_", "-");
  const relative = file === wheel ? file : `wheels/${file}`;
  lockfile.packages[name] = {
    name,
    version: file.split("-")[1],
    file_name: relative,
    sha256: createHash("sha256")
      .update(readFileSync(join(OUT, relative)))
      .digest("hex"),
    depends: [],
    imports: [],
    install_dir: "site",
    package_type: "package",
  };
  packages.push(name);
}
writeFileSync(join(OUT, "pyodide-lock.json"), JSON.stringify(lockfile));

writeFileSync(
  join(OUT, "manifest.json"),
  JSON.stringify({ household: "household.example.toml", pyodide: pins.pyodide, packages }, null, 2),
);
console.log(
  `staged ${wheel}, ${wheels.length} dependency wheels, household.example.toml and manifest.json in frontend/public/pyodide/`,
);
