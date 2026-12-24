// Pure Node.js local vector retrieval over existing 512-dim CLIP features.sqlite3
// and optional local concept prototypes. A clean checkout contains only text terms. Zero resident models, zero child processes, zero network.
import { DatabaseSync } from 'node:sqlite';
import { existsSync, lstatSync, readFileSync, realpathSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { normalize } from './public.js';

const VECTOR_DIM = 512;
const VECTOR_BYTES = VECTOR_DIM * 4;
const MAX_FEATURES_DB_BYTES = 128 * 1024 * 1024;
const CONCEPT_ASSET_URL = new URL('./concept-vectors.json', import.meta.url);

let conceptCache;
const featureCache = new Map(); // root -> { stamp, available, reason, blobs, indexByBlob, matrix }

function safeFile(file, maxBytes) {
  const st = lstatSync(file);
  if (!st.isFile() || st.isSymbolicLink() || st.nlink !== 1 || st.size < 1 || st.size > maxBytes) {
    throw Error('untrusted_file');
  }
  if (realpathSync.native(file) !== resolve(file)) throw Error('symlink_rejected');
  return st;
}

function decodeVectorB64(b64) {
  if (typeof b64 !== 'string' || !b64) return null;
  const buf = Buffer.from(b64, 'base64');
  if (buf.byteLength !== VECTOR_BYTES) return null;
  const arr = new Float32Array(VECTOR_DIM);
  for (let i = 0; i < VECTOR_DIM; i++) {
    const v = buf.readFloatLE(i * 4);
    if (!Number.isFinite(v)) return null;
    arr[i] = v;
  }
  return arr;
}

export function loadConcepts(customUrl = CONCEPT_ASSET_URL) {
  if (customUrl === CONCEPT_ASSET_URL && conceptCache !== undefined) return conceptCache;
  try {
    const doc = JSON.parse(readFileSync(customUrl, 'utf8'));
    if (!doc || doc.version !== 1 || doc.vector_dim !== VECTOR_DIM || !Array.isArray(doc.concepts)) {
      throw Error('invalid_concept_version');
    }
    const concepts = [];
    for (const c of doc.concepts) {
      if (!c || typeof c.id !== 'string' || typeof c.label !== 'string' || !Array.isArray(c.terms)) continue;
      const normTerms = [...new Set(c.terms.map(t => normalize(String(t))).filter(Boolean))];
      let vec = null;
      let visual = false;
      if (c.visual === true && typeof c.mean === 'number' && typeof c.std === 'number' && c.std > 1e-6) {
        vec = decodeVectorB64(c.vec_b64);
        if (vec) visual = true;
      }
      concepts.push({
        id: c.id,
        label: c.label,
        intents: Array.isArray(c.intents) ? c.intents : [],
        terms: c.terms,
        normTerms,
        visual,
        mean: visual ? c.mean : 0,
        std: visual ? c.std : 1,
        vec,
      });
    }
    const loaded = {
      ok: true,
      version: doc.version,
      vector_dim: doc.vector_dim,
      model_id: doc.model_id || '',
      concepts,
      byId: new Map(concepts.map(c => [c.id, c])),
    };
    if (customUrl === CONCEPT_ASSET_URL) conceptCache = loaded;
    return loaded;
  } catch {
    const fail = { ok: false, reason: 'concept_vectors_unavailable', concepts: [], byId: new Map() };
    if (customUrl === CONCEPT_ASSET_URL) conceptCache = fail;
    return fail;
  }
}

export function resetVectorCache() {
  conceptCache = undefined;
  featureCache.clear();
}

/**
 * Resolve caller-supplied public concepts + optional intent into matched concept nodes and expanded synonyms.
 */
export function resolveConcepts(rawTerms = [], intent = '', customUrl = CONCEPT_ASSET_URL) {
  const catalog = loadConcepts(customUrl);
  const inputTerms = [];
  const seenInput = new Set();
  for (const t of rawTerms) {
    const nt = normalize(String(t || ''));
    if (!nt || seenInput.has(nt)) continue;
    seenInput.add(nt);
    inputTerms.push({ raw: String(t).trim(), norm: nt });
  }

  const matchedConcepts = [];
  const conceptById = new Map();
  const synonymMap = new Map(); // normSynonym -> { raw, via, weight, exact, rootNorm, conceptId }

  for (const item of inputTerms) {
    synonymMap.set(item.norm, { raw: item.raw, via: item.raw, weight: 1.0, exact: true, rootNorm: item.norm, conceptId: null });
    for (const c of catalog.concepts) {
      let hit = false;
      let matchWeight = 0;
      for (const ct of c.normTerms) {
        if (item.norm === ct) {
          hit = true;
          matchWeight = Math.max(matchWeight, 1.0);
          break;
        }
        if (item.norm.length >= 2 && ct.length >= 2 && (item.norm.includes(ct) || ct.includes(item.norm))) {
          hit = true;
          matchWeight = Math.max(matchWeight, 0.78);
        }
      }
      if (hit) {
        const intentAligned = !intent || c.intents.includes(intent);
        let entry = conceptById.get(c.id);
        if (!entry) {
          entry = {
            concept: c,
            trigger: item.raw,
            rootNorm: item.norm,
            rootNorms: new Set([item.norm]),
            weight: matchWeight,
            intentAligned,
          };
          conceptById.set(c.id, entry);
          matchedConcepts.push(entry);
        } else {
          entry.rootNorms.add(item.norm);
          if (matchWeight > entry.weight) entry.weight = matchWeight;
        }
        for (let i = 0; i < c.terms.length; i++) {
          const nt = normalize(c.terms[i]);
          if (!nt || nt.length < 1) continue;
          // Avoid ultra-noisy 1-char generic expansion unless directly provided
          if (nt.length === 1 && nt !== item.norm && !['累', '瘫', '困', '哭', '赞', '懵', '溜', '猫', '狗', '鸭'].includes(nt)) continue;
          const prev = synonymMap.get(nt);
          const w = nt.length === 1 ? 0.55 * matchWeight : 0.72 * matchWeight;
          if (!prev || (!prev.exact && prev.weight < w)) {
            synonymMap.set(nt, {
              raw: c.terms[i],
              via: `${item.raw}→${c.terms[i]}`,
              weight: w,
              exact: false,
              rootNorm: item.norm,
              conceptId: c.id,
            });
          }
        }
      }
    }
  }

  // Build intent alignment profile (used for disambiguation/ranking/conflict checks on recalled candidates,
  // never as a standalone recall fallback when caller explicitly supplied non-matching terms).
  const alignedConceptIds = new Set();
  const intentTerms = new Set();
  if (intent) {
    for (const c of catalog.concepts) {
      if (c.intents.includes(intent)) {
        alignedConceptIds.add(c.id);
        for (const nt of c.normTerms) {
          if (nt.length >= 2) intentTerms.add(nt);
        }
      }
    }
  }

  return {
    catalogOk: catalog.ok,
    catalogReason: catalog.ok ? null : catalog.reason,
    inputTerms,
    matchedConcepts,
    synonyms: [...synonymMap.entries()].map(([norm, info]) => ({ norm, ...info })),
    intentProfile: intent ? { intent, alignedConceptIds, intentTerms } : null,
  };
}

function featureFile(root) {
  return join(root, '梗图视觉库', 'features.sqlite3');
}

export function vectorStamp(root) {
  try {
    const st = safeFile(featureFile(root), MAX_FEATURES_DB_BYTES);
    return [st.ino, st.size, st.ctimeMs, st.mtimeMs].join('/');
  } catch {
    return 'absent';
  }
}

/**
 * Lazily load features.sqlite3 vectors into compact Float32Array cache (read-only, closed immediately).
 * Verifies digest against visual.json rows when pack.data is provided.
 */
export function loadFeatureIndex(root, pack) {
  const file = featureFile(root);
  if (!existsSync(file)) {
    return { available: false, reason: 'features_db_missing', count: 0 };
  }
  let st;
  try {
    st = safeFile(file, MAX_FEATURES_DB_BYTES);
  } catch {
    return { available: false, reason: 'features_db_untrusted', count: 0 };
  }
  const stamp = [st.ino, st.size, st.ctimeMs, st.mtimeMs, pack?.signature || ''].join('/');
  const cached = featureCache.get(root);
  if (cached && cached.stamp === stamp) return cached;

  let db;
  try {
    db = new DatabaseSync(file, { readOnly: true });
    db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=500;');
    const tbl = db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name='features'").get();
    if (!tbl) throw Error('missing_features_table');

    const rows = db.prepare('SELECT blob, digest, vector FROM features ORDER BY blob').all();
    if (!rows.length) throw Error('empty_features');

    const validBlobs = [];
    const validBufs = [];
    let badIdCount = 0;
    let mismatchCount = 0;
    for (const r of rows) {
      if (typeof r.blob !== 'string' || !/^[0-9a-f]{40}$/.test(r.blob)) {
        badIdCount++;
        continue;
      }
      if (!(r.vector instanceof Uint8Array) || r.vector.byteLength !== VECTOR_BYTES) {
        mismatchCount++;
        continue;
      }
      if (pack?.data) {
        const vEntry = pack.data[r.blob];
        if (!vEntry || vEntry.sha256 !== r.digest) {
          mismatchCount++;
          continue;
        }
      }
      validBlobs.push(r.blob);
      validBufs.push(r.vector);
    }
    if (!validBlobs.length) {
      const preSkipped = badIdCount + mismatchCount;
      return {
        stamp,
        available: false,
        reason: mismatchCount > 0 ? 'vector_version_mismatch' : badIdCount > 0 ? 'all_vectors_invalid' : 'no_valid_vectors',
        count: 0,
        skipped: preSkipped,
      };
    }

    const matrix = new Float32Array(validBlobs.length * VECTOR_DIM);
    const indexByBlob = new Map();
    let kept = 0;
    let badValueCount = 0;
    for (let i = 0; i < validBlobs.length; i++) {
      const u8 = validBufs[i];
      const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
      const base = kept * VECTOR_DIM;
      let normSq = 0;
      let bad = false;
      for (let d = 0; d < VECTOR_DIM; d++) {
        const val = dv.getFloat32(d * 4, true);
        if (!Number.isFinite(val)) { bad = true; break; }
        matrix[base + d] = val;
        normSq += val * val;
      }
      if (bad || normSq < 1e-6) {
        badValueCount++;
        continue;
      }
      const inv = 1 / Math.sqrt(normSq);
      for (let d = 0; d < VECTOR_DIM; d++) matrix[base + d] *= inv;
      indexByBlob.set(validBlobs[i], kept);
      validBlobs[kept] = validBlobs[i];
      kept++;
    }
    validBlobs.length = kept;
    const skipped = badIdCount + mismatchCount + badValueCount;
    if (kept === 0) {
      const out = {
        stamp,
        available: false,
        reason: badValueCount > 0 || badIdCount > 0 ? 'all_vectors_invalid' : 'no_valid_vectors',
        count: 0,
        skipped,
      };
      return out;
    }
    const finalMatrix = kept === validBufs.length ? matrix : matrix.subarray(0, kept * VECTOR_DIM);

    const out = {
      stamp,
      available: true,
      reason: skipped > 0 ? `partial_vectors_skipped_${skipped}` : null,
      count: kept,
      skipped,
      blobs: validBlobs,
      indexByBlob,
      matrix: finalMatrix,
    };
    if (featureCache.size >= 8) featureCache.delete(featureCache.keys().next().value);
    featureCache.set(root, out);
    return out;
  } catch (err) {
    const out = {
      stamp,
      available: false,
      reason: err?.message === 'vector_digest_or_dim_mismatch' ? 'vector_version_mismatch' : 'features_db_corrupt_or_busy',
      count: 0,
      skipped: 0,
    };
    return out;
  } finally {
    try { db?.close(); } catch {}
  }
}

function dotRow(matrix, rowIdx, vec) {
  const base = rowIdx * VECTOR_DIM;
  let sum = 0;
  for (let d = 0; d < VECTOR_DIM; d++) {
    sum += matrix[base + d] * vec[d];
  }
  return sum;
}

export function cosineBetween(index, blobA, blobB) {
  if (!index?.available) return null;
  const iA = index.indexByBlob.get(blobA);
  const iB = index.indexByBlob.get(blobB);
  if (iA === undefined || iB === undefined) return null;
  if (iA === iB) return 1.0;
  const baseA = iA * VECTOR_DIM;
  const baseB = iB * VECTOR_DIM;
  const m = index.matrix;
  let sum = 0;
  for (let d = 0; d < VECTOR_DIM; d++) sum += m[baseA + d] * m[baseB + d];
  return sum;
}

/**
 * Path 1 (Text Prototype -> Image Vector):
 * Finds unread or blind images matching offline-encoded visual concepts using z-score calibration.
 */
export function searchByConceptVectors(index, matchedConcepts, { minZ = 2.35, minCos = 0.232, topPerConcept = 30 } = {}) {
  if (!index?.available) return new Map();
  const visualMatches = matchedConcepts.filter(m => m.concept.visual && m.concept.vec);
  if (!visualMatches.length) return new Map();

  const hits = new Map(); // blob -> { bestZ, bestCos, conceptHits: [...] }
  const { count, blobs, matrix } = index;

  for (const { concept, trigger, weight } of visualMatches) {
    const { vec, mean, std, label, id } = concept;
    const localTop = [];
    for (let i = 0; i < count; i++) {
      const cos = dotRow(matrix, i, vec);
      if (cos < minCos) continue;
      const z = (cos - mean) / std;
      if (z < minZ) continue;
      localTop.push({ blob: blobs[i], z, cos });
    }
    localTop.sort((a, b) => b.z - a.z);
    for (const item of localTop.slice(0, topPerConcept)) {
      let slot = hits.get(item.blob);
      if (!slot) {
        slot = { bestZ: 0, bestCos: 0, conceptHits: [] };
        hits.set(item.blob, slot);
      }
      const effZ = item.z * weight;
      if (effZ > slot.bestZ) slot.bestZ = effZ;
      if (item.cos > slot.bestCos) slot.bestCos = item.cos;
      slot.conceptHits.push({ id, label, trigger, z: +item.z.toFixed(2), cos: +item.cos.toFixed(3), weight });
    }
  }
  return hits;
}

/**
 * Path 2 (Read Anchor Image -> All Image Vectors, STRICTLY 1-HOP):
 * Finds visually similar images to already-read anchor blobs.
 * NEVER copies meaning/stance/approval/read status. Appearance similarity only.
 */
export function searchByAnchorVectors(index, anchors, { minCos = 0.76, maxCos = 0.985, topPerAnchor = 12 } = {}) {
  if (!index?.available || !anchors.length) return new Map();
  const hits = new Map(); // blob -> { cos, anchorBlob, anchorTitle, anchorRelevance }
  const { count, blobs, matrix, indexByBlob } = index;

  for (const anchor of anchors.slice(0, 4)) {
    const aIdx = indexByBlob.get(anchor.blob);
    if (aIdx === undefined) continue;
    const aVec = matrix.subarray(aIdx * VECTOR_DIM, (aIdx + 1) * VECTOR_DIM);
    const local = [];
    for (let i = 0; i < count; i++) {
      if (i === aIdx) continue;
      const cos = dotRow(matrix, i, aVec);
      if (cos < minCos || cos > maxCos) continue;
      local.push({ blob: blobs[i], cos });
    }
    local.sort((a, b) => b.cos - a.cos);
    for (const item of local.slice(0, topPerAnchor)) {
      const prev = hits.get(item.blob);
      if (!prev || item.cos > prev.cos) {
        hits.set(item.blob, {
          cos: +item.cos.toFixed(3),
          anchorBlob: anchor.blob,
          anchorRef: 'bqb-' + anchor.blob,
          anchorTitle: anchor.title,
          anchorScore: anchor.score,
        });
      }
    }
  }
  return hits;
}
