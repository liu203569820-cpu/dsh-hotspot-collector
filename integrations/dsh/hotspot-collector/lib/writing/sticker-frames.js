import {spawn} from 'node:child_process';
import {createHash, randomUUID} from 'node:crypto';
import {closeSync, fstatSync, lstatSync, mkdirSync, openSync, readSync, realpathSync, renameSync, unlinkSync, writeFileSync} from 'node:fs';
import {join, resolve} from 'node:path';

const ffmpeg = 'ffmpeg';
const signature = Buffer.from('89504e470d0a1a0a0000000d49484452', 'hex');
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const verified = new Map();
const pending = new Map();

function checkedDirectory(path) {
  if (!lstatSync(path).isDirectory() || realpathSync.native(path) !== path) {
    throw Error('Untrusted keyframe directory');
  }
}

function cacheDirectory(root) {
  const library = join(root, '梗图视觉库');
  const cache = join(library, 'keyframes');
  checkedDirectory(root);
  checkedDirectory(library);
  try { mkdirSync(cache); } catch (error) { if (error.code !== 'EEXIST') throw error; }
  checkedDirectory(cache);
  return cache;
}

function checkCached(file, sha256) {
  let info;
  try { info = lstatSync(file); } catch (error) { if (error.code === 'ENOENT') return false; throw error; }
  if (!info.isFile() || info.nlink !== 1 || info.size < 25 || info.size > 1_000_000 || realpathSync.native(file) !== file) {
    throw Error('Untrusted keyframe cache');
  }
  const fd = openSync(file, 'r');
  const matches = current => current.isFile() && current.nlink === 1 && current.size === info.size &&
    current.ino === info.ino && current.dev === info.dev;
  try {
    if (!matches(fstatSync(fd))) throw Error('Untrusted keyframe cache');
    const png = Buffer.alloc(info.size);
    if (readSync(fd, png, 0, png.length, 0) !== png.length || digest(png) !== sha256 || !matches(lstatSync(file))) {
      throw Error('Untrusted keyframe cache');
    }
  } finally {
    closeSync(fd);
  }
  return true;
}

function save(dir, key, png) {
  const sha256 = digest(png);
  const name = `${key}-${sha256}.png`;
  const file = join(dir, name);
  checkedDirectory(dir);
  if (!checkCached(file, sha256)) {
    const temporary = join(dir, `${randomUUID()}.tmp`);
    writeFileSync(temporary, png, {flag: 'wx'});
    try {
      checkedDirectory(dir);
      // Independent writers for this exact content may publish the same bytes.
      if (!checkCached(file, sha256)) renameSync(temporary, file);
    } finally {
      try { unlinkSync(temporary); } catch (error) { if (error.code !== 'ENOENT') throw error; }
    }
  }
  if (!checkCached(file, sha256)) throw Error('Missing keyframe cache');
  if (verified.size >= 64) verified.delete(verified.keys().next().value);
  verified.set(join(dir, key), {file, sha256});
  return file;
}

function decode(bytes, frames, samples, width, height) {
  const maxPixels = 4_194_304;
  const scale = Math.min(1, 256 / Math.max(width, height));
  const w = Math.max(1, Math.round(width * scale));
  const h = Math.max(1, Math.round(height * scale));
  const pick = samples.map(index => `eq(n\\,${index})`).join('+');
  const filters = `showinfo=checksum=0,select=${pick},scale=${w}:${h},format=rgba,tile=${samples.length}x1:padding=4`;
  return new Promise((resolvePng, reject) => {
    const process = spawn(ffmpeg, [
      '-nostdin', '-hide_banner', '-nostats', '-loglevel', 'info', '-xerror',
      '-max_alloc', '67108864', '-filter_threads', '1', '-protocol_whitelist', 'pipe',
      '-threads', '1', '-max_pixels', String(maxPixels), '-ignore_loop', '1', '-f', 'gif', '-i', 'pipe:0',
      '-an', '-sn', '-dn', '-vf', filters, '-fps_mode', 'passthrough',
      '-threads', '1', '-c:v', 'png', '-f', 'image2pipe', 'pipe:1',
    ], {shell: false, windowsHide: true, timeout: 10_000});
    const stdout = [], stderr = [];
    let imageSize = 0, logSize = 0, overflow = false;
    process.stdout.on('data', chunk => {
      imageSize += chunk.length;
      if (imageSize <= 1_000_000) stdout.push(chunk);
      else { overflow = true; process.kill(); }
    });
    process.stderr.on('data', chunk => {
      logSize += chunk.length;
      if (logSize <= 512_000) stderr.push(chunk);
      else { overflow = true; process.kill(); }
    });
    process.stdin.on('error', reject);
    process.on('error', reject);
    process.on('close', code => {
      const indices = [...Buffer.concat(stderr).toString().matchAll(/^\[Parsed_showinfo_0 @ [^\]]+\] n:\s*(\d+)/gm)];
      const png = Buffer.concat(stdout);
      if (code !== 0 || overflow || indices.length !== frames || !indices.every((m, i) => Number(m[1]) === i) ||
          png.length < 25 || !png.subarray(0, 16).equals(signature) ||
          png.readUInt32BE(16) !== w * samples.length + 4 * (samples.length - 1) || png.readUInt32BE(20) !== h) {
        reject(Error('GIF keyframe decoding failed'));
      } else {
        resolvePng(png);
      }
    });
    process.stdin.end(bytes);
  });
}

export async function frameInput(root, h, entry, bytes) {
  const {frames, samples, format, sha256} = entry;
  const expected = [...new Set([0, Math.floor(frames / 2), frames - 1])];
  if (typeof h !== 'string' || !/^[0-9a-f]{40}$/.test(h) || typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256) ||
      format !== 'GIF' || !Number.isInteger(frames) || frames < 2 || frames > 512 ||
      !Array.isArray(samples) || samples.length !== expected.length || !expected.every((index, i) => samples[i] === index) ||
      !Buffer.isBuffer(bytes) || bytes.length < 14 || bytes.length > 16_000_000 ||
      !/^GIF8[79]a$/.test(bytes.toString('ascii', 0, 6)) || digest(bytes) !== sha256 ||
      createHash('sha1').update(`blob ${bytes.length}\0`).update(bytes).digest('hex') !== h) {
    throw Error('Untrusted animated GIF');
  }
  const width = bytes.readUInt16LE(6), height = bytes.readUInt16LE(8);
  if (!width || !height || width > 2048 || height > 2048) throw Error('Unsupported GIF dimensions');

  const dir = cacheDirectory(resolve(root));
  const key = `v1-${h}-${frames}`;
  const id = join(dir, key);
  const cached = verified.get(id);
  if (cached && checkCached(cached.file, cached.sha256)) return cached.file;
  if (!pending.has(id)) {
    const rendering = decode(bytes, frames, expected, width, height)
      .then(png => save(dir, key, png)).finally(() => pending.delete(id));
    pending.set(id, rendering);
  }
  return pending.get(id);
}
