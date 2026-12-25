import { createInterface } from 'node:readline';
import { Dialect, LocalLinter, createBinaryModuleFromUrl } from 'harper.js';
import unpackLint from 'lint-framework/lint/unpackLint';

type Request = {
  id: string;
  kind?: string;
  text?: string;
  options?: Record<string, unknown>;
};

const wasmUrl = new URL('./harper_wasm_bg.wasm', import.meta.url);
const linter = new LocalLinter({
  binary: createBinaryModuleFromUrl(wasmUrl.href, 'full'),
  dialect: Dialect.American,
});

function emit(message: unknown): void {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

const ready = (async () => {
  await linter.setup();
  emit({ kind: 'ready' });
})();

let chain: Promise<void> = Promise.resolve();

function handle(req: Request): Promise<void> {
  chain = chain
    .then(async () => {
      await ready;
      try {
        if (req.kind === 'ping') {
          emit({ id: req.id, ok: true, pong: true });
          return;
        }

        const text = req.text ?? '';
        const options = req.options ?? {};
        const grouped = await linter.organizedLints(text, options as any);
        const unpackedGroups: Record<string, unknown[]> = {};
        for (const [source, lints] of Object.entries(grouped)) {
          if (!lints.length) continue;
          const unpacked = [];
          for (const lint of lints) {
            unpacked.push(await unpackLint(text, lint, linter));
            lint.free();
          }
          if (unpacked.length) unpackedGroups[source] = unpacked;
        }
        emit({ id: req.id, ok: true, lints: unpackedGroups });
      } catch (error) {
        emit({
          id: req.id,
          ok: false,
          error: String(error instanceof Error ? error.stack || error : error),
        });
      }
    })
    .catch((error) => {
      emit({
        id: req.id,
        ok: false,
        error: String(error instanceof Error ? error.stack || error : error),
      });
    });
  return chain;
}

ready.catch((error) => {
  emit({
    kind: 'fatal',
    error: String(error instanceof Error ? error.stack || error : error),
  });
  process.exit(1);
});

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
lines.on('line', (line) => {
  if (!line.trim()) return;
  try {
    void handle(JSON.parse(line) as Request);
  } catch (error) {
    emit({ id: null, ok: false, error: String(error) });
  }
});
