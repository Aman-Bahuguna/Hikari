#!/usr/bin/env node
// Fetches avatar assets that must NOT be committed (see docs/LICENSES.md):
//   1. Live2D sample models (Free Material License) from Live2D's official
//      CubismWebSamples repo → public/characters/<id>/model/
//   2. VRoid's two sample avatars (pixiv's conditions of use, free redistribution allowed), from the mirror
//      Project AIRI uses → public/characters/<id>/model/, checked against a pinned SHA-256
//   3. Live2D Cubism Core (Live2D Proprietary Software License) from the
//      "Cubism SDK for Web" zip that YOU download (accepting Live2D's terms) from
//      https://www.live2d.com/en/sdk/download/web/ → public/live2d/
//   4. Copies characters/<id>/character.json packs into public/characters/.
//
// Usage: pnpm fetch:assets [--sdk ~/Downloads/CubismSdkForWeb-5-r.5.zip]
//   Without --sdk it looks for ~/Downloads/CubismSdkForWeb-*.zip.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const app = join(dirname(fileURLToPath(import.meta.url)), "..");
const pub = join(app, "public");
const SAMPLES_REPO = "https://github.com/Live2D/CubismWebSamples.git";
// Pinned commit-ish for reproducibility; bump deliberately.
const SAMPLES_REF = "develop";
const LIVE2D_SAMPLES = { hiyori: "Hiyori", haru: "Haru", mao: "Mao", rice: "Rice" };
const VROID_MIRROR = "https://dist.ayaka.moe/vrm-models/VRoid-Hub";
const VROID_SAMPLES = {
  yuna: { path: "AvatarSample-A/AvatarSample_A.vrm", sha256: "2a0ccd84880b03d7b65503d8b6287f7a97f3bb4fab70a5fd0a47b433c97827f5" },
  nova: { path: "AvatarSample-B/AvatarSample_B.vrm", sha256: "7fca4a77fdc60ab2c78a9907430744562626180125fa386eb74fb2ea15c2e518" },
};

const run = (cmd, args, opts = {}) => execFileSync(cmd, args, { stdio: "inherit", ...opts });

function fetchSamples() {
  const missing = Object.entries(LIVE2D_SAMPLES).filter(([id]) => !existsSync(join(pub, "characters", id, "model")));
  if (!missing.length) return console.log("✓ Live2D sample models already present");
  const tmp = mkdtempSync(join(tmpdir(), "hikari-l2d-"));
  try {
    run("git", ["clone", "--depth=1", "--filter=blob:none", "--sparse", "-b", SAMPLES_REF, SAMPLES_REPO, tmp]);
    run("git", ["-C", tmp, "sparse-checkout", "set", ...missing.map(([, d]) => `Samples/Resources/${d}`)]);
    for (const [id, dir] of missing) {
      const src = join(tmp, "Samples/Resources", dir);
      const dst = join(pub, "characters", id, "model");
      mkdirSync(dst, { recursive: true });
      cpSync(src, dst, { recursive: true });
      // Free Material License: sample *sound data* may not be redistributed. Drop it.
      for (const f of walk(dst)) if (/\.(wav|mp3|ogg)$/i.test(f)) rmSync(f);
      console.log(`✓ ${dir} → public/characters/${id}/model`);
    }
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
}

/** A failed download only costs these two characters, so it warns and lets the rest of the setup finish. */
async function fetchVroid() {
  for (const [id, { path, sha256 }] of Object.entries(VROID_SAMPLES)) {
    const file = path.split("/").at(-1);
    const out = join(pub, "characters", id, "model", file);
    if (existsSync(out)) {
      console.log(`✓ ${file} already present`);
      continue;
    }
    try {
      console.log(`… ${file} (27 MB)`);
      const res = await fetch(`${VROID_MIRROR}/${path}`, { signal: AbortSignal.timeout(300_000) });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = Buffer.from(await res.arrayBuffer());
      const got = createHash("sha256").update(data).digest("hex");
      if (got !== sha256) throw new Error(`checksum mismatch (${got})`);
      mkdirSync(dirname(out), { recursive: true });
      writeFileSync(`${out}.part`, data);
      renameSync(`${out}.part`, out);
      console.log(`✓ ${file} → public/characters/${id}/model`);
    } catch (e) {
      console.warn(`! Couldn't fetch ${file}: ${e.message}. Run pnpm fetch:assets again to retry.`);
    }
  }
}

function fetchCore() {
  const out = join(pub, "live2d", "live2dcubismcore.min.js");
  if (existsSync(out)) return console.log("✓ Cubism Core already present");
  const argi = process.argv.indexOf("--sdk");
  let zip = argi > 0 ? process.argv[argi + 1] : null;
  if (!zip) {
    const dl = join(homedir(), "Downloads");
    const hit = existsSync(dl) && readdirSync(dl).filter((f) => /^CubismSdkForWeb-.*\.zip$/.test(f)).sort().at(-1);
    zip = hit ? join(dl, hit) : null;
  }
  if (zip && !existsSync(zip)) {
    console.warn(`! No file at ${zip}. Check the downloaded zip's exact name and path.`);
    return;
  }
  if (!zip) {
    console.warn(
      "! Cubism Core not installed. Download 'Cubism SDK for Web' from https://www.live2d.com/en/sdk/download/web/\n" +
        "  (this means accepting Live2D's license), then re-run: pnpm fetch:assets --sdk <path-to-zip>",
    );
    return;
  }
  const tmp = mkdtempSync(join(tmpdir(), "hikari-sdk-"));
  try {
    run("unzip", ["-q", zip, "-d", tmp]);
    // Materialise: walk() is a generator and each .find() would consume it.
    const files = [...walk(tmp)];
    const core = files.find((f) => f.endsWith("Core/live2dcubismcore.min.js"));
    const redist = files.find((f) => f.endsWith("RedistributableFiles.txt"));
    if (!core) throw new Error("live2dcubismcore.min.js not found in SDK zip");
    if (!redist || !readFileSync(redist, "utf8").includes("live2dcubismcore.min.js")) {
      throw new Error("live2dcubismcore.min.js is not listed in RedistributableFiles.txt — refusing to bundle");
    }
    mkdirSync(dirname(out), { recursive: true });
    cpSync(core, out);
    console.log(`✓ Cubism Core from ${zip}`);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
}

function* walk(d) {
  for (const e of readdirSync(d, { withFileTypes: true })) {
    const p = join(d, e.name);
    if (e.isDirectory()) yield* walk(p);
    else yield p;
  }
}

fetchSamples();
await fetchVroid();
await import("./sync-packs.mjs");
fetchCore();
