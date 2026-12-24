import { realpathSync } from 'node:fs';
import { tmpdir } from 'node:os';

// Windows can supply an 8.3 alias for TEMP. Create fixtures below its real path
// so that the normal archive and sticker path checks stay enabled in tests.
export function fixtureTempDir() {
  return realpathSync.native(tmpdir());
}
