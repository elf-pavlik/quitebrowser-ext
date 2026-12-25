import { build } from 'esbuild';
import { copyFile, cp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));
const harperRef = 'v3.2.0';
const harperVersion = harperRef.slice(1);
const buildDir = path.join(root, 'build');
const lintFrameworkDir = path.join(buildDir, 'lint-framework');

async function resolveHarperRoot() {
  if (process.env.HARPER_SRC) {
    return process.env.HARPER_SRC;
  }

  const cacheDir = path.join(root, '.cache');
  const extractedDir = path.join(cacheDir, `harper-${harperVersion}`);
  if (existsSync(path.join(extractedDir, 'packages/lint-framework/src'))) {
    return extractedDir;
  }

  await mkdir(cacheDir, { recursive: true });
  const tarball = path.join(cacheDir, `harper-${harperRef}.tar.gz`);
  if (!existsSync(tarball)) {
    const url = `https://codeload.github.com/Automattic/harper/tar.gz/refs/tags/${harperRef}`;
    console.log(`Downloading Harper ${harperRef} source from ${url} ...`);
    const response = await fetch(url);
    if (!response.ok) {
      throw new Error(`Failed to download ${url}: ${response.status} ${response.statusText}`);
    }
    await writeFile(tarball, Buffer.from(await response.arrayBuffer()));
  }
  execFileSync('tar', ['-xzf', tarball, '-C', cacheDir]);
  return extractedDir;
}

function harperPlugin() {
  return {
    name: 'harper',
    setup(buildApi) {
      buildApi.onResolve({ filter: /^lint-framework\// }, (args) => {
        const rel = args.path.slice('lint-framework/'.length);
        return {
          path: path.join(lintFrameworkDir, rel.endsWith('.ts') ? rel : `${rel}.ts`),
        };
      });
      buildApi.onResolve({ filter: /^harper\.js$/ }, (args) => {
        // lint-framework only imports SuggestionKind at runtime; redirect those
        // imports to a tiny shim so the page bundle does not include harper.js.
        if (args.importer.startsWith(`${lintFrameworkDir}${path.sep}`)) {
          return { path: path.join(root, 'src/harper_shim.ts') };
        }
        return undefined;
      });
    },
  };
}

const harperRoot = await resolveHarperRoot();
await rm(buildDir, { recursive: true, force: true });
await mkdir(buildDir, { recursive: true });
await cp(
  path.join(harperRoot, 'packages/lint-framework/src'),
  lintFrameworkDir,
  { recursive: true },
);

const plugin = harperPlugin();

await build({
  entryPoints: [path.join(root, 'src/harper_page.ts')],
  bundle: true,
  platform: 'browser',
  format: 'iife',
  target: ['chrome120'],
  outfile: path.join(root, 'extensions/harper_page.js'),
  plugins: [plugin],
  logLevel: 'info',
});

await build({
  entryPoints: [path.join(root, 'src/harper_worker.ts')],
  bundle: true,
  platform: 'node',
  format: 'esm',
  target: ['node22'],
  outfile: path.join(root, 'extensions/harper_worker.mjs'),
  plugins: [plugin],
  logLevel: 'info',
});

await copyFile(
  path.join(root, 'node_modules/harper.js/dist/harper_wasm_bg.wasm'),
  path.join(root, 'extensions/harper_wasm_bg.wasm'),
);

console.log('Built extensions/harper_page.js, extensions/harper_worker.mjs, extensions/harper_wasm_bg.wasm');
