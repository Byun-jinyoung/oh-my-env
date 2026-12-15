// Shared by the tests: a stand-in `hc` that runs the remote side on this Mac.
import { chmodSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// FAKE_HC=hang never answers, FAKE_HC=cut sends a short file, FAKE_HC=slow waits 0.4 s per call. Like the real one, it cuts output at 8 MiB without saying so.
export function fakeHc(dir) {
  const path = join(dir, "fake-hc");
  writeFileSync(path, `#!/bin/sh
[ "$FAKE_HC" = hang ] && exec sleep 30
[ "$FAKE_HC" = slow ] && sleep 0.4
[ "$FAKE_HC" = cut ] && { printf '{"path":"/a.pdb","size":9,"sha256":"00","bytes":99}\\nATOM'; exit 0; }
while [ "$1" != -- ]; do shift; done; shift
cd / && exec "$@" | head -c 8388608
`);
  chmodSync(path, 0o700);
  return path;
}
